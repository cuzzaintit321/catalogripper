import unittest

from readiness import issues, pin_issues, stock_value


class ReadinessTests(unittest.TestCase):
    def test_missing_stock(self):
        row = {
            'title': 'Shirt',
            'url': 'https://example.com/p',
            'image': 'https://example.com/i.jpg',
            'description': '',
            'price': '22.00',
            'currency': 'USD',
            'availability': '',
            'source': 'Dashery / dashery listing',
        }
        self.assertEqual(pin_issues(row), [])
        self.assertEqual(issues(row), ['Missing description', 'Unknown availability'])
        row.update(description='Shirt description', availability='instock')
        self.assertEqual(issues(row), [])
        row['image'] = 'https://example.com/derived/production/designs/1.jpg'
        self.assertTrue(pin_issues(row))

    def test_made_to_order_and_historical(self):
        self.assertEqual(stock_value('made_to_order'), 'in_stock')
        self.assertEqual(stock_value('out_of_stock'), 'out_of_stock')
        self.assertEqual(stock_value(''), '')

        hist_row = {
            'title': 'Vintage Tee',
            'url': 'https://store.dashery.com/products/1-vintage',
            'image': 'https://images.teepublic.com/derived/production/designs/1/i_m:x.jpg',
            'description': 'Restored',
            'price': None,
            'currency': None,
            'availability': None,
            'source': 'Dashery / historical import',
        }
        found = issues(hist_row)
        self.assertIn('Missing price', found)
        self.assertIn('Missing currency', found)
        self.assertIn('Historical metadata requires verification', found)
