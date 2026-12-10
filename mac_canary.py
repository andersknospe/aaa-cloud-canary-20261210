#!/usr/bin/env python3
"""Run the same bounded two-page transport test with native macOS Chrome."""
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import canary

CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')


class MacChrome(canary.Chrome):
    """Native headful Chrome with the existing DOM-only CDP capture logic."""

    def __enter__(self):
        try:
            if sys.platform != 'darwin':
                raise RuntimeError('This canary requires a macOS runner')
            if not CHROME.is_file():
                raise RuntimeError('Preinstalled Google Chrome is unavailable')
            self.proc = subprocess.Popen([
                str(CHROME), '--no-first-run', '--no-default-browser-check',
                '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
                '--user-data-dir=' + self.temp.name, '--window-size=1200,800',
                '--use-mock-keychain', 'about:blank'],
                stdout=self.log, stderr=self.log, start_new_session=True)
            endpoint = Path(self.temp.name) / 'DevToolsActivePort'
            deadline = time.monotonic() + 15
            tab = None
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError('Chrome exited during startup')
                try:
                    port = int(endpoint.read_text().splitlines()[0])
                    with urllib.request.urlopen(
                            f'http://127.0.0.1:{port}/json/list', timeout=1) as response:
                        tabs = json.load(response)
                    tab = next((t for t in tabs if t.get('type') == 'page'), None)
                    if tab:
                        break
                except (OSError, ValueError, IndexError):
                    pass
                time.sleep(0.25)
            if not tab:
                raise RuntimeError('Chrome debugging endpoint did not start')
            import websocket
            self.ws = websocket.create_connection(
                tab['webSocketDebuggerUrl'], timeout=2, suppress_origin=True)
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise


if __name__ == '__main__':
    canary.Chrome = MacChrome
    raise SystemExit(canary.main())
