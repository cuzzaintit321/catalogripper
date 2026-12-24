import os
import re
import tempfile
import unittest
from unittest.mock import patch

from defusedxml.ElementTree import fromstring as xml_fromstring

os.environ['DB'] = os.path.join(tempfile.mkdtemp(), 'test.db')

from app import app, extract, get_db, lock  # noqa: E402


def _csrf_token(client, path='/'):
    resp = client.get(path)
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', resp.get_data(as_text=True))
    assert match, f'CSRF token missing from {path}'
    return match.group(1)


def _clear_products():
    with get_db() as conn:
        conn.execute('DELETE FROM products')
        conn.execute('DELETE FROM crawl_checkpoint')


class CatalogTests(unittest.TestCase):
    def setUp(self):
        _clear_products()

    def test_product(self):
        html = (
            '<script type="application/ld+json">'
            '{"@type":"Product","name":"Example shirt","sku":"ABC","description":"Cotton",'
            '"image":"/shirt.png","offers":{"price":"22.00","priceCurrency":"USD",'
            '"availability":"https://schema.org/InStock"}}</script>'
        )
        rows, _ = extract(html, 'https://example.com/products/shirt')
        self.assertEqual(rows[0]['price'], '22.00')
        self.assertEqual(rows[0]['image'], 'https://example.com/shirt.png')
        changed, _ = extract(html.replace('22.00', '24.00'), 'https://example.com/products/shirt')
        self.assertEqual(rows[0]['id'], changed[0]['id'])

    def test_routes(self):
        with app.test_client() as client:
            for path in ('/', '/export.csv', '/export.xml', '/healthz', '/status.json', '/pinterest-pins'):
                self.assertEqual(client.get(path).status_code, 200)
            self.assertEqual(client.get('/product/nonexistent').status_code, 404)
            self.assertEqual(client.post('/scan', data={'url': 'https://example.com'}).status_code, 403)
            token = _csrf_token(client)
            resp = client.post('/scan', data={'url': 'https://example.com', 'csrf_token': token})
            self.assertEqual(resp.status_code, 400)

    def test_microdata(self):
        html = (
            '<div itemscope itemtype="https://schema.org/Product">'
            '<span itemprop="name">Sample</span>'
            '<meta itemprop="price" content="12.00">'
            '<meta itemprop="priceCurrency" content="USD"></div>'
        )
        rows, _ = extract(html, 'https://example.com/item')
        self.assertEqual(rows[0]['price'], '12.00')

    def test_shopify(self):
        html = (
            '<script type="application/json">'
            '{"currency":"USD","product":{"handle":"shirt","title":"Shirt",'
            '"variants":[{"id":123,"price":2200,"available":true,"title":"Blue"}]}}'
            '</script><div class="shopify-section"></div>'
        )
        rows, _ = extract(html, 'https://example.com/products/shirt')
        self.assertEqual(rows[0]['price'], '22')
        self.assertIn('variant=123', rows[0]['url'])

    def test_new_routes(self):
        with app.test_client() as client:
            for path in ('/?q=shirt', '/validation.csv', '/meta.csv', '/pinterest.csv'):
                self.assertEqual(client.get(path).status_code, 200)

    def test_dashboard_filtering_sorting_and_detail(self):
        with get_db() as conn:
            conn.executemany(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                [
                    (
                        'p1',
                        'https://store.example.com/p/1',
                        'Alpha Tee',
                        'Soft cotton',
                        'https://cdn.example.com/1.jpg',
                        '19.99',
                        'USD',
                        'InStock',
                        'BrandA',
                        'SKU-1',
                        'Shopify / json-ld',
                    ),
                    (
                        'p2',
                        'https://store.example.com/p/2',
                        'Beta Hoodie',
                        'Warm fleece',
                        'https://cdn.example.com/2.jpg',
                        '49.00',
                        'USD',
                        'OutOfStock',
                        'BrandA',
                        'SKU-2',
                        'WooCommerce / json-ld',
                    ),
                ],
            )
        with app.test_client() as client:
            resp = client.get('/?q=Alpha&source=Shopify&stock=in&sort=price&view=list')
            body = resp.get_data(as_text=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn('Alpha Tee', body)
            self.assertNotIn('Beta Hoodie', body)

            detail = client.get('/product/p1')
            self.assertEqual(detail.status_code, 200)
            self.assertIn('SKU-1', detail.get_data(as_text=True))

    def test_availability_update_and_scan_lock_conflict(self):
        with get_db() as conn:
            conn.execute(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    'p1',
                    'https://store.example.com/p/1',
                    'Custom Tee',
                    'Desc',
                    'https://cdn.example.com/1.jpg',
                    '25.00',
                    'USD',
                    '',
                    'Brand',
                    'SKU-1',
                    'Dashery / dashery listing',
                ),
            )
        with app.test_client() as client:
            token = _csrf_token(client)
            self.assertEqual(
                client.post('/availability', data={'host': 'store.example.com', 'csrf_token': token}).status_code,
                400,
            )
            lock.acquire()
            try:
                conflict = client.post(
                    '/availability',
                    data={'host': 'store.example.com', 'confirmed': 'yes', 'csrf_token': token},
                )
                self.assertEqual(conflict.status_code, 409)
            finally:
                lock.release()

            ok = client.post(
                '/availability',
                data={'host': 'store.example.com', 'confirmed': 'yes', 'csrf_token': token},
            )
            self.assertEqual(ok.status_code, 302)
        with get_db() as conn:
            row = conn.execute('SELECT availability FROM products WHERE id = ?', ('p1',)).fetchone()
            self.assertEqual(row['availability'], 'made_to_order')

    def test_export_xml_valid_and_control_chars_stripped(self):
        with get_db() as conn:
            conn.execute(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    'x1',
                    'https://store.example.com/p/1?a=1&b=2',
                    'Tee & Mug <Special>\x01',
                    'Clean\x07 description',
                    'https://cdn.example.com/img.jpg',
                    '24.50',
                    'USD',
                    'made_to_order',
                    'Co & Co',
                    'SKU1',
                    'Shopify / json-ld',
                ),
            )
        with app.test_client() as client:
            resp = client.get('/export.xml')
            self.assertEqual(resp.status_code, 200)
            root = xml_fromstring(resp.data)
            ns = {'g': 'http://base.google.com/ns/1.0'}
            item = root.find('./channel/item')
            self.assertIsNotNone(item)
            self.assertEqual(item.findtext('g:title', namespaces=ns), 'Tee & Mug <Special>')
            self.assertEqual(item.findtext('g:availability', namespaces=ns), 'in_stock')
            self.assertEqual(item.findtext('g:price', namespaces=ns), '24.50 USD')

    def test_pinterest_pins_route_csv_zip_and_invalid_upload(self):
        with get_db() as conn:
            conn.executemany(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                [
                    (
                        f'pin{i}',
                        f'https://store.example.com/p/{i}',
                        f'Shirt {i}',
                        'Nice tee',
                        f'https://cdn.example.com/{i}.jpg',
                        '20.00',
                        'USD',
                        'InStock',
                        'Brand',
                        f'S{i}',
                        'Shopify / json-ld',
                    )
                    for i in range(2)
                ],
            )
        with app.test_client() as client:
            token = _csrf_token(client, '/pinterest-pins')
            csv_resp = client.post(
                '/pinterest-pins',
                data={'board': 'Tees', 'size': '200', 'permission': 'on', 'csrf_token': token},
            )
            self.assertEqual(csv_resp.status_code, 200)
            self.assertIn('text/csv', csv_resp.content_type)

            zip_resp = client.post(
                '/pinterest-pins',
                data={'board': 'Tees', 'size': '1', 'permission': 'on', 'csrf_token': token},
            )
            self.assertEqual(zip_resp.status_code, 200)
            self.assertEqual(zip_resp.mimetype, 'application/zip')

            bad_upload = client.post(
                '/pinterest-pins',
                data={
                    'permission': 'on',
                    'csrf_token': token,
                    'report': (io_bytes(b'\xff\xfe\x00invalid'), 'bad.csv'),
                },
                content_type='multipart/form-data',
            )
            self.assertEqual(bad_upload.status_code, 400)

    def test_healthz_db_failure(self):
        import sqlite3

        with app.test_client() as client:
            with patch('app.get_db', side_effect=sqlite3.OperationalError('locked')):
                degraded = client.get('/healthz')
                self.assertEqual(degraded.status_code, 503)
                self.assertEqual(degraded.get_json(), {'status': 'degraded'})

            with patch('app.get_db', side_effect=OSError('boom')):
                resp = client.get('/healthz')
                self.assertEqual(resp.status_code, 500)
                self.assertNotIn('Traceback', resp.get_data(as_text=True))


def io_bytes(data):
    import io

    return io.BytesIO(data)
