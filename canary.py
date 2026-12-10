#!/usr/bin/env python3
"""One-shot, two-page AAA transport test. No production writes or credentials."""
import argparse
import datetime as dt
import gzip
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

PAGES = ('US', 'MI')
GRADES = ('regular', 'mid', 'premium', 'diesel')
MAX_BYTES = 5_000_000
ET = ZoneInfo('America/New_York')


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def page_url(page):
    return 'https://gasprices.aaa.com/' + ('?state=MI' if page == 'MI' else '')


def normalize_metro_headings(text):
    """Remove decorative h3 children for parsing only; keep captured HTML intact."""
    def replace(match):
        cost = re.search(r'\bdata-cost="([0-9.]+)"', match.group(1))
        if not cost:
            return match.group(0)
        name = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', match.group(2))).split())
        return '<h3 data-cost="' + cost.group(1) + '">' + html.escape(name) + '</h3>'
    return re.sub(r'<h3\b([^>]*)>(.*?)</h3>', replace, text, flags=re.S)


def validate(reader, page, text, final_url, expected_date):
    address = urlsplit(final_url)
    actual = parse_qs(address.query).get('state', ['US'])
    if (address.scheme != 'https' or address.hostname != 'gasprices.aaa.com'
            or address.path not in ('', '/') or actual != [page]):
        raise ValueError('Page URL identity mismatch')
    title = re.search(r'<title[^>]*>(.*?)</title>', text, re.S | re.I)
    if not title or html.unescape(title.group(1)).strip() != 'AAA Fuel Prices':
        raise ValueError('AAA page title identity missing')
    if page == 'MI':
        headings = ' '.join(re.findall(r'<h[12]\b[^>]*>(.*?)</h[12]>', text, re.S | re.I))
        plain = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', headings)).split())
        if 'Michigan average gas prices' not in plain:
            raise ValueError('Michigan heading identity missing')
    parsed = reader.parse_page(page, normalize_metro_headings(text))
    if parsed.get('as_of') != expected_date:
        raise ValueError('Price date is not today in America/New_York')
    def check_current(rows):
        row = next((r for r in rows if r.get('label') == 'Current Avg.'), {})
        if not all(isinstance(row.get(g), (int, float)) and math.isfinite(row[g])
                   and 0 < row[g] < 20 for g in GRADES):
            raise ValueError('Current Avg. needs four positive USD-per-gallon grades')
        return {g: row[g] for g in GRADES}
    current = check_current(parsed['table'])
    if page == 'MI':
        if not parsed['metros']:
            raise ValueError('Michigan metro tables missing')
        for metro in parsed['metros']:
            if not metro.get('name'):
                raise ValueError('Michigan metro name missing')
            check_current(metro['rows'])
    return {'page': page, 'as_of': parsed['as_of'], 'current_usd_per_gallon': current,
            'metro_count': len(parsed['metros']), 'table_rows': len(parsed['table'])}


def save_html(output, page, transport, text):
    raw = text.encode('utf-8')
    if len(raw) > MAX_BYTES:
        raise ValueError('HTML exceeds capture size limit')
    # Only the final capture per page is retained; at most two HTML files.
    name = f'{page.lower()}-{transport}.html'
    (output / name).write_bytes(raw)
    return {'html_bytes': len(raw), 'html_sha256': hashlib.sha256(raw).hexdigest()}


