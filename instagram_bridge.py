"""Loopback-only bridge for ContentForge's Chrome extension.

One endpoint, ``POST /catalogue``: the extension's "Collect visible Instagram
links" button sends the links on the open page and, optionally, the browser's
Instagram cookies so downloads can use the same session.

Trust model: the bridge listens on 127.0.0.1 only, and every request must
carry the token from ``data/config.json`` in ``X-ContentForge-Token``
(compared in constant time). The ``Origin`` check stays as a second filter,
but it is not the gate: any local program can forge an Origin header, and any
extension in the same Chrome sends a chrome-extension:// one.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hmac
import json
import threading

import config

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
INBOX = DATA / 'instagram_extension_inbox.json'
COOKIE_FILE = DATA / 'instagram_session_cookies.txt'
HOST, PORT = '127.0.0.1', 8765
TOKEN_HEADER = 'X-ContentForge-Token'
MAX_BODY = 1_000_000
MEDIA_PREFIXES = ('https://www.instagram.com/p/', 'https://www.instagram.com/reel/', 'https://www.instagram.com/tv/')
ITEM_FIELDS = ('platform', 'creator', 'title', 'source_url', 'extractor_id', 'upload_date',
               'duration', 'view_count', 'description', 'thumbnail', 'metadata_json')
COOKIE_DOMAINS = ('instagram.com', '.instagram.com', 'www.instagram.com')
_server = None
_lock = threading.Lock()


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def token_ok(presented) -> bool:
    expected = config.bridge_token()
    return bool(presented) and hmac.compare_digest(str(presented).encode(), expected.encode())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _cors(self, origin):
        self.send_header('Access-Control-Allow-Origin', origin)
        self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Headers', f'Content-Type, {TOKEN_HEADER}')
        self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')

    def _json(self, status, payload, origin=''):
        body = json.dumps(payload).encode()
        self.send_response(status)
        if origin:
            self._cors(origin)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _origin(self):
        origin = self.headers.get('Origin', '')
        return origin if origin.startswith('chrome-extension://') else ''

    def do_OPTIONS(self):
        # A CORS preflight cannot carry the token; it only says which headers
        # the real request may send. The real request is checked below.
        origin = self._origin()
        if not origin:
            self.send_error(403)
            return
        self.send_response(204)
        self._cors(origin)
        self.end_headers()

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        origin = self._origin()
        if not origin:
            self.send_error(403)
            return
        if not token_ok(self.headers.get(TOKEN_HEADER)):
            self._json(403, {'error': 'ContentForge rejected this request: the bridge token is missing or wrong. '
                                      'Copy it from ContentForge → Add content → Bridge token into the extension.'}, origin)
            return
        if self.path != '/catalogue':
            self._json(404, {'error': 'Unknown endpoint'}, origin)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if size < 1 or size > MAX_BODY:
                raise ValueError('Payload size invalid')
            payload = json.loads(self.rfile.read(size).decode('utf-8'))
            items = payload.get('items', [])
            cookies = payload.get('cookies', [])
            if not isinstance(items, list) or len(items) > 1000:
                raise ValueError('Invalid item list')
            DATA.mkdir(parents=True, exist_ok=True)
            with _lock:
                existing = _read(INBOX, [])
                seen = {x.get('source_url') for x in existing}
                clean = []
                for x in items:
                    if not isinstance(x, dict):
                        continue
                    url = str(x.get('source_url', ''))
                    if url.startswith(MEDIA_PREFIXES):
                        clean.append({**{k: x.get(k) for k in ITEM_FIELDS}, 'requested_creator': x.get('creator')})
                for x in clean:
                    if x['source_url'] not in seen:
                        existing.append(x)
                        seen.add(x['source_url'])
                INBOX.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding='utf-8')
            saved = _save_cookies(cookies)
            self._json(200, {'accepted': len(clean), 'total_pending': len(existing), 'cookies_saved': saved}, origin)
        except Exception as e:  # noqa: BLE001 - report, never crash the bridge thread
            self._json(400, {'error': str(e)}, origin)


def _save_cookies(cookies) -> int:
    """Write Instagram cookies (only) as a Netscape file readable by this user."""
    if not isinstance(cookies, list) or not cookies:
        return 0
    lines = ['# Netscape HTTP Cookie File']
    for c in cookies:
        if not isinstance(c, dict):
            continue
        domain = str(c.get('domain', ''))
        if domain.lstrip('.').lower() not in {d.lstrip('.') for d in COOKIE_DOMAINS} and not domain.lower().endswith('.instagram.com'):
            continue
        lines.append('\t'.join([
            domain, 'TRUE' if domain.startswith('.') else 'FALSE', str(c.get('path', '/')),
            'TRUE' if c.get('secure') else 'FALSE', str(int(c.get('expirationDate', 0) or 0)),
            str(c.get('name', '')), str(c.get('value', '')),
        ]))
    if len(lines) == 1:
        return 0
    COOKIE_FILE.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    try:
        COOKIE_FILE.chmod(0o600)
    except OSError:
        pass
    return len(lines) - 1


def start_bridge():
    global _server
    if _server is not None:
        return True
    try:
        config.bridge_token()  # make sure a token exists before the first request
        _server = ThreadingHTTPServer((HOST, PORT), Handler)
        threading.Thread(target=_server.serve_forever, daemon=True, name='ContentForge-Instagram-Bridge').start()
        return True
    except OSError:
        return False


def read_inbox():
    return _read(INBOX, [])


def clear_inbox():
    INBOX.unlink(missing_ok=True)
