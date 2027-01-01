"""We know named services, names and random-looking values; a short secret in an unknown place passes (#978)."""

import re
from collections.abc import Collection, Sequence
from urllib.parse import unquote

from .vocabulary import CREDENTIAL_RE, LINE_TAIL, WITHHELD_BARRIER, WITHHELD_SENSITIVE as MARK, contains_holdout_reference, names_any

_ROOT = "(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes|etc|usr|data|run|Library)"
_START = rf"(?:/{_ROOT}/|~[/\\]|[A-Za-z]:[/\\](?!/)|(?i:file):/|(?<![\w\\])\\\\[\w.$-]+[/\\])"
# Prose and addresses compete for the same span: an assignment must never eat the rest of a query.
_ADDRESS = (r"(?P<address>(?i:(?<![\w+.-])(?:https?(?::|%3a|%253a)|(?<![/\\~])(?:(?:[\w-]+\.)+[\w-]+(?::\d+)?(?=/|%2f|%252f)|localhost:\d+/))"
            r'''|(?<![\w./~-])(?:\\?/|%2f|%252f)|[?&#])[^\s"'`<>]++(?:(?<==)(?:"[^"\r\n]*"|'[^'\r\n]*'))?)''')
_RECORD = re.compile(CREDENTIAL_RE.pattern + rf"|(?!/{_ROOT}/)" + _ADDRESS)  # events keeps quoted host paths together
_PRIVATE = re.compile("|".join((
    CREDENTIAL_RE.pattern, r"(?<![\w+.-])(?!(?i:https?|file):)[A-Za-z][\w+.-]*://\S+",
    *(rf"(?<={q}){_START}[^{q}\r\n]*(?={q})" for q in "\"'`"),
    rf"(?<![\w./~-])(?:{_START}|(?:\.\.[/\\])+{_ROOT}[/\\]){LINE_TAIL}",
    rf"(?<!\S)\S*?(?i:\.hermes|hermes[_-]home|plugin-data){LINE_TAIL}", _ADDRESS)))
_SERVICES = ((r"hooks\.slack(?:-gov)?\.com", "(?:services|triggers|workflows)/"), (r"(?:\w+\.)?discord(?:app)?\.com", r"api/(?:v\d+/)?webhooks/"),
             (r"api\.telegram\.org", r"(?:file/)?bot\d+:"), (r"(?:[\w-]+\.)?webhook\.office\.com", "webhook"),
             (r"webhook\.site", r"[a-f0-9-]{36}"), (r"hook\.[\w-]+\.make\.com", "."),
             (r"hooks\.zapier\.com", "hooks/catch/"), (r"maker\.ifttt\.com", "trigger/"))
# Documents that people share by link. Their ids look random.
_PUBLIC = re.compile(r"(?:www\.)?(?:figma\.com/(?:design|file|proto|board)|loom\.com/share)/|docs\.google\.com/\w+/d/|drive\.google\.com/file/d/")
# A parameter with one of these words in its name goes, unless its value or another word of the name only describes it.
_SECRET = set("token secret signature sig password passwd pwd otp jwt apikey accesskey credential bearer".split())
_DESCRIBES = set("type required has is count expires expired expiry ttl status enabled policy length max min mode name version".split())
_ORDINARY = set("true false yes no on off null none required missing invalid expired".split())
# These are often ordinary, so the value decides.
_MAYBE = {"key", "code", "auth", "session", "cookie"}
# After one of these words, or beside it, a shorter or a hexadecimal value is a key too.
_HINT = _SECRET | _MAYBE | set("hook hooks webhook webhooks reset invite invitation share verify verification activate activation confirm "
                               "confirmation magic private unsubscribe".split())
_FOLDER = re.compile(r"/@fs/|/(?:home|Users)/[^/?#]+/|/Volumes/|/var/folders/|\b[A-Za-z]:[/\\]|(?i:\.hermes|hermes[_-]home|plugin-data)")


def decoded(text: str) -> str:
    for _ in range(5):
        if '%' not in text or (plain := unquote(text)) == text:
            break
        text = plain
    return text.replace(r"\/", "/")


def _words(name: str) -> set[str]:
    return {w.lower() for w in re.split(r"[-_.]|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", name)}


