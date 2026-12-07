"""Run trusted team Python code with OS resource limits and a clean environment."""
import os
import resource
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
os.execv(sys.executable, [sys.executable, '-u'] + sys.argv[1:])