def http_capture(reader, page):
    req = urllib.request.Request(page_url(page), headers={
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36', 'Accept': 'text/html', 'Accept-Encoding': 'gzip'})
    try:
        response = urllib.request.urlopen(req, timeout=20)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('HTTP response exceeds size limit')
        if raw[:2] == b'\x1f\x8b':
            # Bound decompressed size as well as compressed transfer size.
            import io
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                raw = compressed.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('Decompressed HTML exceeds size limit')
        return raw.decode('utf-8', 'ignore'), response.geturl(), response.status


class Chrome:
    """Headful Chrome under Xvfb, using DOM CDP only (no Runtime.enable)."""
    def __init__(self):
        self.proc = None
        self.ws = None
        self.sequence = 0
        self.temp = tempfile.TemporaryDirectory(prefix='aaa-canary-')
        self.log = open(Path(self.temp.name) / 'chrome.log', 'w')

    def __enter__(self):
        try:
            executable = shutil.which('google-chrome') or shutil.which('google-chrome-stable')
            if not executable:
                raise RuntimeError('Preinstalled Google Chrome is unavailable')
            if not os.environ.get('DISPLAY'):
                raise RuntimeError('Run with xvfb-run for headful Chrome')
            self.proc = subprocess.Popen([
                executable, '--no-first-run', '--no-default-browser-check',
                '--disable-dev-shm-usage', '--remote-debugging-address=127.0.0.1',
                '--remote-debugging-port=0', '--user-data-dir=' + self.temp.name,
                '--window-size=1200,800', 'about:blank'],
                stdout=self.log, stderr=self.log, start_new_session=True)
            endpoint = Path(self.temp.name) / 'DevToolsActivePort'
            deadline = time.monotonic() + 15
            tab = None
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError('Chrome exited during startup')
                try:
                    port = int(endpoint.read_text().splitlines()[0])
                    with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=1) as res:
                        tabs = json.load(res)
                    tab = next((t for t in tabs if t.get('type') == 'page'), None)
                    if tab:
                        break
                except (OSError, ValueError, IndexError):
                    pass
                time.sleep(0.25)
            if not tab:
                raise RuntimeError('Chrome debugging endpoint did not start')
            import websocket
            self.ws = websocket.create_connection(tab['webSocketDebuggerUrl'], timeout=2,
                                                  suppress_origin=True)
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def call(self, method, params=None, timeout=2):
        self.sequence += 1
        self.ws.settimeout(timeout)
        self.ws.send(json.dumps({'id': self.sequence, 'method': method, 'params': params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.ws.settimeout(max(0.05, deadline - time.monotonic()))
            result = json.loads(self.ws.recv())
            if result.get('id') == self.sequence:
                if 'error' in result:
                    raise RuntimeError('CDP command failed: ' + method)
                return result.get('result', {})
        raise TimeoutError('CDP command timed out: ' + method)

    def capture(self, reader, page, expected_date):
        deadline = time.monotonic() + 30
        self.call('Page.navigate', {'url': page_url(page)})
        last_text, last_url, last_error = '', '', 'No DOM captured'
        while time.monotonic() < deadline:
            try:
                root = self.call('DOM.getDocument', {'depth': 0},
                                 timeout=min(2, max(0.1, deadline-time.monotonic())))['root']
                last_url = root.get('documentURL', '')
                last_text = self.call('DOM.getOuterHTML', {'nodeId': root['nodeId']},
                                      timeout=min(2, max(0.1, deadline-time.monotonic())))['outerHTML']
                if len(last_text.encode('utf-8')) > MAX_BYTES:
                    raise ValueError('Browser HTML exceeds size limit')
                result = validate(reader, page, last_text, last_url, expected_date)
                return last_text, result, None
            except Exception as exc:
                last_error = type(exc).__name__ + ': ' + str(exc)[:180]
            time.sleep(min(1, max(0, deadline-time.monotonic())))
        return last_text, None, last_error

    def __exit__(self, *_):
        if self.ws:
            self.ws.close()
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(timeout=5)
        self.log.close()
        self.temp.cleanup()


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--output-dir', default='artifacts')
    options = args.parse_args()
    import aaa_parse as reader
    output = Path(options.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    today = dt.datetime.now(ET).date().isoformat()
    report = {'started_at': stamp(), 'expected_date_et': today,
              'pages': {}, 'scope': list(PAGES)}
    pending = []
    for page in PAGES:
        result = {'native_http': {'passed': False}}
        report['pages'][page] = result
        attempt = result['native_http']
        try:
            text, final_url, status = http_capture(reader, page)
            attempt.update(http_status=status, **save_html(output, page, 'http', text))
            if status != 200:
                raise ValueError('HTTP status ' + str(status))
            attempt['validation'] = validate(reader, page, text, final_url, today)
            attempt['passed'] = True
            result.update(passed=True, transport='native_http')
        except Exception as exc:
            attempt['error'] = type(exc).__name__ + ': ' + str(exc)[:180]
            pending.append(page)
    if pending:
        try:
            with Chrome() as chrome:
                for page in pending:
                    attempt = {'passed': False}
                    report['pages'][page]['chrome_dom'] = attempt
                    try:
                        text, valid, error = chrome.capture(reader, page, today)
                        if text:
                            attempt.update(save_html(output, page, 'chrome', text))
                        if error:
                            raise ValueError(error)
                        attempt.update(passed=True, validation=valid)
                        report['pages'][page].update(passed=True, transport='chrome_dom')
                    except Exception as exc:
                        attempt['error'] = type(exc).__name__ + ': ' + str(exc)[:180]
        except Exception as exc:
            report['chrome_startup_error'] = type(exc).__name__ + ': ' + str(exc)[:180]
    report['passed'] = all(report['pages'][p].get('passed', False) for p in PAGES)
    report['finished_at'] = stamp()
    (output / 'results.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
