"""Build organic Pinterest image Pin CSVs without retail feed requirements."""
import csv
import io
import re
from datetime import datetime
from urllib.parse import urlsplit

FIELDS = [
    'Title',
    'Media URL',
    'Pinterest board',
    'Thumbnail',
    'Description',
    'Link',
    'Publish date',
    'Keywords',
]
_FORMULA_CHARS = ('=', '+', '-', '@', '\t', '\r', '\n')


def sanitize_csv_cell(value):
    """Neutralize spreadsheet formula prefixes while preserving safe values."""
    if value is None:
        return ''
    text = str(value)
    if not text:
        return ''
    if text.startswith(_FORMULA_CHARS) or text.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')):
        return "'" + text
    return text


def valid_url(value):
    """Return True if value is a well-formed HTTP(S) URL without credentials or whitespace."""
    try:
        parsed = urlsplit(value or '')
        return (
            parsed.scheme in ('http', 'https')
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not any(c.isspace() for c in (value or ''))
        )
    except ValueError:
        return False


def clean(value, limit):
    """Normalize whitespace, enforce max length, and prevent CSV formula injection."""
    normalized = ' '.join((value or '').split())[:limit]
    sanitized = sanitize_csv_cell(normalized)
    if limit > 0 and len(sanitized) > limit:
        return sanitized[:limit]
    return sanitized


def artwork_only(r):
    """Return True if a Dashery/TeePublic image points to artwork rather than a merch mockup."""
    if not valid_url(r['image']):
        return False
    path = urlsplit(r['image'] or '').path.lower()
    if r['source'] == 'Dashery / open-graph':
        return True
    if '/derived/production/designs/' not in path:
        return False
    return not (path.rsplit('/', 1)[-1].startswith('i_m') and 'wmk' not in path)


def eligible(rows):
    """Yield deduplicated records eligible for organic Pinterest image Pins."""
    seen = set()
    for r in rows:
        if not (r['title'] or '').strip() or not valid_url(r['image']) or not valid_url(r['url']):
            continue
        if artwork_only(r):
            continue
        key = r['url']
        if key in seen:
            continue
        seen.add(key)
        yield r


def unique_title(title, used):
    """Produce a case-insensitively unique Pin title within Pinterest's 100-char limit."""
    base = clean(title, 100)
    candidate = base
    n = 2
    while candidate.casefold() in used:
        suffix = f' ({n})'
        candidate = base[: 100 - len(suffix)].rstrip() + suffix
        n += 1
    used.add(candidate.casefold())
    return candidate


def retry_report(raw):
    """Extract and sanitize only failed Pin rows from a Pinterest bulk error report CSV."""
    try:
        reader = csv.DictReader(io.StringIO(raw))
        fieldnames = reader.fieldnames
        if not fieldnames or not set(FIELDS + ['error']).issubset(fieldnames):
            raise ValueError(
                'Upload a Pinterest CSV error report with the original Pin columns and error column.'
            )
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError('Invalid CSV format in uploaded error report.') from exc

    used = {clean(r['Title'], 100).casefold() for r in rows if not (r.get('error') or '').strip()}
    failed = []
    seen = set()
    for r in rows:
        if not (r.get('error') or '').strip():
            continue
        if not valid_url(r.get('Link')) or not valid_url(r.get('Media URL')) or not (r.get('Title') or '').strip():
            raise ValueError('A failed row has invalid required fields; correct the report first.')
        if r['Link'] in seen:
            continue
        seen.add(r['Link'])
        failed.append(
            {
                'Title': unique_title(r['Title'], used),
                'Media URL': r['Media URL'],
                'Pinterest board': clean(r.get('Pinterest board', ''), 200),
                'Thumbnail': sanitize_csv_cell(r.get('Thumbnail', '')),
                'Description': clean(r.get('Description', ''), 500),
                'Link': r['Link'],
                'Publish date': '',
                'Keywords': clean(r.get('Keywords', ''), 500),
            }
        )
    files = []
    for i in range(0, len(failed), 200):
        buf = io.StringIO(newline='')
        writer = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(failed[i : i + 200])
        files.append(buf.getvalue())
    return files


def build(rows, board, keywords='', publish='', size=200):
    """Build batched organic Pinterest Pin CSV strings."""
    board = clean(board, 200)
    if not board:
        raise ValueError('Enter a Pinterest board name.')
    if publish:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2})?', publish):
            raise ValueError('Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (UTC).')
        try:
            datetime.fromisoformat(publish)
        except ValueError as exc:
            raise ValueError('Invalid publish date.') from exc
    if not 1 <= size <= 200:
        raise ValueError('Batch size must be 1–200.')

    eligible_rows = list(eligible(rows))
    files = []
    used = set()
    cleaned_keywords = clean(keywords, 500)
    for i in range(0, len(eligible_rows), size):
        buf = io.StringIO(newline='')
        writer = csv.writer(buf)
        writer.writerow(FIELDS)
        for r in eligible_rows[i : i + size]:
            writer.writerow(
                [
                    unique_title(r['title'], used),
                    r['image'],
                    board,
                    '',
                    clean(r['description'] or r['title'], 500),
                    r['url'],
                    publish,
                    cleaned_keywords,
                ]
            )
        files.append(buf.getvalue())
    return files
