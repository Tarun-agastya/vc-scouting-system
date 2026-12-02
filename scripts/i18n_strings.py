"""
The dashboard's words, and which have no German yet (Dec 2026).

The dashboard is written in English; ui/static/js/i18n.js translates what the
page shows using ui/static/js/i18n/de.js (English text -> German). This lists
the English it finds in the dashboard's code that the German list lacks:

    python3 scripts/i18n_strings.py            # what is missing
    python3 scripts/i18n_strings.py --all      # every string found, as JSON

It reads text between tags, title/placeholder/aria-label attributes, and
string literals that read like words. ${...} becomes a {name} placeholder,
the same way de.js writes them. It over-collects on purpose (some literals
are not shown to anyone); a missing one only means that text stays English.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "ui" / "static"
DE = ROOT / "js" / "i18n" / "de.js"

_INTERP = re.compile(r"\$\{((?:[^{}]|\{[^{}]*\})*)\}")
_WORD = re.compile(r"[A-Za-z]{2,}")
_SKIP_LITERAL = re.compile(r"^(?:[#./]|https?:|mailto:|data-|aria-|[a-z0-9_.:-]+$|[a-z]+(?:[A-Z][a-z0-9]*)+$)")


def _name(expr, used):
    ids = re.findall(r"[A-Za-z_]\w*", expr)
    ids = [i for i in ids if i not in {"esc", "fmt", "num", "date", "dateTime", "state", "p", "r", "x", "s",
                                       "String", "Number", "Math", "length", "toLocaleString", "join", "map"}]
    base = ids[-1] if ids else "x"
    name, i = base, 2
    while name in used:
        name, i = f"{base}{i}", i + 1
    used.add(name)
    return "{" + name + "}"


def normalise(text):
    used = set()
    text = _INTERP.sub(lambda m: _name(m.group(1), used), text)
    return " ".join(text.split())


def _keep(t):
    if not _WORD.search(t) or len(t) > 600:
        return False
    if "=>" in t or "function" in t or t.startswith("{") and t.endswith("}") and " " not in t:
        return False
    return True


def collect():
    found = {}
    files = sorted(ROOT.glob("js/**/*.js")) + sorted(ROOT.glob("*.html"))
    for f in files:
        if f.parent.name == "i18n":
            continue
        src = f.read_text()
        rel = str(f.relative_to(ROOT))
        for m in re.finditer(r">([^<>`]*)<", src):
            t = normalise(m.group(1))
            if _keep(t) and not t.startswith(("/*", "//")):
                found.setdefault(t, rel)
        for m in re.finditer(r'\b(?:title|placeholder|aria-label|alt)="([^"]+)"', src):
            t = normalise(m.group(1))
            if _keep(t):
                found.setdefault(t, rel)
        if f.suffix == ".js":
            for m in re.finditer(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`((?:[^`\\]|\\.)*)`', src):
                raw = next(g for g in m.groups() if g is not None)
                if "<" in raw or "\n" in raw.strip() and "`" in m.group(0)[:1] and len(raw) > 300:
                    continue
                t = normalise(raw)
                if not _keep(t) or _SKIP_LITERAL.match(t):
                    continue
                if " " not in t and not t[:1].isupper():
                    continue
                found.setdefault(t, rel)
    return found


def german():
    text = DE.read_text()
    body = text[text.index("export default") + len("export default"): text.rindex("}") + 1]
    return json.loads(body)


if __name__ == "__main__":
    strings = collect()
    if "--all" in sys.argv:
        json.dump(strings, sys.stdout, indent=1, ensure_ascii=False)
        sys.exit(0)
    have = german() if DE.exists() else {}
    missing = [(f, t) for t, f in strings.items() if t not in have]
    for f, t in sorted(missing):
        print(f"{f}\t{t}")
    print(f"\n{len(missing)} of {len(strings)} have no German", file=sys.stderr)
