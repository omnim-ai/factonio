"""We know named services, names and random-looking values; a short secret in an unknown place passes (#978)."""

import json
import re
from functools import lru_cache
from collections.abc import Callable, Collection, Iterator, Sequence
from typing import Any
from unicodedata import normalize
from urllib.parse import unquote

import unicodedata

WITHHELD_BARRIER = "[withheld: barrier]"
MARK = "[withheld: secret or unsafe reference]"
# Older records still carry these placeholders.
HOLDOUT_REDACTED = "[redacted]"
REDACTED_PATH = "<path>"
HOLDOUT_PATH_RE = re.compile(r"h\s*o\s*l\s*d[\s_./\\-]*o\s*u\s*t\s*s?\s*[/\\]", re.IGNORECASE)
INVISIBLE_CODE_POINTS = frozenset(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFFA0, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10),
     *range(0xE0100, 0xE01F0)]
)
ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\x9d[^\x07\x9c]*(?:\x07|\x9c|$)"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\|$)|[\x90\x98\x9e\x9f][^\x9c]*(?:\x9c|$)"
    r"|\x1b[ -/]*[0-~]"
)
ANSI_SYNTAX = frozenset("\x07\x1b\x90\x98\x9b\x9c\x9d\x9e\x9f")


def replacement(ch: str, keep: frozenset) -> str | None:
    if ch in keep:
        return ch
    if ch in "\t\n\r":
        return ch if keep else " "
    category = unicodedata.category(ch)
    if category in ("Zl", "Zp"):
        return " "
    if category.startswith("C") or ord(ch) in INVISIBLE_CODE_POINTS:
        return None
    return ch


@lru_cache(maxsize=1 << 12)
def folded_character(ch: str, keep_ansi: bool) -> str:
    return normalize("NFKC", replacement(ch, ANSI_SYNTAX if keep_ansi else frozenset()) or "")


_ROOT = "(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes|etc|usr|data|run|Library)"
_START = rf"(?:/{_ROOT}/|~[/\\]|[A-Za-z]:[/\\](?!/)|(?i:file):/|(?<![\w\\])\\\\[\w.$-]+[/\\])"
# Prose and addresses compete for the same span: an assignment must never eat the rest of a query.
_ADDRESS = (r"(?P<address>(?i:(?<![\w+.-])(?:https?(?::|%3a|%253a)|(?<![/\\~])(?:(?:[\w-]+\.)+[\w-]+(?::\d+)?(?=/|%2f|%252f)|localhost:\d+/))"
            r'''|(?<![\w./~-])(?:\\?/|%2f|%252f)|[?&#])[^\s"'`<>]++(?:(?<==)(?:"[^"\r\n]*"|'[^'\r\n]*'))?)''')
_SERVICES = ((r"hooks\.slack(?:-gov)?\.com", "(?:services|triggers|workflows)/"), (r"(?:\w+\.)?discord(?:app)?\.com", r"api/(?:v\d+/)?webhooks/"),
             (r"api\.telegram\.org", r"(?:file/)?bot\d+:"), (r"(?:[\w-]+\.)?webhook\.office\.com", "webhook"),
             (r"webhook\.site", r"[a-f0-9-]{36}"), (r"hook\.[\w-]+\.make\.com", "."),
             (r"hooks\.zapier\.com", "hooks/catch/"), (r"maker\.ifttt\.com", "trigger/"),
             (r"(?:[\w-]+\.)?infura\.io", "(?:ws/)?v3/"), (r"events\.pagerduty\.com", "integration/"), (r"hc-ping\.com", "."))
# Pages that people share by link. Their ids look random, so only a name such as `token` makes a part of them secret.
_PUBLIC = re.compile(r"(?:www\.)?(?:figma\.com/(?:design|file|proto|board)|loom\.com/share|youtube\.com)/|claude\.ai/(?:design|code/artifact|artifacts?|public|share)/|docs\.google\.com/\w+/d/|"
                     r"drive\.google\.com/file/d/|dashboard\.stripe\.com/")
# A ULID, the place of a file in a GitHub diff, and ids such as `e_12ab...` or `k12ab...`.
_ID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}|diff-[a-f\d]+|[a-z]{1,3}_?[a-f\d]{12,}")
# A parameter with one of these words in its name goes, unless its value or another word of the name only describes it.
_SECRET = set("passwort kennwort senha contraseña contrasena token secret signature sig password passwd pwd otp jwt apikey accesskey credential bearer".split())
_MANY = {"passwords": "password", "secrets": "secret", "credentials": "credential"}
_DESCRIBES = set("usage used limit budget type required has is count expires expired expiry ttl status enabled policy length max min mode name version hint".split())
_ORDINARY = set("list tuple set dict sequence iterable mapping true false yes no on off null none undefined required optional missing invalid expired inherit read write "
                "string str number int bool boolean object any unknown include omit same-origin masked hidden visible shown".split())
