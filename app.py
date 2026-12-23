"""CatalogRipper Flask application and ethical storefront crawler."""
import csv
import hashlib
import hmac
import html
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import time
import zipfile
from collections import Counter, deque
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError as XmlParseError
from defusedxml.ElementTree import fromstring as xml_fromstring
from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)
from requests.adapters import HTTPAdapter
from urllib3 import PoolManager
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import (
    ConnectTimeoutError,
    NameResolutionError,
    NewConnectionError,
)
from urllib3.util import connection as urllib3_connection
from werkzeug.exceptions import HTTPException

from adapters import (
    DASHERY_DETAIL,
    dashery_cards,
    dashery_next,
    dashery_product,
    detect,
    microdata,
    shopify_products,
)
from pins import build as build_pins
from pins import eligible as eligible_pins
from pins import retry_report, sanitize_csv_cell
from readiness import issues, pin_issues, stock_value

logging.basicConfig(
    level=getattr(logging, os.getenv('LOG_LEVEL', 'INFO').upper(), logging.INFO),
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
)
logger = logging.getLogger('catalogripper')

app = Flask(__name__)
DB = os.getenv('DB', 'data/catalog.db')
app.config.update(
    SECRET_KEY=os.getenv('SECRET_KEY') or secrets.token_bytes(32),
    MAX_CONTENT_LENGTH=int(os.getenv('MAX_CONTENT_LENGTH', str(6 * 1024 * 1024))),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.getenv('SESSION_COOKIE_SECURE', '').lower() in ('1', 'true', 'yes'),
)

AGENT = 'CatalogRipper/2.12'
MAX_PRODUCTS = 5000
MAX_PAGES = 15000
MAX_SECONDS = 12 * 3600
MAX_RESPONSE_BYTES = 20_000_000
MAX_COOLDOWN_SECONDS = 30 * 86400
MARKETPLACES = (
    'amazon',
    'ebay',
    'walmart',
    'etsy',
    'aliexpress',
    'temu',
    'alibaba',
    'mercari',
    'rakuten',
    'shein',
    'target',
)
_BLOCKED_EXACT_HOSTS = {'localhost', 'localhost.localdomain', 'ip6-localhost', 'ip6-loopback'}
_BLOCKED_HOST_SUFFIXES = ('.localhost', '.local', '.internal', '.localdomain')
FIELDS = ['id', 'url', 'title', 'description', 'image', 'price', 'currency', 'availability', 'brand', 'sku', 'source']

_XML_INVALID_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SKIP_PATH_RE = re.compile(r'/(cart|checkout|account|login|logout|search)(/|\?|$)', re.IGNORECASE)
_ASSET_EXT_RE = re.compile(r'\.(jpg|png|webp|pdf|zip|css|js|svg|gif|mp4)(\?|$)', re.IGNORECASE)
_PRIORITY_PATH_RE = re.compile(
    r'/products?/|/shop/|/collections/|/category/|/catalog/|/p/|[?&]page=',
    re.IGNORECASE,
)

_ALLOWED_TEXT_TYPES = (
    'text/html',
    'application/xhtml+xml',
    'text/plain',
    'application/xml',
    'text/xml',
    'application/rss+xml',
)

_HOME_COUNT_SQL = """
    SELECT count(*) FROM products
    WHERE (title LIKE ? OR sku LIKE ? OR source LIKE ? OR url LIKE ?)
      AND (? = '' OR source LIKE ?)
      AND (
        ? = ''
        OR (? = 'in' AND lower(availability) IN ('instock', 'in_stock', 'made_to_order'))
        OR (? = 'out' AND lower(availability) IN ('outofstock', 'out_of_stock'))
      )
"""
_HOME_SELECT_BY_SORT = {
    'recent': """
        SELECT * FROM products
        WHERE (title LIKE ? OR sku LIKE ? OR source LIKE ? OR url LIKE ?)
          AND (? = '' OR source LIKE ?)
          AND (
            ? = ''
            OR (? = 'in' AND lower(availability) IN ('instock', 'in_stock', 'made_to_order'))
            OR (? = 'out' AND lower(availability) IN ('outofstock', 'out_of_stock'))
          )
        ORDER BY rowid DESC LIMIT 48 OFFSET ?
    """,
    'title': """
        SELECT * FROM products
        WHERE (title LIKE ? OR sku LIKE ? OR source LIKE ? OR url LIKE ?)
          AND (? = '' OR source LIKE ?)
          AND (
            ? = ''
            OR (? = 'in' AND lower(availability) IN ('instock', 'in_stock', 'made_to_order'))
            OR (? = 'out' AND lower(availability) IN ('outofstock', 'out_of_stock'))
          )
        ORDER BY title COLLATE NOCASE, id LIMIT 48 OFFSET ?
    """,
    'price': """
        SELECT * FROM products
        WHERE (title LIKE ? OR sku LIKE ? OR source LIKE ? OR url LIKE ?)
          AND (? = '' OR source LIKE ?)
          AND (
            ? = ''
            OR (? = 'in' AND lower(availability) IN ('instock', 'in_stock', 'made_to_order'))
            OR (? = 'out' AND lower(availability) IN ('outofstock', 'out_of_stock'))
          )
        ORDER BY currency, CAST(price AS REAL), id LIMIT 48 OFFSET ?
    """,
}

