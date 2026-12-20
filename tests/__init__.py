"""Factonio tests: every test process starts from CI's environment (see ``tests._env.isolate_test_process``) and
imports ``factonio`` from this checkout's ``src/``, also under a direct ``python3 -m unittest tests.<module>``."""

import sys

from tests._env import PLUGIN_ROOT, isolate_test_process

isolate_test_process()
if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))