# The name of a method, the colour `blue-500`, and a word with a number such as `base64`.
_KIND = re.compile(r"(?i)(?:hmac-?)?sha-?\d+|[hrpe]s\d{3}|ed25519|rsa\d*|oauth2?")
_COLOUR = re.compile(r"[a-z]+(?:-[a-z]+)*-\d{1,4}")
_NUMBERED = re.compile(r"[a-zA-Z]+(?:[-_][a-zA-Z]+)*[-_]?\d[\d.]{0,4}|v?\d[\d.]*")
_ENDS = ("password", "passwd", "passphrase", "apikey", "accesstoken", "authtoken", "secretkey")  # PGPASSWORD is one word
# These are often ordinary, so the value decides.
_MAYBE = {"key", "code", "auth", "session", "cookie"}
# After one of these words, or beside it, a shorter or a hexadecimal value is a key too.
_HINT = _SECRET | _MAYBE | set("hook hooks webhook webhooks reset invite invitation share verify verification activate activation confirm "
                               "confirmation magic private unsubscribe".split())
_FOLDER = re.compile(r"/@fs/|/(?:home|Users)/(?!(?:\d+|[\da-f-]{36}|[:{][^/]*)/)[^/?#]+/|/Volumes/|/var/folders/|\b[A-Za-z]:[/\\]|(?i:\.hermes|hermes[_-]home|plugin-data)")


@lru_cache(maxsize=1 << 10)
def _escape(text: str) -> str:
    return decoded(text)


def decoded(text: str) -> str:
    for _ in range(5):
        if '%' not in text or (plain := unquote(text)) == text:
            break
        text = plain
    return text.replace(r"\/", "/")


def _words(name: str) -> frozenset[str]:
    return _split(name) if len(name) <= 200 else _split.__wrapped__(name)


@lru_cache(maxsize=1 << 13)
def _split(name: str) -> frozenset[str]:
    return frozenset({_MANY.get(w.lower(), w.lower()) for w in re.split(r"[-_.]|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", name)})


def _random(value: str, hinted: bool) -> bool:
    """Whether ``value`` holds a run that changes between small letters, capitals and digits far more often than words do. Commits,
    ids in hexadecimal and the names of built files are not secret by themselves."""
    if re.fullmatch(r"[a-fA-F\d-]+|sha\d+[:-][a-fA-F\d]+", value) or _ID.fullmatch(value):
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
    if _pass(name):
        return _named(name, value)
    if value.lower() in _ORDINARY or words & _DESCRIBES:
        return _random(value, True)
    return bool(_strong(words) or words & _MAYBE and (_one_time_code(value) or _random(value, True)) or _random(value, False))


def _strong(words: frozenset[str]) -> bool:
    return bool(words & _SECRET or "authorization" in words or "key" in words and words & {"api", "private", "access"}
                or any(w.endswith(_ENDS) for w in words))


def _pass(name: str) -> bool:
    """`DB_PASS` and `smtpPass`. The word alone counts tests."""
    return bool(re.search(r"[a-zA-Z\d][-_.](?i:pass)$|[a-z\d]Pass$", name))


def _named(name: str, value: str) -> bool:
    """The same for a field in prose, code or data, where `key` and `code` mostly name something ordinary."""
    words = _words(name)
    if _pass(name):
        return value.lower() not in _ORDINARY and not re.fullmatch(r"[\d.,_ ]*", value) and (name.isupper() or _chosen(value))
    strong = _strong(words) or name.lower() in ("cookie", "set-cookie")
    if value.lower() in _ORDINARY or words & _DESCRIBES:
        return strong and _random(value, True)
    return strong or bool(words & _MAYBE) and _random(value, False)


def _may_name(name: str) -> bool:
    """Whether a field of this name can hold a secret at all, whatever its value."""
    words = _words(name)
    return _strong(words) or bool(words & _MAYBE) or name.lower() in ("cookie", "set-cookie") or _pass(name)


_PARAM = re.compile(r'''([?#&])([^?#&=]*+=(?:"[^"]*"|'[^']*'|[^&#]*)|[^?#&]+)''')
_TOKEN = (r"(?<![a-zA-Z\d])(?:(?:gh[pousr]_|github_pat_|glpat-|xox[abposr]-|sk-|AKIA|ASIA|AIza)[\w-]{8,}"
          r"|(?:[sr]k_(?:live|test)_|whsec_|shp(?:at|ss|ca|pa)_|hf_|dop_v1_|SG\.)[\w.-]{16,}|npm_[a-zA-Z0-9]{20,}|eyJ[\w-]{8,}\.[\w-]+\.[\w-]*)")
