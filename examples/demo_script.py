"""Harmless GET-only check for the bundled local demo service."""
import sys
import urllib.request

host = sys.argv[1]
port = int(sys.argv[2])
if ':' in host:
    host = '[' + host + ']'
with urllib.request.urlopen(f'http://{host}:{port}/flag', timeout=3) as response:
    print(response.read().decode(), flush=True)
