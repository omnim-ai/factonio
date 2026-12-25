"""`--seed` for `tools/capture_readme_media.py --serve-only`: the real Desktop sidebar of one seeded Verify fixture.

`take_snapshot` starts a short-lived `tools/verify_fixture.py --seed -` session (the seed on its stdin, this
process's environment and the fixture's default parent), takes one consistent snapshot of that session's public reads
(`/status`, the global Workstream list and every detail, the global Inbox and every item), then stops it: the session
credential never leaves this process. `seeded_routes` serves the snapshot as a module plus a sidebar page that boots
the unmodified plugin over it; the page answers every other plugin request, reads and writes alike, with 404, so it
never shows demo data and forwards nothing. A refused seed (the fixture's exit 2) or an unavailable snapshot fails
before anything is served.
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from capture_readme_media_shims import BOOT_SNIPPET, DESKTOP_SHELL_CSS

TOOLS_DIR = Path(__file__).resolve().parent
FIXTURE = TOOLS_DIR / "verify_fixture.py"
READY_TIMEOUT_S = 180.0
_JS = "application/javascript; charset=utf-8"
_HTML = "text/html; charset=utf-8"


class SeedRefused(ValueError):
    """The fixture refused the seed (its exit 2); ``str()`` is its own diagnostic, which never echoes the seed."""


class SnapshotUnavailable(RuntimeError):
    """The seeded session could not be read, or its reads would expose a path or the credential."""


Fetch = Callable[[str, str, str], tuple[int, Any]]


def _read(fetch: Fetch, base: str, header: str, path: str) -> Any:
    code, body = fetch(base, path, header)
    if code != 200 or not isinstance(body, dict):
        raise SnapshotUnavailable(f"the seeded session answered {code} to a snapshot read")
    return body


def read_snapshot(fetch: Fetch, base: str, header: str) -> dict[str, Any]:
    """One snapshot of a ready session's public reads, keyed by the exact routes the sidebar asks for."""
    workstreams = _read(fetch, base, header, "/v2/workstreams?scope=global")
    inbox = _read(fetch, base, header, "/v2/inbox?scope=global")
    details = {f"/v2/workstreams/{quote(str(w.get('workstream')), safe='')}": None
               for w in workstreams.get("workstreams", [])}
    items = {f"/v2/inbox/{quote(str(i.get('id')), safe='')}": None for i in inbox.get("items", [])}
    for route in (*details, *items):
        (details if route in details else items)[route] = _read(fetch, base, header, route)
    return {"status": _read(fetch, base, header, "/status"), "workstreams": workstreams, "inbox": inbox,
            "details": details, "items": items}


def require_public(snapshot: dict[str, Any], secrets: tuple[str, ...]) -> dict[str, Any]:
    """``snapshot`` unless any of ``secrets`` (the session's home, run directory, credential, the user's home)
    appears anywhere in it."""
    text = json.dumps(snapshot, ensure_ascii=False)
    if any(s and s in text for s in secrets):
        raise SnapshotUnavailable("the seeded reads carry a local path or the session credential")
    return snapshot


def _ready_line(proc: subprocess.Popen[str]) -> str:
    assert proc.stdout is not None
    readable, _, _ = select.select([proc.stdout], [], [], READY_TIMEOUT_S)
    return proc.stdout.readline() if readable else ""


def _stop(proc: subprocess.Popen[str]) -> tuple[int, str]:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        _, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        _, err = proc.communicate()
    return proc.returncode, err