_FIELD = re.compile(r'''(?<![\w.-])(?P<name>[\w.-]++)(?:\\*["']|\*\*)?[ \t]*+(?P<op>:=|=|:(?!//)|\|(?=[ \t]*[^\s|]+[ \t]*\|)|>(?=[^<>\s]+</))(?!=)>?(?:\*\*)?[ \t]*+(?:\\\r?\n[ \t]*+)?''')
# A value that only refers to one, as in code and settings.
_REFERENCE = re.compile(r"(?:process\.env|import\.meta|os\.environ|config|settings|secrets|self|this|req|request|options|props|env)\.")
# `-p` is a password only for these programs; `password is ...` and `token ...` are prose.
_LOGIN = re.compile(r"\b(?:mysql\w*|mariadb|sshpass|login)\b[^;&|\n]*$")
# Here only the place says what the value is.
_PLACED = (r"\bhtpasswd[ \t]+(?=(?:-\w+[ \t]+)*-\w*b)(?:-\w+[ \t]+)*(?:[^\s;&|]+[ \t]+){1,2}(?P<last>[^\s;&|]+)(?=[ \t]*(?:[;&|\r\n\"'`]|$))"
           r"|(?i:\bsetx[ \t]+(?:/m[ \t]+)?\w*(?:pass(?:word)?|token|secret|key)[ \t]+)(?P<set>\"[^\"\r\n]*\"|[^\s\"'`]+)"
           r"|(?i:<input\b[^<>]*\btype=[\"']?password\b[^<>]*\bvalue=)(?P<input>\"[^\"]*\"|'[^']*'|[^\s<>\"']+)")
# Who logs in to an address. A password can hold anything but a space or a quote; a number after the colon is a port.
_ACCOUNT = r"""(?P<account>(?<![\w+.-])[A-Za-z][\w+.-]*+://[^\s/:@"'`]*:(?!\d+(?:[/?#]|$))[^\s"'`]+@[^\s"'`<>]*)"""
_SAID = (r"(?i:(?<![\w-])(?P<said>password|passwd|passphrase|passwort|kennwort|senha|contraseña|token|secret|key|otp|(?:your|my)[ \t]+pin|passcode|\w+_(?:key|token|secret|password))"
         r"(?:\t+|[ \t]+(?P<be>(?:is|was|é|ist|es)[ \t]+)?))")


def _embedded(value: str) -> bool:
    return bool(re.search(_TOKEN, value) or any(_assignment(m) for m in _FIELD.finditer(value)))


# Offsets in one reading, and what was found there.
_Span = tuple[int, int, str]


def _random_part(parts: Sequence[str]) -> bool:
    hinted = False  # by this part, or by one before it
    for part in parts:
        hinted = hinted or bool(_words(part) & _HINT)
        if len(part) >= 16 and _random(part, hinted):
            return True
    return False


def _address(raw: str, folders: Sequence[str], credential: Callable[[str], object], depth: int = 0) -> Iterator[_Span]:
    base = re.split(r"[?#&]", raw, maxsplit=1)[0]
    plain = decoded(base)
    authority, _, path = re.sub(r"(?i)^(?:[a-z][\w+.-]*:)?//", "", plain).partition("/")
    host = re.sub(r":\d+$", "", authority.lower()).rstrip(".")
    local = re.fullmatch(r"localhost|127\.[\d.]+|0\.0\.0\.0|\[::1?\]|[\w-]+\.local", host)
    parts, public = path.split("/"), _PUBLIC.match(f"{host}/{path}")

    def nested(value: str, separators: str) -> str:
        if re.search(separators, value):
            kinds = {kind for _, _, kind in _address(value, folders, credential, depth + 1)}
            return "secret" if "secret" in kinds else "path" if kinds else ""
        return "secret" if credential(value) else ""

    if (depth > 3 or "@" in authority
            or any(re.fullmatch(domain, host) and re.match(start, path, re.I) for domain, start in _SERVICES)
            or not public and _random_part(parts)):
        yield 0, len(raw), "secret"
        return
    kind = nested(plain if re.search(r"[?#&]", plain) else path, r"[?#&]")
    if kind or _FOLDER.search(plain) or any(re.search(f, plain) for f in folders) or (
            local and re.match(r"(?:root|tmp|var|opt|mnt|srv|etc|usr|run|Library)/[^/]+/", path)):
        yield 0, len(raw), kind or "path"
    for m in _PARAM.finditer(raw, len(base)):
        sep, field = m.groups()
        name, eq, value = decoded(field).partition("=")
        part = value if eq else name
        if (value and _secret_field(name, value) and (not public or _words(name) & (_SECRET | _MAYBE))
                or sep == "#" and base and not public and _random(part, not _ID.fullmatch(part))):
            yield *m.span(2), "secret"
        elif (kind := nested(part, r"[/?#&]")) or re.match(_START, part):
            yield *m.span(2), kind or "path"


