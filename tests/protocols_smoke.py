"""Exercise the built-in HTTP and TCP adapters against loopback mock juries."""
import json
import socketserver
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class HTTPJury(BaseHTTPRequestHandler):
    def do_POST(self):
        from themis.finals.attack.result import Result
        flags = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps([Result.SUCCESS_FLAG_ACCEPTED.value for flag in flags]).encode())

    def do_PUT(self):
        flags = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps([{'flag': flag, 'msg': 'accepted'} for flag in flags]).encode())


class TCPJury(socketserver.StreamRequestHandler):
    def handle(self):
        if self.server.forcad:
            self.wfile.write(b'Welcome\n')
            self.rfile.readline()
            self.wfile.write(b'enter your flags\n')
        else:
            self.wfile.write(b'Enter your flags\n')
        while self.rfile.readline():
            self.wfile.write(b'accepted\n')


def check(protocol, config):
    request = {'settings': {'protocol': protocol, 'config': config}, 'flags': [{
        'flag': 'a' * 32 + '=', 'script_name': 'test', 'target': 'loopback',
        'created': 0, 'status': 'QUEUED', 'response': '',
    }]}
    process = subprocess.run([sys.executable, '-m', 'farm.protocol_worker'], input=json.dumps(request),
                             text=True, capture_output=True, timeout=10, check=True)
    assert json.loads(process.stdout)[0]['status'] == 'ACCEPTED', process.stdout
    print('PASS', protocol)


if __name__ == '__main__':
    with ThreadingHTTPServer(('127.0.0.1', 0), HTTPJury) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        check('ructf_http', {'SYSTEM_URL': f'http://127.0.0.1:{server.server_port}/flags', 'SYSTEM_TOKEN': 'mock'})
        check('volgactf', {'SYSTEM_HOST': '127.0.0.1', 'SYSTEM_PORT': server.server_port})
        server.shutdown()
    for protocol in ('ructf_tcp', 'forcad_tcp'):
        with socketserver.ThreadingTCPServer(('127.0.0.1', 0), TCPJury) as server:
            server.forcad = protocol == 'forcad_tcp'
            threading.Thread(target=server.serve_forever, daemon=True).start()
            check(protocol, {'SYSTEM_HOST': '127.0.0.1', 'SYSTEM_PORT': server.server_address[1], 'TEAM_TOKEN': 'mock'})
            server.shutdown()
