"""Offline parsers for public, embedded storefront metadata; no extra requests."""
import json
import re
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

DASHERY_DETAIL = re.compile(
    r'^/(?:products|hoodie|crewneck-sweatshirt|long-sleeve-t-shirt|socks|hat|sticker|mug|kids-t-shirt)/\d+-[^/]+/?$'
)
_DASHERY_CATEGORIES = {
    'products': 'T-Shirt',
    'hoodie': 'Hoodie',
    'crewneck-sweatshirt': 'Crewneck Sweatshirt',
    'long-sleeve-t-shirt': 'Long Sleeve T-Shirt',
    'socks': 'Socks',
    'hat': 'Hat',
    'sticker': 'Sticker',
    'mug': 'Mug',
    'kids-t-shirt': 'Kids T-Shirt',
}
_PLATFORM_MARKERS = {
    'Shopify': ('cdn.shopify.com', 'shopify.theme', 'shopify-section'),
    'WooCommerce': ('woocommerce', 'wc-block'),
    'Magento': ('mage/cookies', 'magento', 'mage-init'),
    'BigCommerce': ('cdn11.bigcommerce.com', 'stencil-utils', 'bigcommerce'),
    'Dashery': ('dashery.com', 'dashery'),
}
_SHOPIFY_CURRENCIES = ('USD', 'CAD', 'AUD', 'GBP', 'EUR', 'NZD')


def _safe_split(url):
    try:
        return urlsplit(url)
    except ValueError:
        return None


def detect(soup, url):
    """Heuristically identify e-commerce platform from URL and page markup."""
    parsed = _safe_split(url)
    if parsed and (parsed.hostname or '').endswith('.dashery.com'):
        return 'Dashery'
    html = str(soup).lower()
    for platform, markers in _PLATFORM_MARKERS.items():
        if any(marker in html for marker in markers):
            return platform
    return 'Generic'


def shopify_products(soup, url):
    """Read explicitly embedded product objects with actual variant IDs and prices."""
    parsed_url = _safe_split(url)
    if not parsed_url:
        return
    for tag in soup.select('script[type="application/json"]'):
        try:
            obj = json.loads(tag.string or tag.get_text())
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        product = obj.get('product', obj)
        if not isinstance(product, dict) or not product.get('title') or not isinstance(product.get('variants'), list):
            continue
        if not product.get('handle') or '/products/' + str(product['handle']) not in parsed_url.path:
            continue
        for variant in product['variants']:
            if not isinstance(variant, dict) or not variant.get('id'):
                continue
            # Shopify Liquid product JSON represents prices in minor units; only accept integers.
            price = variant.get('price')
            currency = obj.get('currency') or product.get('currency') or ''
            if currency in _SHOPIFY_CURRENCIES and type(price) is int:
                price = str(Decimal(price) / 100)
            else:
                price = ''
            query = dict(parse_qsl(parsed_url.query))
            query['variant'] = str(variant['id'])
            link = urlunsplit(parsed_url._replace(query=urlencode(query)))
            image = variant.get('featured_image') or product.get('featured_image') or ''
            if isinstance(image, dict):
                image = image.get('src') or image.get('url') or ''
            variant_title = variant.get('title')
            full_title = product['title'] + (
                ' – ' + variant_title if variant_title and variant_title != 'Default Title' else ''
            )
            yield (
                {
                    'name': full_title,
                    'description': product.get('description', ''),
                    'brand': product.get('vendor', ''),
                    'image': image,
                },
                {
                    'url': link,
                    'sku': variant.get('sku') or str(variant['id']),
                    'price': price,
                    'priceCurrency': currency,
                    'availability': {True: 'InStock', False: 'OutOfStock'}.get(variant.get('available'), ''),
                },
            )


def _microdata_prop(container, name):
    el = container.select_one(f'[itemprop="{name}"]')
    if not el:
        return ''
    return el.get('content') or el.get('href') or el.get('src') or el.get_text(' ', strip=True)


def microdata(soup):
    """Extract Schema.org Product items encoded with HTML microdata attributes."""
    for item in soup.select('[itemscope][itemtype]'):
        if not item.get('itemtype', '').rstrip('/').endswith('/Product'):
            continue
        yield (
            {k: _microdata_prop(item, k) for k in ('name', 'description', 'image', 'brand', 'sku')},
            {k: _microdata_prop(item, k) for k in ('price', 'priceCurrency', 'availability', 'url')},
        )