state = {'status': 'idle', 'pages': 0, 'products': 0, 'message': ''}
_state_lock = threading.Lock()
lock = threading.Lock()
stop = threading.Event()
_db_init_lock = threading.Lock()
_initialized_dbs = set()


class CrawlError(RuntimeError):
    """Expected operational error during crawling suitable for operator display."""


def _update_state(**updates):
    with _state_lock:
        state.update(updates)


def _get_state():
    with _state_lock:
        return dict(state)


def _db_path():
    return app.config.get('DB') or DB


def _ensure_schema(conn):
    conn.execute(
        'CREATE TABLE IF NOT EXISTS crawl_checkpoint '
        '(url TEXT PRIMARY KEY, next_url TEXT, pages INTEGER, cooldown REAL)'
    )
    conn.execute(
        'CREATE TABLE IF NOT EXISTS products '
        '(id TEXT PRIMARY KEY, url TEXT, title TEXT, description TEXT, image TEXT, '
        'price TEXT, currency TEXT, availability TEXT, brand TEXT, sku TEXT, source TEXT)'
    )
    conn.execute('CREATE INDEX IF NOT EXISTS idx_products_url ON products(url)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_products_source ON products(source)')


def _open_db(path):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA busy_timeout=5000')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def init_db(path=None):
    """Create database schema if needed and record initialization."""
    target = path or _db_path()
    with _db_init_lock:
        conn = _open_db(target)
        try:
            with conn:
                _ensure_schema(conn)
            _initialized_dbs.add(os.path.abspath(target))
        finally:
            conn.close()


@contextmanager
def get_db():
    """Yield an initialized SQLite connection that commits/rolls back and always closes."""
    path = _db_path()
    abs_path = os.path.abspath(path)
    if abs_path not in _initialized_dbs:
        init_db(path)
    conn = _open_db(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def db():
    """Legacy connection helper retained for compatibility; callers must close it."""
    path = _db_path()
    abs_path = os.path.abspath(path)
    if abs_path not in _initialized_dbs:
        init_db(path)
    return _open_db(path)


init_db()


def is_public_ip(addr):
    """Return True only for globally routable unicast public IP addresses."""
    try:
        ip = ipaddress.ip_address(str(addr).split('%', 1)[0])
    except ValueError:
        return False
    if getattr(ip, 'ipv4_mapped', None) is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    )


