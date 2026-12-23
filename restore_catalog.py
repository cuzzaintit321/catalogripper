"""Import an owner-provided historical catalog review CSV without network access."""
import argparse
import csv
import hashlib
import os
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit, urlunsplit

REQUIRED_COLUMNS = {'link', 'image_candidate', 'page_price', 'title', 'description'}
MAX_RECORDS_PER_HOST = 5000


def restore(path, db, source_host, target_host):
    """Import historical listings from CSV into SQLite without overwriting newer live records."""
    if not target_host.endswith('.dashery.com') or target_host.count('.') != 2:
        raise ValueError('Expected individual Dashery storefront hostname')
    os.makedirs(os.path.dirname(db) or '.', exist_ok=True)
    count = 0
    with open(path, encoding='utf-8-sig', newline='') as f, closing(sqlite3.connect(db, timeout=10.0)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('PRAGMA foreign_keys=ON')
        reader = csv.DictReader(f)
        if not reader.fieldnames or not REQUIRED_COLUMNS.issubset(reader.fieldnames):
            raise ValueError('Historical CSV missing required columns')
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = {
                r[0]: r[1]
                for r in conn.execute('SELECT url, id FROM products')
                if urlsplit(r[0]).hostname == target_host
            }
            total = conn.execute(
                'SELECT count(*) FROM products WHERE url LIKE ?',
                ('https://' + target_host + '/%',),
            ).fetchone()[0]
            for r in reader:
                try:
                    parsed_link = urlsplit(r['link'] or '')
                    parsed_img = urlsplit(r['image_candidate'] or '')
                except ValueError:
                    continue
                price = re.fullmatch(r'(\d+(?:\.\d{1,2})?) ([A-Z]{3})', (r['page_price'] or '').strip())
                title = r['title'] or ''
                if (
                    parsed_link.scheme != 'https'
                    or parsed_link.hostname != source_host
                    or not re.fullmatch(r'/products/\d+-[^/]+', parsed_link.path)
                    or not price
                    or not title.strip()
                ):
                    continue
                if (
                    parsed_img.scheme != 'https'
                    or parsed_img.hostname != 'images.teepublic.com'
                    or '/i_m' not in parsed_img.path
                    or 'wmk' in parsed_img.path.lower()
                ):
                    continue
                url = urlunsplit(('https', target_host, parsed_link.path, '', ''))
                key = hashlib.sha256((url + '|' + title).encode()).hexdigest()[:24]
                if url in existing:
                    continue  # retain newer live data
                if total >= MAX_RECORDS_PER_HOST:
                    break
                conn.execute(
                    'INSERT INTO products '
                    '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        key,
                        url,
                        title,
                        r['description'] or '',
                        r['image_candidate'],
                        price[1],
                        price[2],
                        '',
                        '',
                        '',
                        'Dashery / historical import',
                    ),
                )
                existing[url] = key
                total += 1
                count += 1
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Restore historical Dashery catalog records from CSV.')
    parser.add_argument('csv')
    parser.add_argument('--db', default=os.getenv('DB', 'data/catalog.db'))
    parser.add_argument('--source-host', required=True)
    parser.add_argument('--target-host', required=True)
    args = parser.parse_args()
    print('Imported', restore(args.csv, args.db, args.source_host, args.target_host), 'historical listings')
