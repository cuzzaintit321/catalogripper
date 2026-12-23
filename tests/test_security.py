import csv
import io
import os
import re
import socket
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('DB', os.path.join(tempfile.mkdtemp(), 'test.db'))

from app import (  # noqa: E402
    SafeHTTPAdapter,
    _pinned_create_connection,
    app,
    blocked,
    canonical,
    get_db,
    is_public_ip,
)


def _csrf_token(client, path='/'):
    resp = client.get(path)
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', resp.get_data(as_text=True))
    assert match, f'Missing CSRF token on {path}'
    return match.group(1)


class SecurityRegressionTests(unittest.TestCase):
    def setUp(self):
        with get_db() as conn:
            conn.execute('DELETE FROM products')
            conn.execute('DELETE FROM crawl_checkpoint')

    def test_security_headers_and_strict_csp(self):
        with app.test_client() as client:
            for path in ('/', '/healthz', '/pinterest-pins'):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 200)
                csp = resp.headers.get('Content-Security-Policy', '')
                self.assertIn("default-src 'self'", csp)
                self.assertIn("script-src 'self'", csp)
                self.assertIn("style-src 'self'", csp)
                self.assertNotIn("'unsafe-inline'", csp)
                self.assertEqual(resp.headers.get('X-Content-Type-Options'), 'nosniff')
                self.assertEqual(resp.headers.get('X-Frame-Options'), 'DENY')
                self.assertEqual(resp.headers.get('Referrer-Policy'), 'no-referrer')
                self.assertEqual(resp.headers.get('Cross-Origin-Opener-Policy'), 'same-origin')
                self.assertEqual(resp.headers.get('Cross-Origin-Resource-Policy'), 'same-origin')
                self.assertEqual(resp.headers.get('Cache-Control'), 'no-store')

    def test_csrf_and_origin_enforcement_on_all_post_routes(self):
        post_cases = [
            ('/scan', {'url': 'https://example.com', 'permission': 'on'}),
            ('/stop', {}),
            ('/availability', {'host': 'example.com', 'confirmed': 'yes'}),
            ('/pinterest-pins', {'board': 'Tees', 'permission': 'on'}),
        ]
        with app.test_client() as client:
            for path, payload in post_cases:
                self.assertEqual(client.post(path, data=payload).status_code, 403)
                self.assertEqual(
                    client.post(path, data={**payload, 'csrf_token': 'forged-token'}).status_code,
                    403,
                )

            token = _csrf_token(client)
            self.assertEqual(
                client.post(
                    '/stop',
                    data={'csrf_token': token},
                    headers={'Sec-Fetch-Site': 'cross-site'},
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    '/stop',
                    data={'csrf_token': token},
                    headers={'Origin': 'https://evil.example'},
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    '/stop',
                    data={'csrf_token': token},
                    headers={'Referer': 'https://evil.example/attack'},
                ).status_code,
                403,
            )
            ok = client.post(
                '/stop',
                data={'csrf_token': token},
                headers={'Origin': 'http://localhost'},
            )
            self.assertEqual(ok.status_code, 302)

    def test_ssrf_ip_and_hostname_blocking(self):
        for bad_ip in (
            '127.0.0.1',
            '10.0.0.1',
            '172.16.0.1',
            '192.168.1.1',
            '169.254.169.254',
            '100.64.0.1',
            '0.0.0.0',  # noqa: S104
            '::1',
            '::ffff:127.0.0.1',
            '::ffff:10.0.0.1',
            'fe80::1',
            'fc00::1',
            'not-an-ip',
        ):
            self.assertFalse(is_public_ip(bad_ip), f'Expected non-public rejection for {bad_ip}')

        for good_ip in ('93.184.216.34', '1.1.1.1', '2606:2800:220:1:248:1893:25c8:1946'):
            self.assertTrue(is_public_ip(good_ip), f'Expected public acceptance for {good_ip}')

        for host in (
            '',
            'localhost',
            'api.localhost',
            'printer.local',
            'metadata.internal',
            '127.0.0.1',
            '[::1]',
            '169.254.169.254',
            'amazon.com',
            'www.ebay.co.uk',
            'shop.etsy.com',
        ):
            self.assertTrue(blocked(host), f'Expected blocked host: {host}')

        self.assertFalse(blocked('my-authorized-shop.example.com'))

        for bad_url in (
            'javascript:alert(1)',
            'file:///etc/passwd',
            'ftp://example.com/item',
            'https://user:pass@example.com/',
            'http://[invalid',
        ):
            self.assertEqual(canonical(bad_url), '')

    def test_scan_rejects_ssrf_targets_and_non_standard_ports(self):
        with app.test_client() as client:
            token = _csrf_token(client)
            for bad_url in (
                'http://127.0.0.1:8135/',
                'http://localhost/',
                'http://169.254.169.254/latest/meta-data/',
                'https://example.com:8443/products',
                'https://www.amazon.com/dp/B000000',
            ):
                resp = client.post(
                    '/scan',
                    data={'url': bad_url, 'permission': 'on', 'csrf_token': token},
                )
                self.assertEqual(resp.status_code, 400, f'Expected 400 for {bad_url}')

    def test_dns_pinning_blocks_private_resolution_before_connect(self):
        fake_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('169.254.169.254', 80))]
        with (
            patch('app.socket.getaddrinfo', return_value=fake_info),
            patch('app.socket.socket') as mock_sock,
        ):
            with self.assertRaises(ValueError):
                _pinned_create_connection(('rebind.example.com', 80))
            mock_sock.assert_not_called()

        adapter = SafeHTTPAdapter()
        with self.assertRaises(ValueError):
            adapter.proxy_manager_for('http://127.0.0.1:8080')

    def test_csv_formula_injection_neutralized_across_all_exports(self):
        with get_db() as conn:
            conn.execute(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    'inj1',
                    'https://store.example.com/p/1',
                    '=CMD("calc")',
                    ' =1+1',
                    'https://cdn.example.com/img.jpg',
                    '15.00',
                    'USD',
                    'InStock',
                    '@Brand',
                    '+SKU1',
                    'Shopify / json-ld',
                ),
            )
            conn.execute(
                'INSERT INTO products '
                '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    'inj2',
                    'https://store.example.com/p/2',
                    '\t-SUM(A1:A2)',
                    '-desc',
                    'https://cdn.example.com/img2.jpg',
                    '18.00',
                    'USD',
                    'InStock',
                    '-Brand',
                    '\r@SKU2',
                    'Shopify / json-ld',
                ),
            )

        with app.test_client() as client:
            for endpoint in ('/export.csv', '/validation.csv', '/meta.csv', '/pinterest.csv'):
                resp = client.get(endpoint)
                self.assertEqual(resp.status_code, 200)
                rows = list(csv.reader(io.StringIO(resp.get_data(as_text=True))))
                self.assertGreater(len(rows), 1)
                for row in rows[1:]:
                    for cell in row:
                        stripped = cell.lstrip(' \t\r\n')
                        self.assertFalse(
                            cell.startswith(('=', '+', '-', '@', '\t', '\r', '\n'))
                            or stripped.startswith(('=', '+', '-', '@')),
                            f'Unescaped formula cell {cell!r} in {endpoint}',
                        )
