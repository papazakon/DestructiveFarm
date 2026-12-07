"""Two loopback HTTP services and a persistent mock jury for end-to-end checks."""
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DB = os.environ.get('MOCK_DATABASE', '/tmp/farm-mock.sqlite')


def valid_flags(port, tick):
    prefix = f'{port}:{tick}'.encode()
    return ['DEMO_' + hashlib.sha256(prefix + suffix).hexdigest()[:24] for suffix in (b'a', b'b')]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path)
        if path.path != '/flag' or self.server.server_port not in (48764, 48766, 48767):
            self.send_error(404)
            return
        delay = parse_qs(path.query).get('delay', ['0'])[0]
        try:
            time.sleep(min(90, max(0, float(delay))))
        except ValueError:
            pass
        # Also include one invalid flag-shaped string for a visible rejection.
        payload = '\n'.join(valid_flags(self.server.server_port, int(time.time() // 30)) +
                            ['DEMO_' + ('f' if self.server.server_port == 48767 else '0') * 24])
        self.send_response(200)
        self.end_headers()
        self.wfile.write(payload.encode())

    def do_POST(self):
        if self.path != '/submit' or self.server.server_port != 48765:
            self.send_error(404)
            return
        values = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if 'retry' in self.headers:
            self.send_error(503)
            return
        results = []
        valid = {flag for port in (48764, 48766) for tick in range(int(time.time()//30)-10,int(time.time()//30)+1)
                 for flag in valid_flags(port,tick)}
        with sqlite3.connect(DB) as db:
            db.execute('CREATE TABLE IF NOT EXISTS accepted(flag TEXT PRIMARY KEY)')
            for flag in values:
                seen = db.execute('SELECT 1 FROM accepted WHERE flag=?', (flag,)).fetchone()
                if flag not in valid:
                    status, message = 'REJECTED', 'invalid flag'
                elif seen:
                    status, message = 'REJECTED', 'already submitted'
                else:
                    status, message = 'ACCEPTED', 'accepted'
                    db.execute('INSERT INTO accepted VALUES(?)', (flag,))
                results.append({'flag': flag, 'status': status, 'message': message})
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(results).encode())


if __name__ == '__main__':
    for port in (48764, 48766, 48767):
        server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1', 48765), Handler).serve_forever()