def blocked(host):
    """Return True if host is empty, non-public, internal, or a blocked marketplace."""
    normalized = (host or '').lower().rstrip('.')
    if not normalized:
        return True
    if normalized in _BLOCKED_EXACT_HOSTS or any(normalized.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        return True
    stripped = normalized.strip('[]').split('%', 1)[0]
    try:
        ipaddress.ip_address(stripped)
        return not is_public_ip(stripped)
    except ValueError:
        pass
    return any(label in MARKETPLACES for label in normalized.split('.'))


def host_key(host):
    """Normalize hostname by lowercasing and stripping leading www."""
    return (host or '').lower().rstrip('.').removeprefix('www.')


def canonical(url):
    """Normalize HTTP(S) URLs and reject credentials or malformed URLs."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ''
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        return ''
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or '/', parsed.query, ''))


def _resolve_and_validate_ips(hostname, port):
    """Resolve hostname via DNS and verify every returned address is globally routable."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    if not infos:
        raise CrawlError('DNS resolution returned no addresses')
    for info in infos:
        if not is_public_ip(info[4][0]):
            raise ValueError('Non-public network address')
    return infos


def _pinned_create_connection(
    address,
    timeout=urllib3_connection._DEFAULT_TIMEOUT,
    source_address=None,
    socket_options=None,
):
    """Resolve DNS once, validate every IP, and connect directly to the validated sockaddr."""
    host, port = address
    if host.startswith('['):
        host = host.strip('[]')
    infos = _resolve_and_validate_ips(host, port)
    err = None
    for af, socktype, proto, _, sockaddr in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if callable(getattr(urllib3_connection, '_set_socket_options', None)):
                urllib3_connection._set_socket_options(sock, socket_options)
            elif socket_options:
                for opt in socket_options:
                    sock.setsockopt(*opt)
            if timeout is not urllib3_connection._DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            err = exc
            if sock is not None:
                sock.close()
    if err is not None:
        raise err
    raise OSError('Unable to connect to validated host')


class _SafeHTTPConnection(HTTPConnection):
    def _new_conn(self):
        try:
            sock = _pinned_create_connection(
                (self._dns_host, self.port),
                self.timeout,
                source_address=self.source_address,
                socket_options=self.socket_options,
            )
        except ValueError:
            raise
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc
        except TimeoutError as exc:
            raise ConnectTimeoutError(
                self, f'Connection to {self.host} timed out. (connect timeout={self.timeout})'
            ) from exc
        except OSError as exc:
            raise NewConnectionError(self, f'Failed to establish a new connection: {exc}') from exc
        sys.audit('http.client.connect', self, self.host, self.port)
        return sock


class _SafeHTTPSConnection(HTTPSConnection):
    def _new_conn(self):
        try:
            sock = _pinned_create_connection(
                (self._dns_host, self.port),
                self.timeout,
                source_address=self.source_address,
                socket_options=self.socket_options,
            )
        except ValueError:
            raise
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc
        except TimeoutError as exc:
            raise ConnectTimeoutError(
                self, f'Connection to {self.host} timed out. (connect timeout={self.timeout})'
            ) from exc
        except OSError as exc:
            raise NewConnectionError(self, f'Failed to establish a new connection: {exc}') from exc
        sys.audit('http.client.connect', self, self.host, self.port)
        return sock


class _SafeHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _SafeHTTPConnection


class _SafeHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _SafeHTTPSConnection


class SafeHTTPAdapter(HTTPAdapter):
    """Requests adapter enforcing SSRF DNS pinning and disabling proxy tunneling."""

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        manager = PoolManager(num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs)
        manager.pool_classes_by_scheme = {
            'http': _SafeHTTPConnectionPool,
            'https': _SafeHTTPSConnectionPool,
        }
        self.poolmanager = manager

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        raise ValueError('Proxies are disabled for SSRF protection')


def scalar(x):
    """Coerce nested JSON-LD string/dict/list fields into a single string."""
    if isinstance(x, dict):
        return scalar(x.get('name') or x.get('url') or x.get('contentUrl'))
    if isinstance(x, list):
        return scalar(x[0]) if x else ''
    return str(x) if x is not None else ''


def walk(x):
    """Recursively yield all dict nodes inside a nested JSON structure."""
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


def extract(raw, url):
    """Extract normalized product records and same-page links from storefront HTML."""
    soup = BeautifulSoup(raw, 'html.parser')
    rows = []
    platform = detect(soup, url)

    def meta(key):
        tag = (
            soup.find('meta', attrs={'property': key})
            or soup.find('meta', attrs={'name': key})
            or soup.find('meta', attrs={'itemprop': key})
        )
        return tag.get('content', '') if tag else ''

    def add(product_data, offer_data, source):
        link = canonical(urljoin(url, scalar(offer_data.get('url') or product_data.get('url')) or url)) or url
        title = scalar(product_data.get('name'))
        sku = scalar(offer_data.get('sku') or product_data.get('sku'))
        if not title:
            return
        price = scalar(offer_data.get('price'))
        currency = scalar(offer_data.get('priceCurrency'))
        raw_image = scalar(offer_data.get('image') or product_data.get('image'))
        image = canonical(urljoin(url, raw_image)) if raw_image else ''
        key = hashlib.sha256((link + '|' + (sku or title)).encode()).hexdigest()[:24]
        rows.append(
            {
                'id': key,
                'url': link,
                'title': title,
                'description': BeautifulSoup(scalar(product_data.get('description')), 'html.parser').get_text(
                    ' ', strip=True
                ),
                'image': image,
                'price': price,
                'currency': currency,
                'availability': scalar(offer_data.get('availability')).rsplit('/', 1)[-1],
                'brand': scalar(product_data.get('brand')),
                'sku': sku,
                'source': platform + ' / ' + source,
            }
        )

    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text())
        except (ValueError, TypeError):
            continue
        for node in walk(data):
            types = node.get('@type', [])
            types = [types] if isinstance(types, str) else types
            if not isinstance(types, list) or not any(str(t).rsplit('/', 1)[-1] == 'Product' for t in types):
                continue
            offers = node.get('offers', [])
            offers = [offers] if isinstance(offers, dict) else offers
            # AggregateOffer ranges are not individual purchasable offers.
            offers = (
                [o for o in offers if isinstance(o, dict) and o.get('@type') != 'AggregateOffer']
                if isinstance(offers, list)
                else []
            )
            for offer in offers or [{}]:
                add(node, offer, 'json-ld')
            variants = node.get('hasVariant', []) if isinstance(node.get('hasVariant'), list) else []
            for variant in variants:
                if isinstance(variant, dict) and not variant.get('@type'):
                    variant_offer = variant.get('offers', {})
                    add(
                        {**node, **variant},
                        variant_offer if isinstance(variant_offer, dict) else {},
                        'variant',
                    )

    if platform == 'Dashery':
        rows.clear()
        for product_data, offer_data in dashery_product(soup, url):
            add(product_data, offer_data, 'dashery detail')
        if not rows:
            for product_data, offer_data in dashery_cards(soup, url):
                add(product_data, offer_data, 'dashery listing')

    if platform == 'Shopify':
        variants = list(shopify_products(soup, url))
        if variants:
            rows.clear()
            for product_data, offer_data in variants:
                add(product_data, offer_data, 'embedded variants')

    if not rows and platform != 'Dashery':
        for product_data, offer_data in microdata(soup):
            add(product_data, offer_data, 'microdata')

    if not rows and platform != 'Dashery' and (
        meta('og:type') == 'product' or meta('product:price:amount') or meta('og:price:amount')
    ):
        add(
            {
                'name': meta('og:title') or (soup.title.get_text(strip=True) if soup.title else ''),
                'description': meta('og:description'),
                'image': meta('og:image'),
            },
            {
                'price': meta('product:price:amount') or meta('og:price:amount'),
                'priceCurrency': meta('product:price:currency') or meta('og:price:currency'),
                'availability': meta('product:availability'),
            },
            'open-graph',
        )

    rows = list({r['id']: r for r in rows}.values())
    links = [canonical(urljoin(url, a['href'])) for a in soup.select('a[href]')]
    if platform == 'Dashery' and any(r['source'] == 'Dashery / dashery listing' for r in rows):
        return rows, dashery_next(soup, url)
    if platform == 'Dashery':
        normalized = []
        for link in links:
            if not link:
                normalized.append(link)
                continue
            parsed_link = urlsplit(link)
            if DASHERY_DETAIL.fullmatch('/' + parsed_link.path.lstrip('/')):
                normalized.append(urlunsplit(parsed_link._replace(path='/' + parsed_link.path.lstrip('/'))))
            else:
                normalized.append(link)
        links = normalized
    return rows, links