# Carry source ranges through decoding and folding: never return the matching spelling to the caller.
_View = tuple[str, Sequence[tuple[int, int]]]
_ESCAPE = re.compile(r"%[c-fC-F][\da-fA-F](?:%[89aAbB][\da-fA-F]){1,3}|%[\da-fA-F]{2}|\\/")


_WRITTEN = re.compile(r"\\+(?:(?:u001[bB]|x1[bB]|033|e)\[[\d;]*m|[nrt]|u[\da-fA-F]{4})")


def _spoken(written: str) -> str:
    plain = written.lstrip("\\")
    if plain in ("n", "r", "t"):
        return "\t" if plain == "t" else "\n"
    ch = "" if "[" in plain else chr(int(plain[1:], 16))
    return ch if ch.isprintable() and ch else "\n"


def _rewrite(view: _View, pattern: re.Pattern[str], read: Callable[[str], str] | None = None) -> _View:
    text, positions = view
    out, at = [], 0
    indices: list[tuple[int, int]] = []
    for match in pattern.finditer(text):
        start, end = match.span()
        out.append(text[at:start])
        indices.extend(positions[at:start])
        if read:
            part = read(match[0])
            out.append(part)
            indices.extend([(positions[start][0], positions[end - 1][1])] * len(part))
        at = end
    if not at:
        return view
    indices.extend(positions[at:])
    return "".join(out) + text[at:], indices


def _fold(view: _View, ansi: bool) -> _View:
    chars, indices = [], []
    for ch, pos in zip(*view, strict=True):
        if part := folded_character(ch, ansi):
            chars.append(part)
            indices.extend([pos] * len(part))
    folded: _View = ("".join(chars), indices)
    if ansi:
        for _ in range(5):
            stripped = _rewrite(folded, ANSI_ESCAPE_RE)
            if stripped is folded:
                break
            folded = stripped
        return _fold(folded, False)
    return folded


_BREAKS = dict.fromkeys(map(ord, "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), "\n")


def _views(text: str) -> Iterator[_View]:
    yield text, ()
    written = _WRITTEN.search(text)
    if text.isascii() and text.isprintable() and "%" not in text and r"\/" not in text and not written:
        return
    positions = [(i, i + 1) for i in range(len(text))]
    # A rare line break can also begin a line of its own.
    starts: list[_View] = [(t, positions) for t in dict.fromkeys((text, text.translate(_BREAKS)))]
    if written:
        starts.append(_rewrite(starts[0], _WRITTEN, _spoken))
    seen = {text}
    for start in starts:
        for view in _readings(start):
            if view[0] not in seen:
                seen.add(view[0])
                yield view


def _readings(start: _View) -> Iterator[_View]:
    """A control can split a percent escape, or be encoded itself. Check both orders."""
    for ansi in (None, False, True):
        view, unusual = start, False
        for _ in range(6):
            if not (view[0].isascii() and view[0].isprintable()):
                unusual = True
                if ansi is not None:
                    view = _fold(view, ansi)
            yield view
            if (plain := _rewrite(view, _ESCAPE, _escape)) is view:
                break
            view = plain
        if not unusual:
            break  # nothing to fold on the way, so the other orders read the same


_QUOTE = "|".join(rf"{q}(?:[^\\{q}\r\n]|\\.)*+{q}?" for q in "\"'`")
# A word, a quoted text, and a quoted text inside JSON that is itself a text.
_VALUE = re.compile(rf'''(?:{_QUOTE}|\\+"(?:(?!\\+")[^\r\n])*+(?:\\+")?|[^\s"'`]{{1,256}})''')
_REST = re.compile(r'''[^\s"'`]*''')  # a longer word is judged by its start and goes as a whole
# Where a word without quotes ends before the next space: at the next field, at a tag, or at what was withheld before.
_NEXT = re.compile(r"[,;&](?=[\w.-]+[:=]\S)|<(?=/|[a-z]+[\s/>])|" + re.escape(MARK[:10]))
_BLOCK = re.compile(r"[|>][+-]?\d?[ \t]*\r?\n(?:[ \t]+[^\n]*(?:\n|\Z))+")  # YAML: the indented lines are the value
_AUTH = re.compile(r"(?i)(?:bearer|basic|token)\b[ \t]+")
_KEY_BLOCK = r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END[A-Z ]*PRIVATE KEY-----|\Z)"
_PATH_END = r'''[^\s"'`<>()[\]{}]*+'''
_COMMON = re.compile(r"/usr/(?:local/)?(?:s?bin|lib\w*|share|include)\b")  # the same on every computer
_METHOD = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) $")  # then it is a web route
_MORE = re.compile(rf"\s+{re.escape(MARK)}|" + r"[ \t]+[\w*]")


