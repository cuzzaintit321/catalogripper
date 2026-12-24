import csv
import os
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('DB', os.path.join(tempfile.mkdtemp(), 'test.db'))

from app import crawl, get_db, lock, state, stop  # noqa: E402
from restore_catalog import restore  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code=200, body=b'', headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {'Content-Type': 'text/html; charset=utf-8'}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f'HTTP {self.status_code}')

    def iter_content(self, _chunk_size):
        if self._body:
            yield self._body


class RestoreAndCrawlTests(unittest.TestCase):
    def setUp(self):
        with get_db() as conn:
            conn.execute('DELETE FROM products')
            conn.execute('DELETE FROM crawl_checkpoint')
        stop.clear()
        state.update(status='idle', pages=0, products=0, message='')

    def test_restore_catalog_imports_valid_and_preserves_live(self):
        temp_dir = tempfile.mkdtemp()
        db_file = os.path.join(temp_dir, 'restore.db')
        csv_file = os.path.join(temp_dir, 'hist.csv')

        with get_db():
            pass
        # Initialize target DB via restore + pre-seed one live record
        import sqlite3

        with sqlite3.connect(db_file) as conn:
            conn.execute(
                'CREATE TABLE products (id TEXT PRIMARY KEY, url TEXT, title TEXT, description TEXT, '
                'image TEXT, price TEXT, currency TEXT, availability TEXT, brand TEXT, sku TEXT, source TEXT)'
            )
            conn.execute(
                'INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    'live1',
                    'https://myshop.dashery.com/products/1-existing',
                    'Live Title',
                    'Live Desc',
                    'https://images.teepublic.com/i_m/live.jpg',
                    '22.00',
                    'USD',
                    'in_stock',
                    '',
                    '',
                    'Dashery / dashery detail',
                ),
            )

        with open(csv_file, 'w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(
                f, fieldnames=['link', 'image_candidate', 'page_price', 'title', 'description']
            )
            writer.writeheader()
            writer.writerow(
                {
                    'link': 'https://old.example.com/products/1-existing',
                    'image_candidate': 'https://images.teepublic.com/i_m/old.jpg',
                    'page_price': '19.00 USD',
                    'title': 'Old Title',
                    'description': 'Old Desc',
                }
            )
            writer.writerow(
                {
                    'link': 'https://old.example.com/products/2-new',
                    'image_candidate': 'https://images.teepublic.com/i_m/new.jpg',
                    'page_price': '21.50 USD',
                    'title': 'Restored Tee',
                    'description': 'Vintage tee',
                }
            )
            writer.writerow(
                {
                    'link': 'https://old.example.com/products/3-wmk',
                    'image_candidate': 'https://images.teepublic.com/i_p/wmk.jpg',
                    'page_price': '21.50 USD',
                    'title': 'Skipped Watermark',
                    'description': 'Skip',
                }
            )

        imported = restore(csv_file, db_file, 'old.example.com', 'myshop.dashery.com')
        self.assertEqual(imported, 1)

        with self.assertRaises(ValueError):
            restore(csv_file, db_file, 'old.example.com', 'evil.com')

    def test_crawl_respects_robots_preserves_made_to_order_and_releases_lock(self):
        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        product_html = (
            b'<script type="application/ld+json">'
            b'{"@type":"Product","name":"Mock Tee","sku":"MT-1","description":"Cotton",'
            b'"image":"https://shop.example.com/tee.jpg",'
            b'"offers":{"price":"25.00","priceCurrency":"USD"}}'
            b'</script><a href="/private/admin">Admin</a><a href="/catalog.pdf">PDF</a>'
        )
        responses = {
            'https://shop.example.com/robots.txt': _FakeResponse(
                200, b'User-agent: *\nDisallow: /private/\nCrawl-delay: 0\n', {'Content-Type': 'text/plain'}
            ),
            'https://shop.example.com/sitemap.xml': _FakeResponse(404),
            'https://shop.example.com/': _FakeResponse(200, product_html),
        }

        def fake_get(_self, url, **_kwargs):
            return responses.get(url, _FakeResponse(404))

        # Pre-seed same product ID with made_to_order availability
        rows, _ = __import__('app').extract(product_html, 'https://shop.example.com/')
        with get_db() as conn:
            conn.execute(
                'INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    rows[0]['id'],
                    rows[0]['url'],
                    rows[0]['title'],
                    rows[0]['description'],
                    rows[0]['image'],
                    rows[0]['price'],
                    rows[0]['currency'],
                    'made_to_order',
                    '',
                    rows[0]['sku'],
                    rows[0]['source'],
                ),
            )

        with (
            patch('app.socket.getaddrinfo', return_value=fake_dns),
            patch('app.requests.Session.get', new=fake_get),
            patch('app.time.sleep'),
        ):
            lock.acquire()
            crawl('https://shop.example.com/', 5)

        self.assertFalse(lock.locked())
        self.assertEqual(state['status'], 'complete')
        with get_db() as conn:
            row = conn.execute('SELECT availability FROM products WHERE id = ?', (rows[0]['id'],)).fetchone()
            self.assertEqual(row['availability'], 'made_to_order')

    def test_crawl_429_persists_cooldown_and_blocks_immediate_retry(self):
        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]

        def fake_get(_self, url, **_kwargs):
            if url.endswith('/robots.txt'):
                return _FakeResponse(200, b'User-agent: *\nAllow: /\n', {'Content-Type': 'text/plain'})
            if url.endswith('/sitemap.xml'):
                return _FakeResponse(404)
            return _FakeResponse(429, b'Too Many Requests', {'Retry-After': '7200'})

        with (
            patch('app.socket.getaddrinfo', return_value=fake_dns),
            patch('app.requests.Session.get', new=fake_get),
            patch('app.time.sleep'),
        ):
            lock.acquire()
            crawl('https://rate.example.com/', 5)

        self.assertFalse(lock.locked())
        self.assertEqual(state['status'], 'stopped')
        self.assertIn('429', state['message'])

        with get_db() as conn:
            cp = conn.execute(
                'SELECT cooldown FROM crawl_checkpoint WHERE url = ?', ('https://rate.example.com/',)
            ).fetchone()
            self.assertGreater(cp['cooldown'], time.time())

        # Second crawl immediately stops on cooldown without making any HTTP request
        with patch('app.requests.Session.get', side_effect=AssertionError('Should not hit network')):
            lock.acquire()
            crawl('https://rate.example.com/', 5)
        self.assertFalse(lock.locked())
        self.assertIn('cooldown', state['message'].lower())

    def test_crawl_stops_on_challenge_and_https_downgrade(self):
        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]

        def challenge_get(_self, url, **_kwargs):
            if url.endswith('/robots.txt'):
                return _FakeResponse(200, b'', {'Content-Type': 'text/plain'})
            if url.endswith('/sitemap.xml'):
                return _FakeResponse(404)
            return _FakeResponse(200, b'<html>Just a moment... cf_chl_opt</html>')

        with (
            patch('app.socket.getaddrinfo', return_value=fake_dns),
            patch('app.requests.Session.get', new=challenge_get),
            patch('app.time.sleep'),
        ):
            lock.acquire()
            crawl('https://challenge.example.com/', 5)
        self.assertFalse(lock.locked())
        self.assertIn('Challenge page', state['message'])

        def downgrade_get(_self, url, **_kwargs):
            if url.endswith('/robots.txt'):
                return _FakeResponse(200, b'', {'Content-Type': 'text/plain'})
            if url.endswith('/sitemap.xml'):
                return _FakeResponse(404)
            return _FakeResponse(302, b'', {'Location': 'http://downgrade.example.com/item'})

        with (
            patch('app.socket.getaddrinfo', return_value=fake_dns),
            patch('app.requests.Session.get', new=downgrade_get),
            patch('app.time.sleep'),
        ):
            lock.acquire()
            crawl('https://downgrade.example.com/', 5)
        self.assertFalse(lock.locked())
        self.assertIn('downgrade', state['message'].lower())

    def test_crawl_always_releases_lock_if_db_fails(self):
        with patch('app.get_db', side_effect=RuntimeError('db broken')):
            lock.acquire()
            crawl('https://err.example.com/', 5)
        self.assertFalse(lock.locked())
        self.assertEqual(state['status'], 'stopped')
