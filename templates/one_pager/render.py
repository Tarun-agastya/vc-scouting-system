"""
Render a GT Hub startup one-pager from a YAML data file.

The format spec lives in templates/one_pager/FORMAT.md and the data contract in
templates/one_pager/schema.yaml. This script is the executable half: data in,
finished 16:9 page out. Adding a startup means writing one YAML file.

Output is a self-contained HTML file sized to a 16:9 slide. Open it and use the
browser's "Print -> Save as PDF" (margins: none, background graphics: on) to get
a PDF, or screenshot it to drop into the deck.

Validation is deliberately strict: a missing required field aborts with a clear
message rather than emitting a half-filled page. A one-pager is outward-facing —
a silently incomplete one is worse than none, the same reasoning behind the
pipeline's staged-review model.

Usage:
    python3 templates/one_pager/render.py templates/one_pager/data/ligaro.de.yaml
    python3 templates/one_pager/render.py templates/one_pager/data/*.yaml --out-dir /tmp/onepagers
    python3 templates/one_pager/render.py data/hula_earth.de.yaml --check   # validate only
"""
from __future__ import annotations

import argparse
import base64
import html
import re
import mimetypes
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand  # noqa: E402
import i18n  # noqa: E402

# The six sections, in their fixed order. Order is the reading argument: what
# it is -> what it's worth -> why not a competitor -> who buys it -> how it
# earns -> who is behind it. Never reorder or extend. The headings come from
# i18n by the file's `lang:` — the page is either all English or all German.

REQUIRED_TOP = ["claim", "name", "location", "founded", "team_size"]


def has_figure(text: str) -> bool:
    """A real number, not the subscript in "CO₂" ('₂'.isdigit() is True)."""
    return any(c in "0123456789" for c in str(text or "").replace("CO2", "CO₂"))


def note_text(data: dict, lang: str) -> str:
    """The optional internal note, with the template's "Interner Hinweis:" label."""
    note = " ".join(str(data.get("internal_note") or "").split())
    if not note:
        return ""
    label = i18n.labels(lang)["internal_note"]
    return note if note.lower().startswith(label.lower()) else f"{label}: {note}"


def validate(data: dict, path: Path) -> list:
    """Return a list of problems. Empty list means the file is renderable."""
    problems = []
    lang = str(data.get("lang") or i18n.LEGACY_LANG).lower()
    if lang not in i18n.LANGS:
        problems.append(f"lang is {lang!r}, must be one of {', '.join(i18n.LANGS)}")
        lang = i18n.LEGACY_LANG

    for field in REQUIRED_TOP:
        if not str(data.get(field) or "").strip():
            problems.append(f"missing required field: {field}")

    claim = str(data.get("claim") or "")
    if claim.endswith("."):
        problems.append("claim ends with a period — it must be a noun phrase, not a sentence")
    if len(claim) > 70:
        problems.append(f"claim is {len(claim)} chars, spec says <= 70 (it must fit one line)")

    sections = data.get("sections") or {}
    for key, heading in i18n.sections(lang):
        if not str(sections.get(key) or "").strip():
            problems.append(f"missing required section: {key} ({heading})")

    # Section 2 without a digit has failed its job — see FORMAT.md rule 2.
    mehrwerte = str(sections.get("mehrwerte") or "")
    if mehrwerte and not has_figure(mehrwerte):
        problems.append(f"'{i18n.labels(lang)['sections']['mehrwerte']}' contains no number — spec requires a concrete figure")

    # The card clips what does not fit. Refuse rather than print a page with
    # cut-off text (outward-facing): shorten the sections.
    if not any("missing required section" in p for p in problems):
        L = i18n.labels(lang)
        meta_plain = " / ".join([f"{L['location']}: {data.get('location') or L['unknown']}",
                                 f"{L['founded']}: {data.get('founded') or L['unknown']}",
                                 f"{L['team']}: {data.get('team_size') or L['unknown']}"])
        items = [(h, strip_marks(" ".join(str(sections.get(k) or "").split()))) for k, h in i18n.sections(lang)]
        has_web = bool(data.get("website")) and not i18n.is_unknown(data.get("website"))
        if brand.sections_overflow(items, top=brand.sections_top(str(data.get("name") or ""), meta_plain, has_web)):
            problems.append("the sections are too long for the template's card even at the smallest "
                            f"type size ({brand.BODY_MIN_PX:g}px) — text would be cut off; shorten them")

    # F6 export gate: when sources disagreed on a fact, a person must have
    # checked it (setfact.py --confirm / "Facts checked" in the dashboard) or
    # settled each value. A conflict nobody looked at is how Bliro's "6" shipped.
    facts_ = data.get("facts") or {}
    unsettled = [f for f, v in facts_.items() if isinstance(v, dict) and v.get("conflict")]
    if unsettled and not (data.get("review") or {}).get("facts_confirmed"):
        problems.append(f"sources disagreed on {', '.join(unsettled)} — check the facts and confirm "
                        f"them ('Facts checked'), or settle each value, before export")

    visuals = data.get("visuals") or {}
    for key, _label in i18n.visuals(lang):
        slot = visuals.get(key) or {}
        if not isinstance(slot, dict) or not (slot.get("image") or slot.get("placeholder")):
            problems.append(f"visual slot '{key}' needs either an `image:` or a `placeholder:`")

    return problems