def _scanners(folders: Sequence[str]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """What finds secrets, addresses and paths, and what finds a quoted path: it may hold spaces, and a secret beside it."""
    start = "|".join((_START, r"~[a-z_][\w-]*/", rf"/{_ROOT}\b", r"(?:\.\.[/\\])+" + _ROOT + r"[/\\]", *folders))
    quoted = re.compile("|".join(rf"(?<={q})(?:{start})[^{q}\r\n]*" for q in "\"'`"))
    return re.compile("|".join((
        _KEY_BLOCK, _TOKEN,
        _PLACED, _ACCOUNT,
        rf"(?P<path>(?:(?<![\w./~-])|(?<=\s-[a-zA-Z]))(?:{start}){_PATH_END}|(?<![a-zA-Z\d])(?i:file):/{_PATH_END})",
        _ADDRESS, rf"(?P<uri>(?<![\w+.-])[A-Za-z][\w+.-]*+://{_PATH_END})",
        r"(?i:(?<![\w-])(?P<auth>bearer|-u|--user|--[\w-]*(?:pass(?:word|wd|phrase)?|pwd|token|secret|credentials?|(?:api|access|private|secret)[-_]?key))(?:[ \t]+|=))", r"(?<=\s)(?P<flag>-p)[ \t]*", _FIELD.pattern, _SAID,
    ))), quoted


def _assignment(m: re.Match[str]) -> int:
    """Where the secret after a name, an option or a word such as `password` ends, or 0. A name alone decides nothing: the value
    must be one, not a type, a reference, a call, or the next word of a sentence."""
    text, at, kinds = m.string, m.end(), m.groupdict()
    name, option = kinds["name"] or "", (kinds.get("auth") or "").lower()
    if name and not _may_name(name):
        return 0
    scheme = _AUTH.match(text, at) if "authorization" in _words(name) else None
    if name and (block := _BLOCK.match(text, at)):
        return block.end() - block[0].endswith("\n") if _named(name, block[0].split("\n", 1)[1].strip()) else 0
    v = _VALUE.match(text, scheme.end() if scheme else at)
    if not v or not re.search(r"\w", v[0]) or not scheme and _refers(text, v):
        return 0
    plain = text[v.start():_trimmed(text, v, v.end())].strip("\"'`")
    if not re.search(r"\w", plain):
        return 0
    if kinds.get("said"):
        found = _told(m, plain)
    elif kinds.get("flag"):
        found = bool(_LOGIN.search(text[max(0, m.start() - 200):m.start()]))
    elif option:
        found = ":" in v[0] if option in ("-u", "--user") else not _speaks_of(text, v, plain) if option != "bearer" else bool(
            re.match(r"[\w.~+/-]{8,}", plain) and not plain.rstrip(".:").isalpha() or len(plain) >= 8 and _chosen(plain))
    else:
        found = bool(scheme) or _field_value(m, v, plain)
    return _trimmed(text, v, _shell_word(text, v)) if found else 0


def _refers(text: str, v: re.Match[str]) -> bool:
    """Whether the word is a variable, a placeholder or a call, and not a password that begins like one."""
    word, line = v[0], text[v.start():v.start() + 400].split("\n", 1)[0]
    if _REFERENCE.match(word):
        return True
    if word[0] == "$":
        name = re.match(r"\$(?:[A-Za-z_]\w*|\d(?!\w)|[{(@*#?!])", word)
        return name is not None and not _cased(name[0])
    if word[0] == "<":
        named = re.match(r"<([A-Za-z][\w .:/|-]*)/?>", line)
        return named is not None and not _cased(named[1])
    if word[0] in "{[(":
        return not _cased(word) or bool(re.match(r"[\[{(]+[\"'\s]", line))
    return bool(re.match(r"[A-Za-z_][\w.]*\((?:[^\n]*\)|\s*$)", line)) and not _cased(word)


def _cased(text: str) -> bool:
    """Capitals, small letters and digits mixed in one word. A name such as `createSha256` is made of words with a number after them."""
    return any(re.search(r"[A-Z]", w) and re.search(r"[a-z]", w) and re.search(r"\d", w) and not re.fullmatch(r"(?:[A-Z]?[a-z]{2,}\d{0,4}|[A-Z]+\d{0,4}|_)+", w)
               for w in re.findall(r"\w{6,}", text))


def _speaks_of(text: str, v: re.Match[str], plain: str) -> bool:
    """`the --token flag`: an option in a sentence, with an ordinary word after it."""
    return v[0].isalpha() and v[0].islower() and (bool(_MORE.match(text, v.end())) or plain in ("flag", "option", "argument", "parameter"))


def _trimmed(text: str, v: re.Match[str], stop: int) -> int:
    """Where the value ends. Without quotes that is the next space: a password can hold any sign. What closes the text around it stays."""
    if re.match(r"[\"'`]|\\+\"", v[0]) or text[stop - 1] in "\"'`":
        return stop
    if more := _NEXT.search(text, v.start() + 1, stop):
        stop = more.start()
    return v.start() + len(text[v.start():stop].rstrip(")]}>,;.:!?*"))


def _chosen(value: str) -> bool:
    """Whether someone may have thought this up as a password: at least six characters, with letters and digits."""
    return len(value) >= 6 and bool(re.search(r"[a-zA-Z]", value) and re.search(r"\d", value))


def _told(m: re.Match[str], plain: str) -> bool:
    """A secret after its name in a sentence, a table of tabs or a `.netrc`: there the value has to look like one."""
    said, text = m["said"].lower(), m.string
    if said in ("otp", "passcode") or said.endswith("pin"):
        return bool(m["be"] and re.fullmatch(r"\d{4,8}[.,!]?", plain))
    named = m["be"] or "\t" in m[0] or re.search(r"\blogin[ \t]+\S+[ \t]+$", text[max(0, m.start() - 200):m.start()])
    return _random(plain, "_" in said) or _cased(plain) or bool(named and _words(said) & (_SECRET - {"token", "secret"}) and _chosen(plain))


def _shell_word(text: str, v: re.Match[str]) -> int:
    """Where the word ends: a shell joins `a"b c"` and `'a'\\''b c'` into one."""
    rest = _REST.match(text, v.end()) if len(v[0]) == 256 and not re.match(r"[\"'`]|\\+\"", v[0]) else None
    end = rest.end() if rest else v.end()
    while more := re.compile(r"""\\(['"])(?=\1)|(?=["'])""").match(text, end):
        quote = re.compile(_QUOTE).match(text, more.end())
        before = text[max(0, v.start() - 400):more.end()].rpartition("\n")[2]
        if not quote or len(quote[0]) < 2 or quote[0][-1] != quote[0][0] or not more[1] and before.count(quote[0][0]) % 2:
            break  # the quote closes one that was opened before the name
        end = quote.end()
    return end


def _field_value(m: re.Match[str], v: re.Match[str], plain: str) -> bool:
    text, name = m.string, m["name"]
    if text[max(0, m.start("name") - 2):m.start("name")].endswith(("$", "${")):  # `$PWD:` refers to one
        return False
    if "." in name and m["op"] == ":" and re.match(r":|\d", v[0]):  # `token.ts:12`
        return False
    if m["op"] == ":" and v[0][0] == "`" and " " in plain and not any(w.startswith("pass") for w in _words(name)):  # a command in a sentence
        return False
    if m["op"] == "|":
        return _strong(_words(name)) and _chosen(plain)
    if plain == "0":  # "no token: 0 of them"
        return False
    if not _named(name, plain):
        return False
    first = re.split(r"[|,;()<\[]", plain, maxsplit=1)[0]
    if first.lower() in _ORDINARY or _KIND.fullmatch(plain):
        return _random(plain, True)
    return not _prose(m, v, plain) or _random(plain, True) or _chosen(plain) and (_password(name) or not _NUMBERED.fullmatch(plain))


def _password(name: str) -> bool:
    return any(w.startswith("pass") or w in ("pwd", "senha", "kennwort") or w.endswith(_ENDS) for w in _words(name))


def _prose(m: re.Match[str], v: re.Match[str], plain: str) -> bool:
    """Whether this is a sentence, such as `use the design token: blue-500`, and not a setting: there the value has to look like a
    secret. `DB_PASSWORD`, `"token"` and a line of its own are settings."""
    text, name = m.string, m["name"]
    if not (name.isalpha() and name[1:].islower()) or text[m.end("name")] in "\"'\\" or text[v.end():v.end() + 1] in ("'", '"') or "=" in plain:
        return False
    if not _password(name) and (_COLOUR.fullmatch(plain) or re.fullmatch("[a-z]{1,4}", plain)):
        return True
    if m["op"] != ":" or not text[v.start() - 1].isspace():
        return False
    before = re.sub(r"^[\s>*+-]*(?:export[ \t])?", "", text[max(0, m.start("name") - 200):m.start("name")].rpartition("\n")[2])
    return bool(_MORE.match(text, v.end())) or not _password(name) and bool(re.search(r"[\w\]][ \t*_]*$", before))


# A path into the directory of the scenarios, or to it: `/x/holdout` and `runs/x/holdout`, but not a repository, a branch or an address.
# `data/holdout/` is a part of a data set, and "hold out/in" a pair of words.
_SCENARIO = re.compile(r"(?<![^\W_])(?<!\bdata/)(?<!\bdataset/)(?<!\bdatasets/)(?<!\bsplits/)(?!hold out/(?:in|up|on|off|down)\b(?![./-]))" + HOLDOUT_PATH_RE.pattern
                       + r"|(?:(?<![\w:/.~-])[~/]|(?<![\w/-])runs/)[^\s\"'`]{0,400}?/holdouts?(?:/|(?![\w./-]))", re.I)


def _in_directory(text: str) -> bool:
    return _SCENARIO.search(re.sub(r"\s+", " ", text)) is not None


def names_a_scenario_path(text: str) -> bool:
    """Whether `for_record` would withhold the whole text, without working out the rest of its answer."""
    return any(_in_directory(view) for view, _ in _views(text))


def _classify(text: str, scans: tuple[re.Pattern[str], re.Pattern[str]], folders: Sequence[str], scenario: re.Pattern[str] | None) -> Iterator[_Span]:
    if _in_directory(text) or scenario and scenario.search(normalize("NFKC", text).casefold()):
        yield 0, len(text), "scenario"
        return
    yield from ((*m.span(), "path") for m in scans[1].finditer(text) if not _COMMON.match(m[0]))
    end = 0
    for m in scans[0].finditer(text):
        if m.end() <= end or m["name"] and m.start() < end:
            continue  # what only begins inside the last secret, such as a key after `token:`, still goes to its own end
        if m["name"] or m["auth"] or m["flag"] or m["said"]:
            if stop := _assignment(m):
                end = max(end, stop)
                yield m.start(), stop, "secret"
        elif m["address"] or m["uri"] or m["path"]:
            if m["path"] and not _COMMON.match(m[0]) and not (
                    _METHOD.search(text[max(0, m.start() - 8):m.start()]) and not re.match(r"/(?:home|Users|root)/", m[0])):
                yield m.start(), m.end(), "path"
            raw = m[0].rstrip(".,;:!?)]}*")
            for a, b, kind in _address(raw, folders, _embedded):
                yield m.start() + a, m.start() + b, kind
        elif part := next((k for k in ("last", "set", "input") if m[k]), None):
            yield *m.span(part), "secret"
        else:
            yield m.start(), m.end(), "secret"


_BLANK, _COUNT = r"\s*", r"[\d.,_ eE+-]*"  # what may stay under the name of a secret: a report can keep its numbers as text


def _worded(data: Any) -> dict[int, set[str]]:
    """For every list and object in ``data``: which of the two patterns some text in it does not match."""
    inside = lambda item: list(item.values() if isinstance(item, dict) else item)
    every = [data] if isinstance(data, (dict, list)) else []
    for item in every:
        every += [child for child in inside(item) if isinstance(child, (dict, list))]
    found: dict[int, set[str]] = {}
    for item in reversed(every):
        found[id(item)] = {p for child in inside(item) for p in (found[id(child)] if isinstance(child, (dict, list)) else (_BLANK, _COUNT))
                           if isinstance(child, (dict, list)) or isinstance(child, str) and not re.fullmatch(p, child)}
    return found


def _listed(text: str) -> Iterator[tuple[int, int]]:
    """In a text that is JSON, a list or an object can follow the name of a secret: where the strings in it stand."""
    try:
        data = json.loads(text) if text.lstrip()[:1] in ("{", "[") else None
    except ValueError:
        return
    except RecursionError:  # nobody writes such a text by hand, and nobody can tell what is in it
        yield 0, len(text)
        return
    worded = _worded(data)
    found: set[str] = set()
    todo = [(data, False)]
    while todo:
        item, secret = todo.pop()
        if isinstance(item, dict):
            for key, child in item.items():
                holds = _holds(key) if isinstance(child, (dict, list)) and not secret else None
                todo.append((child, secret or key.lower() == "pass" and isinstance(child, str) and _under(key, child)
                             or holds is not None and holds in worded[id(child)]))
        elif isinstance(item, list):
            todo += [(child, secret) for child in item]
        elif secret and isinstance(item, str) and item.strip():
            found |= {json.dumps(item), json.dumps(item, ensure_ascii=False)}
    if found:
        yield from ((m.start() + 1, m.end() - 1) for m in re.finditer("|".join(map(re.escape, found)), text))


def _masked(text: str, cuts: bytearray) -> str:
    pieces: list[str] = []
    at = 0
    for m in re.finditer(b"x+", cuts):
        pieces.extend((text[at:m.start()], MARK))
        at = m.end()
    return "".join(pieces) + text[at:]


class _Rule:
    """What one kind of reader may see. Most strings of a page are the same few field names, states and ids, so the answer for a short
    text is remembered: a page asks for hundreds of thousands of them."""

    def __init__(self, names: frozenset[str], roots: frozenset[str] | None, outside: bool) -> None:
        self.folders = [rf"{re.escape(f.rstrip('/'))}(?![\w.-])" for f in sorted(roots or ()) if f]
        self.scans = _scanners(self.folders if roots is not None else ["/"])
        if roots is None:
            self.folders = [r"^/"]  # An absolute parameter, not the slash in an ordinary web address.
        cases = {normalize("NFKC", t).casefold() for name in names for t, _ in _views(name) if t.strip()}
        self.scenario = re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, cases)) + r")(?![^\W_])") if cases else None
        self.outside = outside
        self.short = lru_cache(maxsize=1 << 13)(self.read)

    def clean(self, text: str) -> str:
        return self.short(text) if len(text) <= 200 else self.read(text)

    def read(self, text: str) -> str:
        cuts = bytearray(len(text))
        for a, b in _listed(text):
            cuts[a:b] = b"x" * (b - a)
        for view, positions in _views(text):
            for a, b, kind in _classify(view, self.scans, self.folders, self.scenario):
                if kind == "scenario":
                    return WITHHELD_BARRIER
                if kind == "secret" or self.outside:
                    if positions:
                        a, b = positions[a][0], positions[b - 1][1]
                    cuts[a:b] = b"x" * (b - a)
        return _masked(text, cuts) if any(cuts) else text[:]  # a plain string, also for a subclass


