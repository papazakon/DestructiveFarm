"""Process boundary for submission adapters, including custom team adapters."""
import contextlib
import importlib
import io
import json
import sys
import resource
from types import SimpleNamespace

from server.models import Flag, FlagStatus, SubmitResult


def main():
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    request = json.load(sys.stdin)
    settings = request['settings']
    flags = [Flag(row['flag'], row['script_name'], row['target'], row['created'], row['status'], row['response'])
             for row in request['flags']]
    config = settings['config']
    with contextlib.redirect_stdout(io.StringIO()):
        if settings['protocol'] == 'custom':
            namespace = {'FlagStatus': FlagStatus, 'SubmitResult': SubmitResult}
            exec(compile(settings['custom_code'], '<custom-protocol>', 'exec'), namespace)
            module = SimpleNamespace(submit_flags=namespace['submit_flags'])
        else:
            module = importlib.import_module('server.protocols.' + settings['protocol'])
        results = list(module.submit_flags(flags, config))
    json.dump([{'flag': item.flag, 'status': item.status.name,
                'response': str(item.checksystem_response)} for item in results], sys.stdout)


if __name__ == '__main__':
    main()
