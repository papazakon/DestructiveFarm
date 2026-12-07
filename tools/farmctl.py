#!/usr/bin/env python3
"""Standard-library command-line client for the authenticated farm HTTP API."""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument('--url', default=os.environ.get('FARM_URL'), help='Farm URL or FARM_URL environment variable')
    root.add_argument('--timeout', type=float, default=30)
    commands = root.add_subparsers(dest='command', required=True)
    for method in ('get', 'post', 'put'):
        command = commands.add_parser(method, help='Request any documented API route')
        command.add_argument('path', help='Relative API path, such as services or settings')
        command.add_argument('--json', type=Path, help='Read request JSON from this file')
    upload = commands.add_parser('upload', help='Upload Python source into a service')
    upload.add_argument('file', type=Path)
    upload.add_argument('--service', type=int, required=True)
    upload.add_argument('--name')
    upload.add_argument('--regex')
    upload.add_argument('--period', type=float)
    upload.add_argument('--runtime', type=float, help='Timeout per target, seconds')
    upload.add_argument('--start', action='store_true', help='Enable the uploaded script after saving')
    commands.add_parser('validate', help='Check Python syntax and the farm argument contract').add_argument('file', type=Path)
    for action in ('start', 'stop'):
        commands.add_parser(action).add_argument('id', type=int)
    commands.add_parser('stats').add_argument('--window', type=float, default=300)
    history = commands.add_parser('runs')
    history.add_argument('--script', type=int)
    history.add_argument('--service', type=int)
    history.add_argument('--only-flags', action='store_true')
    history.add_argument('--limit', type=int, default=30)
    history.add_argument('--offset', type=int, default=0)
    commands.add_parser('backup').add_argument('file', type=Path)
    return root


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    arguments = parser().parse_args()
    token = os.environ.get('FARM_TOKEN')
    if not arguments.url or not token:
        raise ValueError('Set FARM_URL and FARM_TOKEN, or supply --url and FARM_TOKEN')
    base = arguments.url.rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username:
        raise ValueError('Use an HTTP(S) URL without embedded credentials')

    def request(method, path, body=None, binary=False):
        if not path.startswith('/api/'):
            path = '/api/v1/' + path.lstrip('/')
        # Authentication is always sent to the configured farm host.
        req = Request(base + path, method=method, headers={'X-Token': token})
        if body is not None:
            req.add_header('Content-Type', 'application/json')
        payload = json.dumps(body).encode() if body is not None else None
        with urlopen(req, data=payload, timeout=arguments.timeout) as response:
            data = response.read()
        return data if binary else json.loads(data)

    command = arguments.command
    if command in ('get', 'post', 'put'):
        body = json.loads(arguments.json.read_text(encoding='utf-8-sig')) if arguments.json else None
        result = request(command.upper(), arguments.path, body)
    elif command == 'upload':
        data = {'name': arguments.name or arguments.file.name, 'service_id': arguments.service,
                'code': arguments.file.read_text(encoding='utf-8-sig'), 'flag_regex': arguments.regex,
                'period': arguments.period, 'timeout': arguments.runtime}
        result = request('POST', 'scripts', data)
        if arguments.start:
            request('POST', f"scripts/{result['id']}/start")
            result['enabled'] = True
    elif command == 'validate':
        result = request('POST', 'scripts/validate', {'code': arguments.file.read_text(encoding='utf-8-sig')})
    elif command in ('start', 'stop'):
        result = request('POST', f'scripts/{arguments.id}/{command}')
    elif command == 'stats':
        result = request('GET', 'stats?' + urlencode({'window': arguments.window}))
    elif command == 'runs':
        query = {'limit': arguments.limit, 'offset': arguments.offset}
        if arguments.script:
            query['script_id'] = arguments.script
        if arguments.service:
            query['service_id'] = arguments.service
        if arguments.only_flags:
            query['only_flags'] = 1
        result = request('GET', 'runs?' + urlencode(query))
    else:
        data = request('GET', 'backup', binary=True)
        if not data.startswith(b'SQLite format 3'):
            raise ValueError('Backup response is not a SQLite database')
        # Exclusive creation protects existing backups from accidental replacement.
        with arguments.file.open('xb') as destination:
            destination.write(data)
        result = {'file': str(arguments.file), 'bytes': len(data)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except HTTPError as error:
        print(f'HTTP {error.code}: {error.read().decode(errors="replace")}', file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError, URLError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