def _para(text: str) -> str:
    """YAML folded blocks arrive with hard newlines; collapse to flowing text."""
    return html.escape(" ".join(str(text).split()))


# "==text==" in a section marks a fact as NEW (e.g. found when a page was
# redone): shown on a lime GT Hub field. Measured and validated without marks.
_MARK = re.compile(r"==(.+?)==")


def strip_marks(text: str) -> str:
    return _MARK.sub(r"\1", str(text))


def split_marks(text: str) -> list:
    """[(piece, is_marked), ...] in reading order."""
    out, pos = [], 0
    for m in _MARK.finditer(str(text)):
        if m.start() > pos:
            out.append((text[pos:m.start()], False))
        out.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], False))
    return out


def _marked(text: str) -> str:
    return "".join(f'<mark class="new">{html.escape(t)}</mark>' if on else html.escape(t)
                   for t, on in split_marks(text))


def _img_src(image: str, base_dir: Path, embed: bool) -> str:
    """Resolve an image reference to something a browser can load.

    With embed=True the bytes are inlined as a data: URI, which is what makes a
    rendered page a single self-contained file — survives being emailed, moved,
    or published somewhere that blocks external requests. Remote URLs are passed
    through untouched.
    """
    raw = str(image)
    if raw.startswith(("http://", "https://", "data:")):
        return raw
    resolved = (base_dir / raw).resolve()
    if not embed:
        return os.path.relpath(resolved, base_dir)
    if not resolved.exists():
        raise FileNotFoundError(f"image not found: {resolved}")
    mime = mimetypes.guess_type(resolved.name)[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(resolved.read_bytes()).decode("ascii")


def _font_src(path: Path, base_dir: Path, embed: bool) -> str:
    if not embed:
        return os.path.relpath(path, base_dir)
    mime = "font/woff2" if path.suffix == ".woff2" else "font/otf" if path.suffix == ".otf" else "font/ttf"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _font_faces(base_dir: Path, embed: bool) -> str:
    """Work Sans (bundled, OFL) always; PP Neue Machina only if a licensed file
    has been dropped in (see brand.py). A missing file just falls back to the
    next font in the stack — never an error."""
    fmt = {".ttf": "truetype", ".otf": "opentype", ".woff2": "woff2"}
    faces = []
    for weight, path in brand.WORK_SANS.items():
        if path.exists():
            faces.append(
                f"@font-face {{ font-family: 'Work Sans'; font-weight: {weight}; font-style: normal; "
                f"src: url('{_font_src(path, base_dir, embed)}') format('{fmt[path.suffix]}'); }}")
    if brand.HEADLINE_IS_LICENSED:
        p = brand.HEADLINE_FONT_FILE
        faces.append(
            f"@font-face {{ font-family: 'PP Neue Machina'; font-weight: 400; "
            f"src: url('{_font_src(p, base_dir, embed)}') format('{fmt.get(p.suffix, 'woff2')}'); }}")
    return "\n  ".join(faces)


def _visual_box(slot: dict, key: str, label: str, lang: str, base_dir: Path, top: int, embed: bool) -> str:
    """One of the template's two boxes. A picture fills it (cropped to cover);
    without one it is the purple placeholder with the template's own wording."""
    B = brand
    pos = f"left:{B.BOX_X}px;top:{top}px;width:{B.BOX_W}px;height:{B.BOX_H}px"
    label = html.escape(str(slot.get("label") or label))
    image = slot.get("image")
    if image:
        src = _img_src(image, base_dir, embed)
        return (f'<figure class="vbox vbox--img" style="{pos}">'
                f'<img src="{html.escape(src)}" alt="{label}"></figure>')
    hint = html.escape(i18n.visual_hints(lang).get(key, ""))
    return (f'<figure class="vbox vbox--ph" style="{pos}">'
            f'<span>{label}</span><span>{hint}</span></figure>')


def render(data: dict, base_dir: Path, *, embed: bool = False, draft_mark: bool = False) -> str:
    """
    One GT Hub one-pager as a self-contained 16:9 HTML page, in the GT Hub
    ONE-PAGER TEMPLATE (brand.py has every measurement):
      * header: "GT Hub", the page label and number, a rule underneath;
      * the claim, one line of large purple type;
      * a white card in a dashed frame: startup name, "Ort / Gründungsjahr /
        Teamgröße", website, the logo in the top-right corner, the six sections;
      * two equal purple boxes (pictures once chosen);
      * optionally, an "Interner Hinweis: …" line under the card.
    The body type shrinks from the template's 16px until the six sections fit
    the card (brand.fit_sections, measured with the real font).
    """
    B = brand
    lang = i18n.lang_of(data)
    L = i18n.labels(lang)
    meta = data.get("meta") or {}
    page_label = html.escape(str(meta.get("page_label") or L["page_label"]))
    page_number = html.escape(str(meta.get("page_number") or ""))

    raw_name = str(data.get("name") or "")
    name = html.escape(raw_name)
    claim_text = str(data.get("claim") or "")
    claim = html.escape(claim_text)
    metaline = i18n.keep_unknown_together(" / ".join([
        f"{L['location']}: {html.escape(str(data.get('location') or L['unknown']))}",
        f"{L['founded']}: {html.escape(str(data.get('founded') or L['unknown']))}",
        f"{L['team']}: {html.escape(str(data.get('team_size') or L['unknown']))}",
    ]))
    website = data.get("website")
    if i18n.is_unknown(website):          # "k. A." is not a link
        website = None
    website_html = (
        # target=_blank: in the dashboard the page sits in an iframe, and most
        # company sites refuse to be framed (X-Frame-Options / frame-ancestors)
        # — the link must open the site in its own tab, never inside the frame.
        f'<a class="web" href="{html.escape(B.href(website))}" target="_blank" rel="noopener noreferrer">'
        f'{html.escape(B.display_url(website))}</a>'
        if website else "")

    logo = data.get("logo")
    if logo:
        logo_html = (f'<div class="logo"><img src="{html.escape(_img_src(logo, base_dir, embed))}" '
                     f'alt="{name}"></div>')
    else:
        logo_html = f'<div class="logo logo--text"><span>{name}</span></div>'

    sections = data.get("sections") or {}
    marked = [(heading, " ".join(str(sections.get(key) or "").split())) for key, heading in i18n.sections(lang)]
    items = [(h, strip_marks(t)) for h, t in marked]
    meta_plain = " / ".join([
        f"{L['location']}: {data.get('location') or L['unknown']}",
        f"{L['founded']}: {data.get('founded') or L['unknown']}",
        f"{L['team']}: {data.get('team_size') or L['unknown']}"])
    secs_top = B.sections_top(raw_name, meta_plain, bool(website))
    body_px = B.fit_sections(items, top=secs_top)
    section_html = "".join(
        f'<section class="sec"><h3>{html.escape(h)}</h3><p>{_marked(t)}</p></section>' for h, t in marked)

    # Only pages that mark new facts carry the lime (the template itself has none).
    mark_css = ("\n  .sec mark.new { background: #D7F159; color: #000; padding: 0 2px; "
                "box-decoration-break: clone; -webkit-box-decoration-break: clone; }"
                if any(on for _, t in marked for _, on in split_marks(t)) else "")

    visuals = data.get("visuals") or {}
    visual_html = "".join(
        _visual_box(visuals.get(key) or {}, key, label, lang, base_dir, top, embed)
        for (key, label), top in zip(i18n.visuals(lang), (B.BOX1_Y, B.BOX2_Y)))

    # Opt-in only: a lime tab at the top centre — where the template carries its
    # own "TEMPLATE" tab — on pages not yet approved. Our bookkeeping, never part
    # of the format; the audit trail lives in the YAML (`review`).
    status = ((data.get("review") or {}).get("status") or "").lower()
    draft_ribbon = (f'<div class="draft">{html.escape(L["draft"])}</div>'
                    if (draft_mark and status != "approved") else "")

    headline = ("'PP Neue Machina', " if B.HEADLINE_IS_LICENSED else "") + "'Work Sans', Arial, sans-serif"
    # One size for both box titles: the largest (<= 23px) at which the longest
    # line, hint included, stays on one line (the template's does).
    lines = [str(label) for _, label in i18n.visuals(lang)] + list(i18n.visual_hints(lang).values())
    box_px = B.box_label_px(lines)
    number_html = f"<span>{page_number}</span>" if page_number else ""
    note = note_text(data, lang)
    note_html = f'<p class="note">{html.escape(note)}</p>' if note else ""
    claim_px = B.fit_claim(claim_text)
    ink = "#000000"

    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<title>{name} — GT Hub One-Pager</title>
<style>
  {_font_faces(base_dir, embed)}
  @page {{ size: 338.7mm 190.5mm; margin: 0; }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; background: #CFCFCF; }}
  body {{ font-family: 'Work Sans', Arial, Helvetica, sans-serif; color: {ink}; }}
  .slide {{ position: relative; width: {B.PAGE_W}px; height: {B.PAGE_H}px; margin: 24px auto;
            background: {B.PAGE_BG}; overflow: hidden; }}
  @media print {{ html, body {{ background: #fff; }} .slide {{ margin: 0; }} }}
  .abs {{ position: absolute; }}

  .hdr {{ position: absolute; left: {B.HDR_X0}px; width: {B.HDR_X1 - B.HDR_X0}px; top: {B.HDR_TEXT_Y}px;
          display: flex; justify-content: space-between; font-size: {B.HDR_FONT_PX}px;
          font-weight: 600; line-height: 1; }}
  .hdr__r {{ display: flex; gap: 40px; }}
  .rule {{ position: absolute; left: {B.HDR_X0}px; width: {B.HDR_X1 - B.HDR_X0}px; top: {B.HDR_RULE_Y}px;
           height: 1px; background: {ink}; }}
  .claim {{ position: absolute; left: {B.CLAIM_X}px; top: {B.CLAIM_TOP}px; margin: 0; width: {B.CLAIM_W}px;
            height: 56px; display: flex; align-items: flex-end;   /* one baseline, whatever the size */
            font-family: {headline}; font-weight: 400; font-size: {claim_px}px; line-height: 1.1;
            letter-spacing: -.01em; color: {B.TEMPLATE_PURPLE}; white-space: nowrap; }}

  .card {{ position: absolute; left: {B.CARD_X}px; top: {B.CARD_Y}px; width: {B.CARD_W}px;
           height: {B.CARD_H}px; background: #fff; padding: {B.CARD_PAD - 1}px {B.CARD_PAD}px; overflow: hidden;
           border: {B.CARD_BORDER_PX}px dashed {B.CARD_BORDER}; }}
  .id {{ padding-right: {B.LOGO_W + 8}px; }}
  .id h2 {{ margin: 0; font-size: {B.NAME_PX}px; font-weight: 700; line-height: 1.15; }}
  .meta {{ margin: 3px 0 0; font-size: {B.META_PX}px; font-style: italic; line-height: 1.25; }}
  .web {{ display: inline-block; margin-top: 5px; font-size: {B.WEB_PX}px; color: {ink};
          text-decoration: underline; text-underline-offset: 2px; }}
  .logo {{ position: absolute; right: 0; top: 0; width: {B.LOGO_W}px; height: {B.LOGO_H}px;
           border: {B.BORDER_PX}px solid {B.LOGO_BORDER}; background: #fff; padding: 6px;
           display: flex; align-items: center; justify-content: center; overflow: hidden; }}
  .logo img {{ max-width: 100%; max-height: 100%; object-fit: contain; display: block; }}
  .logo--text {{ background: {B.LOGO_EMPTY}; color: #fff; text-align: center;
                 font-size: 18px; font-weight: 600; line-height: 1.15; }}
  .note {{ position: absolute; left: {B.NOTE_X}px; top: {B.NOTE_Y}px; width: {B.NOTE_W}px; margin: 0;
           font-size: {B.NOTE_PX}px; font-style: italic; line-height: 1.3; color: {B.NOTE_COLOR};
           white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .secs {{ position: absolute; left: {B.CARD_PAD}px; right: {B.CARD_PAD}px; top: {secs_top:.1f}px;
           font-size: {body_px}px; line-height: {B.LINE_H}; }}
  .sec {{ margin: 0 0 {B.LINE_H}em; }}
  .sec:last-child {{ margin-bottom: 0; }}
  .sec h3 {{ margin: 0; font-size: {B.HEADING_SCALE}em; font-weight: 700; text-decoration: underline; text-underline-offset: 2px; }}
  .sec p {{ margin: 0; }}{mark_css}

  .vbox {{ position: absolute; margin: 0; border: {B.BORDER_PX}px solid {B.BOX_BORDER}; overflow: hidden; }}
  .vbox--img img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
  .vbox--ph {{ background: {B.TEMPLATE_PURPLE}; color: #fff; display: flex; flex-direction: column;
               align-items: center; justify-content: center; text-align: center; padding: 0 28px;
               font-size: {box_px}px; line-height: 1.3; }}

  .draft {{ position: absolute; left: 50%; top: 3px; transform: translateX(-50%); width: 370px; height: 33px;
            background: #DEF166; border: {B.BORDER_PX}px solid {B.BOX_BORDER}; font-size: 19px;
            display: flex; align-items: center; justify-content: center; }}
</style></head>
<body>
<div class="slide">
  {draft_ribbon}
  <div class="hdr"><span>GT Hub</span><span class="hdr__r"><span>{page_label}</span>{number_html}</span></div>
  <div class="rule"></div>
  <h1 class="claim">{claim}</h1>
  <div class="card">
    <div class="id"><h2>{name}</h2><p class="meta">{metaline}</p>{website_html}</div>
    {logo_html}
    <div class="secs">{section_html}</div>
  </div>
  {visual_html}
  {note_html}
</div>
</body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser(description="Render a GT Hub startup one-pager from YAML.")
    ap.add_argument("data", nargs="+", help="one or more YAML data files")
    ap.add_argument("--out-dir", default=None, help="where to write HTML (default: alongside the YAML)")
    ap.add_argument("--check", action="store_true", help="validate only, write nothing")
    ap.add_argument("--embed", action="store_true",
                    help="inline images as data: URIs so the HTML is a single self-contained file")
    ap.add_argument("--allow-incomplete", action="store_true",
                    help="render even if validation fails (for previewing a draft); "
                         "implies --draft-mark. Export (export_pptx.py) still validates.")
    ap.add_argument("--draft-mark", action="store_true",
                    help="stamp a DRAFT watermark on pages whose review.status is not 'approved'")
    args = ap.parse_args()

    exit_code = 0
    for raw in args.data:
        path = Path(raw).resolve()
        if not path.exists():
            print(f"  ✗ {raw}: file not found")
            exit_code = 1
            continue

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        problems = validate(data, path)
        if problems and not (args.allow_incomplete and not args.check):
            print(f"  ✗ {path.name}: {len(problems)} problem(s)")
            for p in problems:
                print(f"      - {p}")
            exit_code = 1
            continue
        if problems:
            print(f"  ! {path.name}: rendering anyway (--allow-incomplete), {len(problems)} problem(s):")
            for p in problems:
                print(f"      - {p}")

        status = ((data.get("review") or {}).get("status") or "draft").lower()
        open_q = (data.get("review") or {}).get("open_questions") or []

        if args.check:
            print(f"  ✓ {path.name}: valid  [{status}]" + (f", {len(open_q)} open question(s)" if open_q else ""))
            continue

        out_dir = Path(args.out_dir).resolve() if args.out_dir else path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{path.stem}_onepager.html"
        try:
            page = render(data, path.parent, embed=args.embed,
                          draft_mark=args.draft_mark or args.allow_incomplete)
        except FileNotFoundError as exc:
            print(f"  ✗ {path.name}: {exc}")
            exit_code = 1
            continue
        out.write_text(page, encoding="utf-8")

        print(f"  ✓ {path.name} -> {out}  [{status}]")
        if open_q:
            print(f"      {len(open_q)} open question(s) still need a human:")
            for q in open_q:
                print(f"      - {' '.join(str(q).split())[:150]}")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