_rule = lru_cache(maxsize=16)(_Rule)


def _project(value: Any, names: Collection[str] | None, roots: Collection[str] | None, outside: bool) -> Any:
    if names is None:
        return _walk(value, lambda text: WITHHELD_BARRIER)
    return _walk(value, _rule(frozenset(names), None if roots is None else frozenset(roots), outside).clean)


def _argument(words: list[Any], i: int, clean: Callable[[str], str]) -> bool:
    """Whether ``words[i]`` is the secret of the option before it, in a command that is stored word by word."""
    before = words[max(0, i - 20):i]
    if not before or not all(isinstance(w, str) for w in (*before, words[i])) or not before[-1].startswith("-") or words[i].startswith("-"):
        return False
    start, value = " ".join(before)[-200:], re.sub(r"[\"'`\\\s]", "_", words[i])
    return clean(f"{start} {value}").endswith(MARK) and not clean(start).endswith(MARK)


def _singular(name: str) -> str:
    return re.sub(r"(?i)(token|key|cookie)s$", r"\1", name)


@lru_cache(maxsize=1 << 12)
def _holds(key: str) -> str | None:
    """What may stay in a list or an object under ``key``, when that is the name of a secret: nothing but spaces, or the numbers of a
    report that keeps them as text."""
    if key.lower() == "authorization" or not any(_named(_singular(name), "") for name, _ in _views(key)):
        return None
    return _COUNT if key.lower().endswith("tokens") else _BLANK