def dashery_product(soup, url):
    """Use actual fetched storefront URL, not cross-domain OG canonical aliases."""
    parsed = _safe_split(url)
    if not parsed or not DASHERY_DETAIL.fullmatch('/' + parsed.path.lstrip('/')):
        return

    def meta(key):
        el = soup.find('meta', property=key)
        return el.get('content', '') if el else ''

    if meta('og:type') != 'product':
        return
    title = soup.title.get_text(strip=True).split(' | ')[0] if soup.title else meta('og:title')
    # OG images are artwork previews, not merchandise. Prefer front mockups only.
    image = ''
    for img in soup.select('img.mockup_front.jsProductMainImage, img.mockup_front, img.mockup.jsProductMainImage'):
        picture = img.find_parent('picture')
        candidates = [img.get('src', ''), img.get('data-src', '')]
        if picture:
            candidates.extend(
                x.get('srcset', '').split()[0]
                for x in picture.select('source[srcset]')
                if x.get('srcset', '').strip()
            )
        for src in candidates:
            if src.startswith(('https://', '//')) and 'wmk' not in src.lower() and '/i_p' not in src.lower():
                image = urljoin(url, src)
                break
        if image:
            break
    if not image:
        return

    category = parsed.path.strip('/').split('/')[0]
    kind = _DASHERY_CATEGORIES[category]
    if kind.lower() not in title.lower():
        title = title + ' – ' + kind
    price = meta('og:price:amount')
    currency = meta('og:price:currency')
    if not re.fullmatch(r'\d+(?:\.\d{1,2})?', price) or not re.fullmatch(r'[A-Z]{3}', currency):
        return
    yield (
        {'name': title, 'description': meta('og:description'), 'image': image},
        {
            'url': urlunsplit(parsed._replace(path='/' + parsed.path.strip('/'), query='', fragment='')),
            'price': price,
            'priceCurrency': currency,
        },
    )


def dashery_cards(soup, url):
    """Extract visible merchandise cards, not analytics prices or artwork."""
    base = _safe_split(url)
    if not base:
        return
    for tile in soup.select('.tp-design-tile[data-currency-code]'):
        anchor = tile.select_one('a.tp-design-tile__title_link[href]')
        preview = tile.select_one('a[data-image-type="mockup"] picture')
        if not anchor or not preview:
            continue
        link = urljoin(url, anchor['href'])
        parsed_link = _safe_split(link)
        if not parsed_link or parsed_link.hostname != base.hostname or not DASHERY_DETAIL.fullmatch(parsed_link.path):
            continue
        title = anchor.get_text(' ', strip=True)
        currency = tile.get('data-currency-code', '')
        pricing = tile.select_one('.tp-design-tile__pricing')
        if not pricing:
            continue
        sale = pricing.select_one('[class*="price--sale"], [class*="price--discount"]')
        regular = pricing.select_one('.tp-design-tile__price--regular')
        price_tag = sale or regular
        if not price_tag:
            continue
        price_text = price_tag.get_text(' ', strip=True)
        match = re.fullmatch(r'\s*(?:US\s*)?\$\s*(\d+(?:\.\d{1,2})?)\s*', price_text)
        if not match or currency != 'USD' or not title:
            continue
        candidates = [
            x.get('srcset', '').split()[0]
            for x in preview.select('source[srcset]')
            if x.get('srcset', '').strip()
        ]
        img = preview.find('img')
        if img:
            candidates.extend([img.get('data-src', ''), img.get('src', '')])
        image = next(
            (
                urljoin(url, x)
                for x in candidates
                if x.startswith(('https://', '//')) and '/i_m' in x and 'wmk' not in x.lower()
            ),
            '',
        )
        if not image:
            continue
        desc = tile.select_one('.tp-design-tile__seo-description')
        yield (
            {
                'name': title,
                'image': image,
                'description': desc.get_text(' ', strip=True).removeprefix('Description:').strip() if desc else '',
            },
            {
                'url': urlunsplit(parsed_link._replace(query='', fragment='')),
                'price': match.group(1),
                'priceCurrency': currency,
            },
        )


def dashery_next(soup, url):
    """Follow only the storefront's explicit next-page link."""
    base = _safe_split(url)
    anchor = soup.select_one('nav.pagination a[rel~="next"][href]')
    if not base or not anchor:
        return []
    parsed_next = _safe_split(urljoin(url, anchor['href']))
    if not parsed_next:
        return []
    query = dict(parse_qsl(parsed_next.query))
    if parsed_next.hostname != base.hostname or not query.get('page', '').isdigit():
        return []
    filtered_query = urlencode({k: v for k, v in query.items() if not k.startswith('utm_')})
    return [urlunsplit(parsed_next._replace(query=filtered_query, fragment=''))]
