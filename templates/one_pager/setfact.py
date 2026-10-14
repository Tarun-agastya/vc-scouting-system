"""
Phase F6 — settle a fact, or sign the facts off, WITHOUT redrafting the text.

    python3 templates/one_pager/setfact.py data/bliro --field team_size --value "ca. 30"
    python3 templates/one_pager/setfact.py data/bliro --confirm

`data/bliro` names the one-pager (both language files are updated together).

--field/--value: the value becomes YOUR INPUT (manual:), so it is printed
verbatim in both languages, beats every source, and survives regeneration —
the same as typing it into "Your input". Its fact entry is marked settled and
the open question about it is removed.

--confirm: records that a person checked the facts (review.facts_confirmed),
which is what the export gate (render.validate) asks for when sources
disagreed.

Same isolation contract as the rest of this tool: no pipeline imports.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

import i18n  # noqa: E402

FIELDS = {"team_size": "Team size", "founded": "Year founded", "location": "Location"}


def _files(base: Path):
    return [base.with_name(f"{base.name}.{lang}.yaml") for lang in i18n.LANGS
            if base.with_name(f"{base.name}.{lang}.yaml").exists()]


def _write(path: Path, data: dict) -> None:
    """Keep the file's comment header; rewrite the data below it."""
    from generate import _Dumper

    text = path.read_text(encoding="utf-8")
    header = "".join(l + "\n" for l in text.splitlines() if l.startswith("#"))
    path.write_text((header + "\n" if header else "") +
                    yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=88),
                    encoding="utf-8")


def set_fact(data: dict, field: str, value: str) -> dict:
    data.setdefault("manual", {})
    data["manual"] = {**(data.get("manual") or {}), field: value}
    data[field] = value
    f = dict((data.get("facts") or {}).get(field) or {})
    f.update({"value": value, "reason": "manual", "conflict": False,
              "source": {"kind": "manual", "url": "manual:your-input", "snippet": value}})
    data.setdefault("facts", {})[field] = f
    label = FIELDS[field]
    review = data.setdefault("review", {})
    review["open_questions"] = [q for q in (review.get("open_questions") or [])
                                if not str(q).startswith(label)]
    return data


def confirm(data: dict) -> dict:
    review = data.setdefault("review", {})
    review["facts_confirmed"] = True
    review["facts_confirmed_at"] = datetime.now().isoformat(timespec="seconds")
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("base", help="data/<slug> (without .de.yaml / .en.yaml)")
    ap.add_argument("--field", choices=sorted(FIELDS))
    ap.add_argument("--value")
    ap.add_argument("--confirm", action="store_true")
    args = ap.parse_args()

    base = Path(args.base).resolve()
    files = _files(base)
    if not files:
        print(f"✗ no one-pager at {base}.*.yaml")
        return 1
    if not args.confirm and not (args.field and (args.value or "").strip()):
        print("✗ give --field and --value, or --confirm")
        return 1
    for p in files:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if args.field:
            data = set_fact(data, args.field, args.value.strip())
        if args.confirm:
            data = confirm(data)
        _write(p, data)
        print(f"✓ Updated {p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