@lru_cache(maxsize=1 << 12)
def _ordinary(key: str) -> bool:
    """Whether no value at all makes a secret of the field ``key``."""
    return key.lower() != "pass" and not any(_may_name(n) for name, _ in _views(key) for n in (name, _singular(name)))


def _under(key: str, child: Any) -> bool:
    """Whether everything under ``key`` is secret. In data the name decides for several too: `tokens`, `keys`. Counts stay, and so does
    data under `authorization`: it says who allowed something, while a header is text."""
    if child is None or isinstance(child, bool) or _ordinary(key):
        return False
    if isinstance(child, str):
        if key.lower() == "pass":  # in prose this word counts tests
            return _chosen(child) and not re.search(r"\s", child)
        return any(_named(name if re.fullmatch(r"[\d.,_ ]+", child) else _singular(name), child) for name, _ in _views(key))
    if not isinstance(child, (dict, list)):
        return type(child) in (int, float) and bool(_words(key) & {"otp", "password", "passwd", "pwd"}) and _named(key, str(child))
    holds = _holds(key)
    return holds is not None and holds in _worded(child)[id(child)]


def _walk(item: Any, clean: Callable[[str], str], secret: bool = False) -> Any:
    if isinstance(item, str):
        return MARK if secret and item.strip() else clean(item)
    if isinstance(item, list):
        return [_walk(child, clean, secret or _argument(item, i, clean)) for i, child in enumerate(item)]
    if not isinstance(item, dict):
        return item
    result: dict[str, Any] = {}
    slot = 0
    for key, child in item.items():
        shown = clean(key)
        if secret or shown != key:
            while True:
                slot += 1
                shown = f"{MARK} {slot}"
                if shown not in item:
                    break
        under = _under(key, child)
        result[shown] = MARK if under and type(child) in (int, float) else _walk(child, clean, secret or under)
    return result


def for_record(value: Any) -> Any:
    return _project(value, (), (), False)


def for_reader(value: Any, names: Collection[str] | None) -> Any:
    return _project(value, names, (), False)


def for_outside(value: Any, names: Collection[str] | None, roots: Collection[str] | None) -> Any:
    return _project(value, names, roots, True)
