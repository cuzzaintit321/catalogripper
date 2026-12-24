"""Catalog export readiness checks for Pinterest Pins and shopping feeds."""
import re

from pins import artwork_only, valid_url

_STOCK_MAP = {
    'made_to_order': 'in_stock',
    'instock': 'in_stock',
    'outofstock': 'out_of_stock',
    'preorder': 'preorder',
    'in_stock': 'in_stock',
    'out_of_stock': 'out_of_stock',
}


def pin_issues(r):
    """Return list of organic Pinterest Pin metadata issues for a record."""
    errors = []
    if not (r['title'] or '').strip():
        errors.append('Missing title')
    for key, label in [('url', 'product URL'), ('image', 'image URL')]:
        value = r[key] or ''
        if not valid_url(value):
            errors.append(('Invalid ' if value else 'Missing ') + label)
    if valid_url(r['image']) and artwork_only(r):
        errors.append('Artwork instead of merchandise')
    return errors


def stock_value(value):
    """Normalize extracted availability strings into Google/Meta/Pinterest stock values."""
    return _STOCK_MAP.get((value or '').lower(), '')


def issues(r):
    """Return list of shopping catalog metadata issues for a record."""
    errors = pin_issues(r)
    if not (r['description'] or '').strip():
        errors.append('Missing description')
    price = r['price'] or ''
    currency = r['currency'] or ''
    if not price:
        errors.append('Missing price')
    elif not re.fullmatch(r'\d+(?:\.\d{1,2})?', price):
        errors.append('Invalid price')
    if not currency:
        errors.append('Missing currency')
    elif not re.fullmatch('[A-Z]{3}', currency):
        errors.append('Invalid currency')
    if not stock_value(r['availability']):
        errors.append('Unknown availability')
    if (r['source'] or '') == 'Dashery / historical import':
        errors.append('Historical metadata requires verification')
    return errors
