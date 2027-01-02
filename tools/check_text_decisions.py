"""Reject new text decisions; require removal of spent exceptions in the same change."""

import argparse
import hashlib
import sys
from collections import Counter
from pathlib import Path
import subprocess

from text_guard.rules import Scan
from text_guard.syntax import parse


def files() -> dict[str, str]:
    paths = (
        subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
        .decode()
        .split("\0")
    )
    result = {}
    for path in paths:
        if not path.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")):
            continue
        if path.startswith(("tests/", "src/desktop/test/")) or path.endswith((".test.ts", ".test.tsx")):
            continue
        if path in {
            "desktop/plugin.js",
            "src/desktop/styles/watermark.generated.ts",
            "src/desktop/types/api.generated.ts",
        }:
            continue
        if Path(path).resolve() != Path.cwd() / path or not Path(path).is_file():
            raise ValueError(f"not a regular source path: {path!r}")
        result[path] = Path(path).read_text(encoding="utf8")
    if not any(p.startswith("src/factonio/") and p.endswith(".py") for p in result) or not any(
        p.startswith("src/desktop/") and not p.endswith(".py") for p in result
    ):
        raise ValueError("missing Python or Desktop source")
    return result


def scan(data: dict[str, str]) -> list[tuple[str, int]]:
    return [item for p, tree in parse(data).items() for item in Scan(p, tree).found.values()]


OWNERS = ("card-facts", "card-readers", "forge-outcomes", "approval-and-intake", "weakened-checks")
DIRECTORY = Path("tools/text_guard/inventory")
INITIAL = '3ea5a743b46f59389e61727cabcce9dbbf6ddc2d31d99cf57f009818e9d12e51'
Entry = tuple[str, str, str]


def inventory(parts: dict[str, str]) -> Counter[Entry]:
    if set(parts) != set(OWNERS):
        raise ValueError("missing or unknown removal owner in inventory")
    rows: Counter[Entry] = Counter()
    for owner, text in parts.items():
        for row in text.splitlines():
            site, _, reason = row.partition("\t")
            if not site or not reason.strip() or "\t" in reason or "\0" in row:
                raise ValueError(f"{owner}: each site needs a reason")
            rows[owner, site, reason] += 1
    return rows


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True)


def trusted(base: str, current: Counter[Entry]) -> Counter[Entry]:
    rev = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
    if not git("ls-tree", "-z", rev, "--", str(DIRECTORY)):
        # Only the reviewed introduction can run against a pre-guard base.
        digest = hashlib.sha256(repr(sorted(current.elements())).encode()).hexdigest()
        if (
            digest != INITIAL
            or git("rev-parse", "--is-shallow-repository").strip() != "false"
            or git("log", "--full-history", "-1", "--format=%H", rev, "--", str(DIRECTORY))
        ):
            raise ValueError("no trusted text inventory at base")
        return current
    return inventory({owner: git("show", f"{rev}:{DIRECTORY}/{owner}.tsv") for owner in OWNERS})


def violations(found: list[tuple[str, int]], current: Counter[Entry], before: Counter[Entry]) -> list[str]:
    left = Counter(site for _, site, _ in current.elements())
    errors = [
        f"{site}: new or changed exception ({owner}); inventory may only shrink" for owner, site, _ in current - before
    ]
    for site, line in found:
        if not left[site]:
            path, scope, op, _ = site.rsplit(":", 3)
            errors.append(f"{path}:{line}: {scope} uses {op} to decide from text")
        else:
            left[site] -= 1
    errors.extend(f"{site}: stale exception; remove it" for site in left.elements())
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="trusted pre-change commit, e.g. origin/main")
    args = parser.parse_args()
    try:
        if DIRECTORY.resolve() != Path.cwd() / DIRECTORY or any(p.is_symlink() for p in DIRECTORY.iterdir()):
            raise ValueError("inventory cannot use symlinks")
        current = inventory({p.stem: p.read_text(encoding="utf8") for p in DIRECTORY.iterdir() if p.suffix == ".tsv"})
        before = trusted(args.base, current)
        data = files()
        found = scan(data)
        errors = violations(found, current, before)
    except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Text decision check incomplete: {exc}")
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        sys.exit(
            "Wording can change. Decide from recorded facts, exact identifiers or documented machine status instead."
        )
    print(f"Text decisions: scanned {len(data)} files; {len(found)} reviewed sites remain.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