def _random(value: str, hinted: bool) -> bool:
    """Whether ``value`` holds a run that changes between small letters, capitals and digits far more often than words do. Commits,
    ids in hexadecimal and the names of built files are not secret by themselves."""
    if re.fullmatch(r"[a-fA-F\d-]+|sha\d+[:-][a-fA-F\d]+", value):
        return hinted and len(value) >= 16
    if not hinted and re.fullmatch(r".*\.[a-zA-Z][a-zA-Z0-9]{0,7}", value):
        return False
    return any(_mixed(run, hinted) for run in re.findall(r"[a-zA-Z\d]+", value) if len(run) >= (16 if hinted else 20))


def _mixed(run: str, hinted: bool) -> bool:
    if re.fullmatch(r"[a-fA-F\d]+", run):
        return hinted
    if run.isdigit() or run.isalpha() and (run.islower() or run.isupper()):
        return False
    if hinted and len(run) >= 22 and re.search(r"\d", run):
        return True
    changes = len(run) - 1 - len(re.findall(r"(?=[a-z]{2}|[A-Z][a-z]|\d{2})", run))  # inside a word or a number nothing changes
    return changes > (.35 if re.search("[A-Z]", run) and re.search("[a-z]", run) else .2 if hinted else .25) * (len(run) - 1)


def _one_time_code(value: str) -> bool:
    return bool(re.fullmatch(r"\d{6,8}|(?=.*\d)(?=.*[a-fA-F])(?![a-zA-Z]+\d+$)[\da-fA-F]{4,8}", value))


def _secret_field(name: str, value: str) -> bool:
    words = _words(name)
    if value.lower() in _ORDINARY or words & _DESCRIBES:
        return _random(value, True)
    return bool(words & _SECRET or name.lower() == "authorization" or "key" in words and words & {"api", "private", "access"}
                or words & _MAYBE and (_one_time_code(value) or _random(value, True)) or _random(value, False))


def _address(raw: str, folders: Sequence[str], depth: int = 0) -> str:
    base = re.split(r"[?#&]", raw, maxsplit=1)[0]
    plain = decoded(base)
    authority, _, path = re.sub(r"(?i)^(?:https?:)?//", "", plain).partition("/")
    host = re.sub(r":\d+$", "", authority.lower()).rstrip(".")
    local = re.fullmatch(r"localhost|127\.[\d.]+|0\.0\.0\.0|\[::1?\]|[\w-]+\.local", host)
    parts = path.split("/")
    if (depth > 3 or "@" in authority or _FOLDER.search(plain) or any(re.search(f, plain) for f in folders)
            or local and re.match(r"(?:root|tmp|var|opt|mnt|srv|etc|usr|run|Library)/[^/]+/", path)
            or any(re.fullmatch(domain, host) and re.match(start, path, re.I) for domain, start in _SERVICES)
            or not _PUBLIC.match(f"{host}/{path}") and any(
                _random(p, bool(_words("-".join(parts[max(i - 1, 0):i + 1])) & _HINT)) for i, p in enumerate(parts) if len(p) >= 16)
            or (_address(plain, folders, depth + 1) != plain if re.search(r"[?#&]", plain) else CREDENTIAL_RE.search(path))):
        return MARK

    def parameter(m: re.Match[str]) -> str:
        sep, field = m.groups()
        name, eq, value = decoded(field).partition("=")
        nested = value if eq else name
        if (value and _secret_field(name, value) or sep == "#" and base and _random(nested, True) or re.match(_START, nested)
                or (_address(nested, folders, depth + 1) != nested if re.search(r"[/?#&]", nested) else CREDENTIAL_RE.search(nested))):
            return sep + MARK
        return m[0]
    return base + re.sub(r'''([?#&])([^?#&=]*+=(?:"[^"]*"|'[^']*'|[^&#]*)|[^?#&]+)''', parameter, raw[len(base):])


def withhold_addresses(text: str, folders: Sequence[str] = (), *, review: bool = False) -> str:
    roots = [rf"{re.escape(f)}(?![\w-])" for f in folders if f]
    def one(m: re.Match[str]) -> str:
        raw = m[0].rstrip(".,;:!?)]}*")
        return _address(raw, roots) + m[0][len(raw):] if m["address"] else MARK
    scan = _PRIVATE if review else _RECORD
    if roots:
        scan = re.compile(rf'''(?<![\w.~-])(?:{'|'.join(roots)})[^"'`\r\n]*|''' + scan.pattern)
    return scan.sub(one, text)


def review_text(text: str, hidden: Collection[str] | None = (), folders: Sequence[str] = ()) -> str:
    blocked = hidden is None or any(contains_holdout_reference(t) or names_any(t, hidden) for t in {text, decoded(text)})
    return WITHHELD_BARRIER if blocked else withhold_addresses(text, folders, review=True)
