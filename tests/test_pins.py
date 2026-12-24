import csv
import io
import unittest

from pins import FIELDS, build, retry_report
from readiness import pin_issues


class PinTests(unittest.TestCase):
    def test_batches(self):
        rows = [
            {
                'title': 'Shirt ' + str(i),
                'description': '',
                'image': 'https://example.com/image.jpg',
                'url': 'https://example.com/p/' + str(i),
                'source': 'Shopify',
            }
            for i in range(201)
        ]
        files = build(rows + [rows[0]], 'T-Shirts', 'shirts, gifts')
        self.assertEqual(len(files), 2)
        parsed = [list(csv.reader(io.StringIO(f))) for f in files]
        self.assertEqual([len(p) for p in parsed], [201, 2])
        self.assertEqual(parsed[0][0], FIELDS)
        self.assertEqual(parsed[0][1][2], 'T-Shirts')
        self.assertEqual(parsed[0][1][3], '')
        self.assertEqual(parsed[0][1][7], 'shirts, gifts')

    def test_invalid(self):
        art_row = {
            'title': 'Art',
            'description': '',
            'image': 'https://example.com/derived/production/designs/1.jpg',
            'url': 'https://example.com/p',
            'source': 'Dashery / open-graph',
        }
        self.assertEqual(build([art_row], 'Board'), [])
        with self.assertRaises(ValueError):
            build([], 'Board', size=201)
        with self.assertRaises(ValueError):
            build([], 'Board', publish='2026-02-30')

    def test_dashery_mockup(self):
        row = {
            'title': 'Shirt',
            'description': '',
            'image': (
                'https://images.teepublic.com/derived/production/designs/'
                '123_1/456/i_m:bi_production_blanks_example,s_313,q_90.webp'
            ),
            'url': 'https://example.dashery.com/products/123-shirt',
            'source': 'Dashery / dashery listing',
        }
        self.assertEqual(len(build([row], 'T-Shirts')), 1)
        self.assertEqual(pin_issues(row), [])
        row['image'] = row['image'].replace('i_m:bi_production_blanks_example', 'i_p:c_191919,wmk')
        self.assertEqual(build([row], 'T-Shirts'), [])
        self.assertTrue(pin_issues(row))

    def test_duplicate_titles_and_retry(self):
        rows = [
            {
                'title': 'X' * 100,
                'description': '',
                'image': 'https://example.com/i.jpg',
                'url': f'https://example.com/p/{i}',
                'source': 'Shopify',
            }
            for i in range(3)
        ]
        out = [r for f in build(rows, 'Board', size=1) for r in csv.DictReader(io.StringIO(f))]
        self.assertEqual(len({r['Title'].casefold() for r in out}), 3)
        self.assertTrue(all(len(r['Title']) <= 100 for r in out))

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=FIELDS + ['error'])
        writer.writeheader()
        for idx, row in enumerate(out):
            row['Title'] = 'Same'
            row['Pinterest board'] = '=cmd()'
            row['Description'] = '+HYPERLINK("https://evil.test")'
            row['Keywords'] = '@SUM(1,2)'
            row['Thumbnail'] = '-1+1'
            row['error'] = 'duplicate title' if idx else ''
            writer.writerow(row)
        retry = list(csv.DictReader(io.StringIO(retry_report(buf.getvalue())[0])))
        self.assertEqual([r['Title'] for r in retry], ['Same (2)', 'Same (3)'])
        self.assertEqual(retry[0]['Pinterest board'], "'=cmd()")
        self.assertEqual(retry[0]['Description'], '\'+HYPERLINK("https://evil.test")')
        self.assertEqual(retry[0]['Keywords'], "'@SUM(1,2)")
        self.assertEqual(retry[0]['Thumbnail'], "'-1+1")
