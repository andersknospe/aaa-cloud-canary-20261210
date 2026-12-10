"""Pure HTML parsing helpers for public AAA gas-price pages."""

import datetime as dt

import html

import re

GRADES = {'regular': 'regular', 'mid-grade': 'mid', 'mid': 'mid', 'premium': 'premium', 'diesel': 'diesel', 'e85': 'e85'}

def _cells(row_html):
    return [html.unescape(re.sub(r'<[^>]+>', ' ', c)).split() for c in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', row_html, re.S)]

def _price(s):
    m = re.fullmatch(r'\$?(\d+\.\d+)', s)
    return float(m.group(1)) if m else None

def parse_table(t_html):
    """-> list of rows: {'label', grade: price, ...}; cells that aren't prices are kept under 'cells'"""
    rows = [[' '.join(c) for c in _cells(r)] for r in re.findall(r'<tr[^>]*>(.*?)</tr>', t_html, re.S)]
    if not rows: return []
    head = [GRADES.get(h.strip().lower(), h.strip().lower()) for h in rows[0]]
    out = []
    for r in rows[1:]:
        if not r: continue
        d = {'label': r[0]}
        for h, c in zip(head[1:], r[1:]):
            p = _price(c)
            if p is not None: d[h] = p
            else: d.setdefault('cells', {})[h] = c
        out.append(d)
    return out

def parse_page(page, text):
    """-> dict with as_of (ISO date or None), national, table (state or national rows), metros [{name, data_cost, rows}]"""
    out = {'page': page}
    # every "Price as of" on the page (state pages show the national badge first, then the state's); the OLDEST counts, so a page
    # whose state figure isn't updated yet is never taken as today's (2026-11-25 audit)
    ds = [dt.date(2000 + int(c), int(a), int(b)) for a, b, c in re.findall(r'Price as of\s*(?:<br\s*/?>)?\s*(\d{1,2})/(\d{1,2})/(\d{2})', text)]
    out['as_of'] = min(ds).isoformat() if ds else None
    m = re.search(r'National Average\s*\$(\d+\.\d+)', html.unescape(re.sub(r'<[^>]+>', ' ', text[:60000])))
    out['national'] = float(m.group(1)) if m else None
    acc = text.find('accordion-prices')
    head_part = text if acc < 0 else text[:acc]
    tables = re.findall(r'<table class="table-mob">(.*?)</table>', head_part, re.S)
    out['table'] = parse_table(tables[0]) if tables else []
    metros = []
    if acc >= 0:
        heads = list(re.finditer(r'<h3 data-cost="([0-9.]+)"[^>]*>([^<]+)</h3>', text[acc:]))
        for i, h in enumerate(heads):
            seg = text[acc + h.end(): acc + (heads[i + 1].start() if i + 1 < len(heads) else len(text) - acc)]
            rows = [r for t in re.findall(r'<table class="table-mob">(.*?)</table>', seg, re.S) for r in parse_table(t)]
            metros.append({'name': html.unescape(h.group(2)).strip(), 'data_cost': float(h.group(1)), 'rows': rows})
    out['metros'] = metros
    return out