def take_snapshot(seed: str, fetch: Fetch | None = None) -> dict[str, Any]:
    """Start a seeded fixture session, snapshot its public reads and stop it (always, before returning)."""
    from verify_fixture import fetch as fixture_fetch

    proc = subprocess.Popen([sys.executable, "-B", str(FIXTURE), "--seed", "-"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(TOOLS_DIR.parent))
    snapshot: dict[str, Any] | None = None
    try:
        assert proc.stdin is not None
        proc.stdin.write(seed)
        proc.stdin.close()
        line = _ready_line(proc)
        if line:
            ready = json.loads(line)
            header = Path(ready["header_file"]).read_text(encoding="ascii").strip()
            snapshot = read_snapshot(fetch or fixture_fetch, ready["base_url"], header)
            secrets = (ready["home"], str(Path(ready["home"]).parent), header.split()[-1], _user_home())
    finally:
        code, err = _stop(proc)
    if snapshot is None:
        raise _not_ready(code, err)
    if code != 0:
        raise SnapshotUnavailable(f"the seeded session exited {code}: {err.strip()[-500:]}")
    return require_public(snapshot, secrets)


def _user_home() -> str:
    home = os.path.expanduser("~")
    return home if len(home.strip("/")) > 1 else ""  # a root-level home would match every path


def _not_ready(code: int, err: str) -> Exception:
    message = err.strip().splitlines()[-1] if err.strip() else f"exit {code}"
    if code == 2:
        return SeedRefused(message)
    return SnapshotUnavailable(f"the seeded session never became ready: {message}")


SEEDED_SIDEBAR_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Factonio seeded sidebar</title>
  <style>{DESKTOP_SHELL_CSS}
    .hd-right-pane {{ min-height: 100vh; }}
  </style>
  {BOOT_SNIPPET}
</head>
<body>
  <aside class="hd-right-pane"><div class="hd-pane-mount" id="pane-mount"></div></aside>
  <script type="module">
    import {{ __mount }} from 'react';
    import {{ bootPlugin, closedAsk, pressAll }} from '/__harness/mock-data.js';
    import {{ SEEDED }} from '/__harness/seeded-snapshot.js';

    // Only the seeded session's own snapshot answers: the global reads it took, by exact route. Anything else (a
    // session-scoped read, an action, any write) is a 404, so nothing falls back to demo data or is forwarded.
    const notServed = () => Promise.reject({{ status: 404, body: {{ detail: {{ code: 'not_found', message: 'Not served by the seeded capture' }} }} }});
    window.__fcRestFault = (path) => {{
      const [route, query = ''] = String(path).split('?');
      const scope = new URLSearchParams(query).get('scope');
      if (route === '/status') return Promise.resolve(SEEDED.status);
      if (route === '/v2/workstreams' && scope === 'global') return Promise.resolve(SEEDED.workstreams);
      if (route === '/v2/inbox' && scope === 'global') return Promise.resolve(SEEDED.inbox);
      const hit = SEEDED.details[route] ?? SEEDED.items[route];
      return hit === undefined ? notServed() : Promise.resolve(hit);
    }};
    window.__fcMock = {{ sessionId: null, visible: true, __version: 1 }};
    const first = SEEDED.inbox.items.find(i => i.needs_you)?.id;
    const {{ regs }} = await bootPlugin(() => notServed(), {{ 'rail.filter': 'all' }});
    const qs = new URLSearchParams(location.search);
    const paneW = Number(qs.get('pane'));
    if ([260, 280, 320, 344, 480, 560].includes(paneW)) document.documentElement.style.setProperty('--hd-pane-w', `${{paneW}}px`);
    __mount(document.getElementById('pane-mount'), () => regs.pane.render());
    const settle = (ms = 120) => new Promise(r => setTimeout(r, ms));
    await settle(240);
    if (first !== undefined) await pressAll(closedAsk(first), settle);
    window.__ready = true;
  </script>
</body>
</html>
"""


def seeded_routes(snapshot: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """The routes a seeded harness adds: the snapshot module and the sidebar page over it."""
    module = f"export const SEEDED = {json.dumps(snapshot, ensure_ascii=True)};\n"
    return {"/__harness/seeded-snapshot.js": (_JS, module), "/__harness/sidebar.html": (_HTML, SEEDED_SIDEBAR_HTML)}