def _is_text_response(content_type):
    if not content_type:
        return True
    mime = content_type.split(';', 1)[0].strip().lower()
    return mime in _ALLOWED_TEXT_TYPES or mime.endswith('+xml')


def _parse_retry_after(header_value):
    wait = 3600.0
    if not header_value:
        return wait
    try:
        wait = max(wait, float(int(header_value)))
    except ValueError:
        try:
            wait = max(wait, parsedate_to_datetime(header_value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    return min(wait, float(MAX_COOLDOWN_SECONDS))


def crawl(start, limit):
    """Run a polite, single-host storefront crawl in a background thread."""
    session = None
    try:
        with get_db() as conn:
            checkpoint = conn.execute('SELECT * FROM crawl_checkpoint WHERE url = ?', (start,)).fetchone()
            cooldown = max(
                (
                    (r['cooldown'] or 0)
                    for r in conn.execute('SELECT url, cooldown FROM crawl_checkpoint')
                    if host_key(urlsplit(r['url']).hostname) == host_key(urlsplit(start).hostname)
                ),
                default=0,
            )
        if cooldown > time.time():
            _update_state(
                status='stopped',
                message='Rate-limit cooldown active; retry after '
                + time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(cooldown)),
            )
            return

        pending = checkpoint['next_url'] if checkpoint and checkpoint['next_url'] else start
        completed = checkpoint['pages'] if checkpoint and checkpoint['next_url'] else 0
        _update_state(pages=completed)

        def save_checkpoint(next_url, cooldown_until=0):
            with get_db() as conn:
                conn.execute(
                    'INSERT OR REPLACE INTO crawl_checkpoint VALUES (?, ?, ?, ?)',
                    (start, next_url, _get_state()['pages'], cooldown_until),
                )

        session = requests.Session()
        session.trust_env = False
        session.mount('http://', SafeHTTPAdapter())
        session.mount('https://', SafeHTTPAdapter())
        session.headers['User-Agent'] = AGENT

        origin = urlsplit(start)
        host = host_key(origin.hostname)
        last = 0.0
        started = time.monotonic()
        requests_count = 0
        delay = 10.0

        def fetch(u, redirects=0, check_robots=True):
            nonlocal last, requests_count
            if stop.is_set() or time.monotonic() - started >= MAX_SECONDS or requests_count >= MAX_PAGES:
                raise CrawlError('Scan stopped or request/time budget reached')
            requests_count += 1
            parsed = urlsplit(u)
            if (
                parsed.scheme not in ('http', 'https')
                or blocked(parsed.hostname)
                or host_key(parsed.hostname) != host
                or parsed.port not in (None, 80, 443)
            ):
                raise ValueError('Outside permitted host or port')
            _resolve_and_validate_ips(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
            if check_robots and not robots.can_fetch(AGENT, u):
                return None, u
            time.sleep(max(0.0, delay - (time.monotonic() - last)))
            last = time.monotonic()
            with session.get(u, timeout=(8, 20), allow_redirects=False, stream=True) as resp:
                if resp.status_code == 429:
                    save_checkpoint(pending, time.time() + _parse_retry_after(resp.headers.get('Retry-After', '')))
                if resp.status_code in (401, 403, 429):
                    raise CrawlError(
                        f'Access denied or rate limited: {resp.status_code}; '
                        f'Retry-After: {resp.headers.get("Retry-After", "not supplied")}'
                    )
                if 300 <= resp.status_code < 400:
                    target = canonical(urljoin(u, resp.headers.get('Location', '')))
                    if not target or redirects >= 5 or host_key(urlsplit(target).hostname) != host:
                        raise CrawlError(f'Redirect outside authorized storefront or redirect loop: {target}')
                    if urlsplit(u).scheme == 'https' and urlsplit(target).scheme != 'https':
                        raise CrawlError('HTTPS downgrade refused')
                    resp.close()
                    return fetch(target, redirects + 1, check_robots)
                if resp.status_code == 404:
                    return None, u
                resp.raise_for_status()
                if not _is_text_response(resp.headers.get('Content-Type', '')):
                    return None, u
                chunks = []
                total_bytes = 0
                for chunk in resp.iter_content(65536):
                    total_bytes += len(chunk)
                    if total_bytes > MAX_RESPONSE_BYTES:
                        raise ValueError('Response too large')
                    chunks.append(chunk)
                return b''.join(chunks), u

        robots = RobotFileParser()
        raw_robots, _ = fetch(f'{origin.scheme}://{origin.netloc}/robots.txt', check_robots=False)
        robots.parse(raw_robots.decode(errors='replace').splitlines() if raw_robots else [])
        delay = max(delay, robots.crawl_delay(AGENT) or robots.crawl_delay('*') or 0)

        queue = deque([pending])
        seen = set()
        listing_mode = (origin.hostname or '').endswith('.dashery.com')
        maps = deque(
            [] if listing_mode else (robots.site_maps() or [f'{origin.scheme}://{origin.netloc}/sitemap.xml'])
        )
        mapseen = set()

        while maps and len(mapseen) < 30 and not stop.is_set():
            map_url = canonical(maps.popleft())
            if (
                not map_url
                or map_url in mapseen
                or host_key(urlsplit(map_url).hostname) != host
                or not robots.can_fetch(AGENT, map_url)
            ):
                continue
            mapseen.add(map_url)
            raw_map, _ = fetch(map_url)
            if not raw_map:
                continue
            try:
                root = xml_fromstring(raw_map)
            except (XmlParseError, DefusedXmlException, ValueError, TypeError) as exc:
                logger.warning('Skipping invalid sitemap XML from %s: %s', map_url, exc)
                continue
            locs = [e.text.strip() for e in root.iter() if e.tag.rsplit('}', 1)[-1] == 'loc' and e.text]
            if root.tag.rsplit('}', 1)[-1] == 'sitemapindex':
                maps.extend(locs[:100])
            else:
                queue.extend(locs[: limit * 4])

        while queue and _get_state()['pages'] < limit and not stop.is_set():
            u = canonical(queue.popleft())
            if not u or u in seen or host_key(urlsplit(u).hostname) != host or not robots.can_fetch(AGENT, u):
                continue
            seen.add(u)
            if _SKIP_PATH_RE.search(u) or _ASSET_EXT_RE.search(u):
                continue
            pending = u
            _update_state(message='Fetching ' + u)
            raw_page, final_url = fetch(u)
            if not raw_page:
                continue
            if b'cf_chl_opt' in raw_page or b'Just a moment...' in raw_page:
                raise CrawlError('Challenge page: scan stopped')
            rows, links = extract(raw_page, final_url)
            with _state_lock:
                state['pages'] += 1

            with get_db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                existing = {
                    r['id']
                    for r in conn.execute('SELECT id, url FROM products')
                    if host_key(urlsplit(r['url']).hostname) == host
                }
                for row in rows:
                    if host_key(urlsplit(row['url']).hostname) != host:
                        continue
                    if row['source'] in ('Dashery / dashery detail', 'Dashery / dashery listing'):
                        for old in conn.execute(
                            'SELECT id, url FROM products WHERE source LIKE ?', ('Dashery / %',)
                        ).fetchall():
                            if old['id'] != row['id'] and old['url'] == row['url']:
                                conn.execute('DELETE FROM products WHERE id = ?', (old['id'],))
                                existing.discard(old['id'])
                    if row['id'] not in existing and len(existing) >= MAX_PRODUCTS:
                        break
                    prior = conn.execute('SELECT availability FROM products WHERE id = ?', (row['id'],)).fetchone()
                    if prior and prior['availability'] == 'made_to_order' and not stock_value(row['availability']):
                        row['availability'] = 'made_to_order'
                    conn.execute(
                        'INSERT OR REPLACE INTO products '
                        '(id, url, title, description, image, price, currency, availability, brand, sku, source) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        [row[k] for k in FIELDS],
                    )
                    existing.add(row['id'])
                product_count = len(existing)
            _update_state(products=product_count)
            if product_count >= MAX_PRODUCTS:
                _update_state(status='complete', message='5,000 product record limit reached for this host.')
                return
            if listing_mode and any(r['source'] == 'Dashery / dashery listing' for r in rows):
                queue.clear()
                queue.extend(x for x in links if x not in seen)
                save_checkpoint(queue[0] if queue else '')
                continue
            # Prioritize actual detail pages over category and pagination links.
            for link in sorted(links, key=lambda x: bool(DASHERY_DETAIL.fullmatch(urlsplit(x).path))):
                if link and host_key(urlsplit(link).hostname) == host and link not in seen and len(queue) < limit * 10:
                    if DASHERY_DETAIL.fullmatch(urlsplit(link).path) or _PRIORITY_PATH_RE.search(link):
                        queue.appendleft(link)
                    else:
                        queue.append(link)

        _update_state(
            status='stopped' if stop.is_set() else 'complete',
            message='Review extracted data before publishing.',
        )
    except (CrawlError, ValueError, requests.RequestException, OSError) as exc:
        logger.warning('Crawl stopped: %s', exc)
        _update_state(status='stopped', message=str(exc))
    except Exception:
        logger.exception('Unexpected crawl failure')
        _update_state(status='stopped', message='Scan stopped due to an unexpected internal error.')
    finally:
        if session is not None:
            session.close()
        if lock.locked():
            lock.release()


@app.context_processor
def inject_security_context():
    """Expose per-session CSRF token generator to templates."""

    def csrf_token():
        token = session.get('_csrf_token')
        if not token:
            token = secrets.token_urlsafe(32)
            session['_csrf_token'] = token
        return token

    return {'csrf_token': csrf_token}


@app.before_request
def enforce_csrf_and_origin():
    """Require same-origin headers and matching CSRF token on state-changing requests."""
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return
    if request.headers.get('Sec-Fetch-Site') == 'cross-site':
        abort(403)
    origin = request.headers.get('Origin')
    if origin:
        try:
            parsed_origin = urlsplit(origin)
        except ValueError:
            abort(403)
        if parsed_origin.scheme not in ('http', 'https') or parsed_origin.netloc.lower() != request.host.lower():
            abort(403)
    else:
        referer = request.headers.get('Referer')
        if referer:
            try:
                parsed_ref = urlsplit(referer)
            except ValueError:
                abort(403)
            if parsed_ref.netloc.lower() != request.host.lower():
                abort(403)

    expected = session.get('_csrf_token') or ''
    submitted = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token') or ''
    if not expected or not submitted or not hmac.compare_digest(str(submitted), str(expected)):
        abort(403)


@app.after_request
def add_security_headers(response):
    """Apply baseline security headers and strict CSP to every response."""
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' https: http: data:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
    )
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=(), payment=()')
    response.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
    response.headers.setdefault('Cross-Origin-Resource-Policy', 'same-origin')
    if not request.path.startswith('/static/'):
        response.headers.setdefault('Cache-Control', 'no-store')
    return response


@app.errorhandler(HTTPException)
def handle_http_error(err):
    """Return clean HTTP error responses without leaking internal details."""
    code = err.code or 500
    if code == 400:
        return Response(err.description or 'Bad request.', status=400, mimetype='text/plain')
    messages = {
        403: 'Forbidden: invalid origin or missing security token.',
        404: 'Resource not found.',
        409: 'Conflict: action cannot run while another operation is active.',
        413: 'Payload too large.',
    }
    return Response(messages.get(code, 'Request failed.'), status=code, mimetype='text/plain')


@app.errorhandler(Exception)
def handle_unexpected_error(err):
    """Log unexpected server errors internally and return a generic 500 response."""
    logger.exception('Unhandled application error: %s', err)
    return Response('Internal server error.', status=500, mimetype='text/plain')


@app.get('/healthz')
def healthz():
    """Verify application and SQLite database availability for container healthchecks."""
    try:
        with get_db() as conn:
            conn.execute('SELECT 1').fetchone()
        return jsonify({'status': 'ok'})
    except sqlite3.Error:
        logger.exception('Healthcheck database probe failed')
        return jsonify({'status': 'degraded'}), 503


@app.get('/')
def home():
    """Render main dashboard with filtered, sorted, paginated extracted products."""
    q = request.args.get('q', '')[:200]
    page = max(1, request.args.get('page', 1, type=int))
    pattern = '%' + q + '%'
    view = request.args.get('view', 'grid')
    view = view if view in ('grid', 'list') else 'grid'
    source = request.args.get('source', '')[:200]
    stock = request.args.get('stock', '')
    stock = stock if stock in ('in', 'out') else ''
    sort = request.args.get('sort', 'recent')
    select_sql = _HOME_SELECT_BY_SORT.get(sort, _HOME_SELECT_BY_SORT['recent'])
    if sort not in _HOME_SELECT_BY_SORT:
        sort = 'recent'

    source_like = (source + ' / %') if source else ''
    filter_params = (pattern, pattern, pattern, pattern, source, source_like, stock, stock, stock)

    with get_db() as conn:
        allrows = conn.execute('SELECT * FROM products').fetchall()
        count = conn.execute(_HOME_COUNT_SQL, filter_params).fetchone()[0]
        pages = max(1, (count + 47) // 48)
        page = min(page, pages)
        rows = conn.execute(select_sql, filter_params + ((page - 1) * 48,)).fetchall()

    stats = {
        'total': len(allrows),
        'images': sum(bool(r['image']) for r in allrows),
        'review': sum(bool(issues(r)) for r in allrows),
        'domains': len({urlsplit(r['url']).hostname for r in allrows}),
        'pins': len(list(eligible_pins(allrows))),
        'shopping': sum(not issues(r) for r in allrows),
    }
    hosts = sorted({urlsplit(r['url']).hostname for r in allrows if urlsplit(r['url']).hostname})
    breakdown = Counter(issue for r in allrows for issue in issues(r))
    sources = sorted({r['source'].split(' / ')[0] for r in allrows if r['source']})
    return render_template(
        'dashboard.html',
        rows=rows,
        count=count,
        state=_get_state(),
        q=q,
        page=page,
        pages=pages,
        view=view,
        source=source,
        sources=sources,
        stock=stock,
        sort=sort,
        stats=stats,
        issues=issues,
        pin_issues=pin_issues,
        breakdown=breakdown.most_common(),
        stock_value=stock_value,
        hosts=hosts,
    )


@app.post('/availability')
def set_availability():
    """Confirm and mark unknown availability as made_to_order for a storefront host."""
    host = request.form.get('host', '')
    if not host or request.form.get('confirmed') != 'yes':
        abort(400)
    if not lock.acquire(False):
        return 'Stop the active scan before editing availability.', 409
    try:
        with get_db() as conn:
            ids = [
                r['id']
                for r in conn.execute('SELECT id, url, availability FROM products')
                if urlsplit(r['url']).hostname == host and not stock_value(r['availability'])
            ]
            conn.executemany("UPDATE products SET availability = 'made_to_order' WHERE id = ?", [(i,) for i in ids])
    finally:
        lock.release()
    return redirect('/')


@app.get('/status.json')
def status_json():
    """Return current crawler status snapshot."""
    return jsonify(_get_state())


@app.get('/product/<id>')
def product_detail(id):
    """Render per-product inspection view."""
    with get_db() as conn:
        row = conn.execute('SELECT * FROM products WHERE id = ?', (id,)).fetchone()
    if row is None:
        abort(404)
    return render_template(
        'product.html',
        r=row,
        issues=issues(row),
        pin_issues=pin_issues(row),
        stock_value=stock_value,
    )


@app.post('/scan')
def scan():
    """Validate target URL and start background storefront crawl."""
    u = canonical(request.form.get('url', ''))
    parsed = urlsplit(u) if u else None
    if (
        not u
        or not parsed
        or parsed.port not in (None, 80, 443)
        or blocked(parsed.hostname)
        or not request.form.get('permission')
    ):
        return 'Valid authorized non-marketplace URL required', 400
    try:
        limit = max(1, min(MAX_PAGES, int(request.form.get('limit', 500))))
    except ValueError:
        return 'Invalid limit', 400
    if lock.acquire(False):
        stop.clear()
        _update_state(status='running', pages=0, products=0, message='')
        try:
            threading.Thread(target=crawl, args=(u, limit), daemon=True).start()
        except Exception:
            lock.release()
            raise
    return redirect('/')


@app.post('/stop')
def halt():
    """Signal active background crawl to stop cleanly."""
    stop.set()
    return redirect('/')


def csv_response(name, fields, rows):
    """Build CSV download response with formula-injection neutralization."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(fields)
    for row in rows:
        writer.writerow([sanitize_csv_cell(v) for v in row])
    return Response(
        buf.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={name}'},
    )


@app.get('/export.csv')
def export():
    """Export all stored product records as a review CSV."""
    with get_db() as conn:
        rows = [tuple(r[k] for k in FIELDS) for r in conn.execute('SELECT * FROM products')]
    return csv_response('catalog-review.csv', FIELDS, rows)


def _xml_text(value):
    cleaned = _XML_INVALID_RE.sub('', str(value or ''))
    return html.escape(cleaned, quote=True)


@app.get('/export.xml')
def export_xml():
    """Export shopping-ready records as a draft Google RSS 2.0 XML review feed."""
    items_xml = []
    with get_db() as conn:
        for r in conn.execute('SELECT * FROM products ORDER BY id'):
            if issues(r):
                continue
            stock = stock_value(r['availability'])
            price = r['price'] or ''
            currency = r['currency'] or ''
            if not stock or not re.fullmatch(r'\d+(?:\.\d{1,2})?', price) or not re.fullmatch('[A-Z]{3}', currency):
                continue
            fields = {
                'id': r['id'],
                'title': r['title'],
                'description': r['description'],
                'link': r['url'],
                'image_link': r['image'],
                'price': f'{price} {currency}',
                'availability': stock,
                'brand': r['brand'],
            }
            tags = ''.join(f'<g:{k}>{_xml_text(v)}</g:{k}>' for k, v in fields.items() if v)
            items_xml.append(f'<item>{tags}</item>')
    payload = (
        "<?xml version='1.0' encoding='utf-8'?>\n"
        '<rss xmlns:g="http://base.google.com/ns/1.0" version="2.0">'
        '<channel><title>CatalogRipper review feed</title>'
        + ''.join(items_xml)
        + '</channel></rss>'
    )
    return Response(
        payload.encode('utf-8'),
        mimetype='application/xml',
        headers={'Content-Disposition': 'attachment; filename=catalog-DRAFT.xml'},
    )


@app.get('/validation.csv')
def validation():
    """Export per-record Pinterest Pin and shopping metadata readiness report."""
    with get_db() as conn:
        rows = [
            (
                r['id'],
                r['title'],
                r['url'],
                not pin_issues(r),
                not issues(r),
                '; '.join(pin_issues(r)),
                '; '.join(issues(r)),
                'Verify condition, rights, variant, image, identifiers and eligibility',
            )
            for r in conn.execute('SELECT * FROM products')
        ]
    return csv_response(
        'validation.csv',
        [
            'id',
            'title',
            'url',
            'pin_metadata_ready',
            'shopping_metadata_ready',
            'pin_issues',
            'shopping_issues',
            'manual_review',
        ],
        rows,
    )


@app.get('/meta.csv')
@app.get('/pinterest.csv')
def platform_csv():
    """Export shopping-ready records in Meta or Pinterest draft catalog CSV format."""
    platform = 'meta' if request.path == '/meta.csv' else 'pinterest'
    fields = ['id', 'title', 'description', 'link', 'image_link', 'price', 'availability', 'brand', 'condition']
    with get_db() as conn:
        rows = [
            (
                r['id'],
                r['title'],
                r['description'],
                r['url'],
                r['image'],
                (r['price'] or '') + ' ' + (r['currency'] or ''),
                stock_value(r['availability']).replace('_', ' ')
                if platform == 'meta'
                else stock_value(r['availability']),
                r['brand'],
                '',
            )
            for r in conn.execute('SELECT * FROM products')
            if not issues(r)
        ]
    return csv_response(platform + '-DRAFT.csv', fields, rows)


@app.route('/pinterest-pins', methods=['GET', 'POST'])
def pinterest_pins():
    """Render and process organic Pinterest bulk Pin CSV generation and error report retries."""
    with get_db() as conn:
        rows = conn.execute('SELECT * FROM products ORDER BY url, id').fetchall()
    hosts = sorted({urlsplit(r['url']).hostname for r in rows if canonical(r['url'] or '')})
    host = request.form.get('host', '')
    selected = [r for r in rows if not host or urlsplit(r['url']).hostname == host]
    count = len(list(eligible_pins(selected)))
    if request.method == 'GET':
        return render_template('pins.html', hosts=hosts, count=count, total=len(rows))
    if request.form.get('permission') != 'on':
        abort(400, 'Confirm rights and review before exporting.')
    try:
        report = request.files.get('report')
        if report and report.filename:
            raw = report.stream.read(5 * 1024 * 1024 + 1)
            if len(raw) > 5 * 1024 * 1024:
                raise ValueError('Report exceeds 5 MB.')
            files = retry_report(raw.decode('utf-8-sig'))
        else:
            files = build_pins(
                selected,
                request.form.get('board', ''),
                request.form.get('keywords', ''),
                request.form.get('publish', ''),
                int(request.form.get('size', '200')),
            )
    except (ValueError, UnicodeDecodeError, csv.Error) as exc:
        abort(400, str(exc) if isinstance(exc, ValueError) else 'Invalid UTF-8 CSV report file.')
    if not files:
        abort(400, 'No eligible Pins or failed report rows to export.')
    if len(files) == 1:
        return Response(
            files[0],
            content_type='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename=pinterest-pins-001.csv'},
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
        for idx, file_data in enumerate(files, 1):
            archive.writestr(f'pinterest-pins-{idx:03}.csv', file_data)
    return Response(
        buf.getvalue(),
        mimetype='application/zip',
        headers={'Content-Disposition': 'attachment; filename=pinterest-pins.zip'},
    )


def _handle_shutdown(signum, _frame):
    logger.info('Received signal %s; stopping active crawl', signum)
    stop.set()


if threading.current_thread() is threading.main_thread():
    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _handle_shutdown)
        except ValueError:
            pass
