"""
Export a GT Hub one-pager to an EDITABLE PowerPoint slide (.pptx).

Same YAML source as render.py — this is just the other output format. Use it when
the page needs to be changed by hand or dropped into the Matchmaking deck:

  * every text block is a real text box  -> click and type
  * every image is a real picture        -> right-click > Change Picture
  * the slide is 16:9                    -> paste straight into the deck

Nothing here is a flattened image. Opens in PowerPoint, Keynote, LibreOffice and
Google Slides.

Usage:
    python3 templates/one_pager/export_pptx.py templates/one_pager/data/ligaro.de.yaml
    python3 templates/one_pager/export_pptx.py templates/one_pager/data/*.yaml --out-dir ~/Desktop
    python3 templates/one_pager/export_pptx.py data/*.yaml --combine deck.pptx   # all pages, one file

Requires: pip3 install python-pptx pillow
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand  # noqa: E402
import i18n  # noqa: E402
from render import note_text, split_marks, strip_marks, validate  # noqa: E402  — single source of truth

# Geometry comes from brand.py in CSS pixels (the HTML page is 1280 x 720);
# a 13.333 x 7.5 in slide is exactly that at 96 px/in, so px / 96 = inches and
# this slide is the HTML preview's layout by construction.
SLIDE_W, SLIDE_H = brand.PAGE_W / 96, brand.PAGE_H / 96


def _in(px: float):
    return Inches(px / 96)


def _pt(px: float) -> float:
    return px * 0.75


def _rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color.lstrip("#").upper())


BLACK, WHITE = _rgb("#000000"), _rgb("#FFFFFF")
PURPLE, BORDER, PAGE_BG, LIME = (_rgb(c) for c in (brand.TEMPLATE_PURPLE, brand.BOX_BORDER, brand.PAGE_BG, "#DEF166"))
LOGO_BORDER, LOGO_EMPTY, CARD_BORDER = (_rgb(c) for c in (brand.LOGO_BORDER, brand.LOGO_EMPTY, brand.CARD_BORDER))
# Fonts are referenced by name, not embedded (python-pptx can't embed fonts).
# Work Sans is free: install it from templates/one_pager/assets/fonts/ on any
# machine that edits these files, or PowerPoint substitutes a similar sans.
BODY_FONT = brand.BODY_FONT_NAME
HEADLINE_FONT = brand.HEADLINE_FONT_NAME


def _txbox(slide, x, y, w, h):
    """Position and size in CSS px (see brand.py)."""
    tb = slide.shapes.add_textbox(_in(x), _in(y), _in(w), _in(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    return tb, tf


def _run(p, text, *, px, bold=False, italic=False, underline=False, color=BLACK, font=None):
    r = p.add_run()
    r.text = text
    r.font.size = Pt(_pt(px))
    r.font.bold = bold
    r.font.italic = italic
    r.font.underline = underline
    r.font.color.rgb = color
    r.font.name = font or BODY_FONT
    # Tell the viewer this is a SANS-SERIF face (pitchFamily 34 = variable
    # pitch, "swiss" family). Without the hint, a machine lacking Work Sans
    # substitutes Times — measured with macOS Quick Look.
    from pptx.oxml.ns import qn
    latin = r.font._rPr.find(qn("a:latin"))
    if latin is not None:
        latin.set("pitchFamily", "34")
        latin.set("charset", "0")
    return r


def _rect(slide, x, y, w, h, *, fill=None, line=None, line_px=None, dash=None):
    """A SQUARE-cornered rectangle — the template has no rounded corners."""
    s = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, _in(x), _in(y), _in(w), _in(h))
    s.shadow.inherit = False
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(_pt(line_px or brand.BORDER_PX))
        if dash is not None:
            s.line.dash_style = dash
    return s


def _fit_cover(src: Path, box_w: float, box_h: float, tmp_dir: Path) -> Path:
    """Centre-crop `src` to the box aspect ratio so the picture fills its box,
    matching the HTML's object-fit: cover. The original is never modified."""
    from PIL import Image

    im = Image.open(src)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    else:
        im = im.convert("RGB")

    target = box_w / box_h
    w, h = im.size
    if w / h > target:                       # too wide -> trim the sides
        new_w = int(h * target)
        im = im.crop(((w - new_w) // 2, 0, (w - new_w) // 2 + new_w, h))
    else:                                    # too tall -> trim top/bottom
        new_h = int(w / target)
        im = im.crop((0, (h - new_h) // 2, w, (h - new_h) // 2 + new_h))

    tmp_dir.mkdir(parents=True, exist_ok=True)
    out = tmp_dir / f"{src.stem}_fit.jpg"
    im.save(out, "JPEG", quality=88, optimize=True)
    return out


def _visual(slide, slot: dict, key: str, label: str, lang: str, base_dir: Path, tmp_dir: Path,
            y: float, box_px: float):
    """One of the two boxes: the chosen picture (cropped to cover) in an olive
    frame, or the purple placeholder with the template's own two lines."""
    B = brand
    x, w, h = B.BOX_X, B.BOX_W, B.BOX_H
    image = slot.get("image")
    if image:
        src = (base_dir / str(image)).resolve()
        if src.exists():
            pic = _fit_cover(src, w, h, tmp_dir)
            slide.shapes.add_picture(str(pic), _in(x), _in(y), _in(w), _in(h))
            _rect(slide, x, y, w, h, fill=None, line=BORDER)
            return
        print(f"      ! image not found, using placeholder: {src}")

    _rect(slide, x, y, w, h, fill=PURPLE, line=BORDER)
    tb, tf = _txbox(slide, x + 30, y, w - 60, h)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    _run(p, str(slot.get("label") or label), px=box_px, color=WHITE)
    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    _run(p2, i18n.visual_hints(lang).get(key, ""), px=box_px, color=WHITE)


def build_slide(prs: Presentation, data: dict, base_dir: Path, tmp_dir: Path, draft: bool = False) -> None:
    """
    The same page as render.py, in the GT Hub ONE-PAGER TEMPLATE: header and
    rule, purple claim, white card in a dashed frame (name, Ort /
    Gründungsjahr / Teamgröße, website link, logo in the corner, six
    sections), two purple boxes, the optional internal note. Every text block
    is a real, editable text box; every image a real picture.
    """
    from PIL import Image

    B = brand
    slide = prs.slides.add_slide(prs.slide_layouts[6])          # blank layout
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = PAGE_BG

    lang = i18n.lang_of(data)
    L = i18n.labels(lang)
    meta = data.get("meta") or {}
    name = str(data.get("name") or "")

    # ── header + rule ─────────────────────────────────────────────────────────
    tb, tf = _txbox(slide, B.HDR_X0, B.HDR_TEXT_Y, 200, 14)
    _run(tf.paragraphs[0], "GT Hub", px=B.HDR_FONT_PX, bold=True)
    tb, tf = _txbox(slide, B.HDR_X1 - 400, B.HDR_TEXT_Y, 400, 14)
    tf.paragraphs[0].alignment = PP_ALIGN.RIGHT
    label = str(meta.get("page_label") or L["page_label"])
    num = str(meta.get("page_number") or "")
    _run(tf.paragraphs[0], f"{label}      {num}".rstrip(), px=B.HDR_FONT_PX, bold=True)
    # A real line shape: a 1px-tall rectangle is dropped by some viewers.
    rule = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, _in(B.HDR_X0), _in(B.HDR_RULE_Y + 0.5),
                                      _in(B.HDR_X1), _in(B.HDR_RULE_Y + 0.5))
    rule.line.color.rgb = BLACK
    rule.line.width = Pt(_pt(1))

    # ── claim: one line, bottom-aligned so every size shares a baseline ──────────
    claim = str(data.get("claim") or "")
    tb, tf = _txbox(slide, B.CLAIM_X, B.CLAIM_TOP, B.CLAIM_W, 56)
    tf.vertical_anchor = MSO_ANCHOR.BOTTOM
    tf.word_wrap = False
    _run(tf.paragraphs[0], claim, px=B.fit_claim(claim), color=PURPLE, font=HEADLINE_FONT)

    # ── the white card ────────────────────────────────────────────────────────
    _rect(slide, B.CARD_X, B.CARD_Y, B.CARD_W, B.CARD_H, fill=WHITE, line=CARD_BORDER,
          line_px=B.CARD_BORDER_PX, dash=MSO_LINE_DASH_STYLE.ROUND_DOT)   # 'sysDot', 1:1 like the template
    cx, cy = B.CARD_X + B.CARD_PAD, B.CARD_Y + B.CARD_PAD - 1
    website = data.get("website")
    if i18n.is_unknown(website):          # "k. A." is not a link
        website = None
    metaline = i18n.keep_unknown_together(
        f"{L['location']}: {data.get('location') or L['unknown']} / "
        f"{L['founded']}: {data.get('founded') or L['unknown']} / "
        f"{L['team']}: {data.get('team_size') or L['unknown']}")

    tb, tf = _txbox(slide, cx, cy, B.ID_TEXT_W, 90)
    _run(tf.paragraphs[0], name, px=B.NAME_PX, bold=True)
    p = tf.add_paragraph()
    p.space_before = Pt(2)
    _run(p, metaline, px=B.META_PX, italic=True)
    if website:
        p = tf.add_paragraph()
        p.space_before = Pt(4)
        r = _run(p, B.display_url(website), px=B.WEB_PX, underline=True)
        r.hyperlink.address = B.href(website)

    # logo: top-right corner of the card
    lx, ly = B.CARD_X + B.CARD_W - B.LOGO_W, B.CARD_Y
    logo = data.get("logo")
    lp = (base_dir / str(logo)).resolve() if logo else None
    if lp is not None and lp.exists():
        _rect(slide, lx, ly, B.LOGO_W, B.LOGO_H, fill=WHITE, line=LOGO_BORDER)
        iw, ih = Image.open(lp).size
        inner_w, inner_h = B.LOGO_W - 16, B.LOGO_H - 16
        k = min(inner_w / iw, inner_h / ih)
        w, h = iw * k, ih * k
        slide.shapes.add_picture(str(lp), _in(lx + (B.LOGO_W - w) / 2), _in(ly + (B.LOGO_H - h) / 2),
                                 _in(w), _in(h))
    else:
        if lp is not None:
            print(f"      ! logo not found: {lp}")
        _rect(slide, lx, ly, B.LOGO_W, B.LOGO_H, fill=LOGO_EMPTY, line=LOGO_BORDER)
        tb, tf = _txbox(slide, lx + 6, ly, B.LOGO_W - 12, B.LOGO_H)
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER
        _run(tf.paragraphs[0], name, px=18, bold=True, color=WHITE)

    # ── the six sections ────────────────────────────────────────────────────────
    # One text box on purpose: edited text reflows instead of overflowing a
    # fixed frame. The size is measured (brand.fit_sections) with extra safety
    # for machines that substitute another font for Work Sans.
    sections = data.get("sections") or {}
    marked = [(heading, " ".join(str(sections.get(key) or "").split())) for key, heading in i18n.sections(lang)]
    items = [(h, strip_marks(t)) for h, t in marked]
    top = B.sections_top(name, metaline, bool(website))
    px = B.fit_sections(items, top=top, safety=0.92)
    tb, tf = _txbox(slide, B.CARD_X + B.CARD_PAD, B.CARD_Y + top, B.SECTIONS_W, B.sections_avail(top))
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    for i, (heading, text) in enumerate(marked):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.line_spacing = 1.12
        if i:
            p.space_before = Pt(_pt(px * B.LINE_H))          # the template's blank line
        _run(p, heading, px=px * B.HEADING_SCALE, bold=True, underline=True)
        pb = tf.add_paragraph()
        pb.line_spacing = 1.12
        for piece, on in split_marks(text):
            r = _run(pb, piece, px=px)
            if on:      # a NEW fact: lime GT Hub highlight, as on the HTML page
                from pptx.oxml.ns import qn
                from lxml import etree
                rpr = r.font._rPr
                hl = etree.Element(qn("a:highlight"))
                etree.SubElement(hl, qn("a:srgbClr")).set("val", "D7F159")
                # Schema order: highlight comes after the fill, before latin/ea/cs.
                later = [c for c in rpr if c.tag in {qn(t) for t in ("a:uLnTx", "a:uLn", "a:uFillTx",
                         "a:uFill", "a:latin", "a:ea", "a:cs", "a:sym", "a:hlinkClick")}]
                if later:
                    later[0].addprevious(hl)
                else:
                    rpr.append(hl)

    # ── the two boxes ─────────────────────────────────────────────────────────
    visuals = data.get("visuals") or {}
    lines = [str(lbl) for _, lbl in i18n.visuals(lang)] + list(i18n.visual_hints(lang).values())
    box_px = B.box_label_px(lines)
    for (key, lbl), y in zip(i18n.visuals(lang), (B.BOX1_Y, B.BOX2_Y)):
        _visual(slide, visuals.get(key) or {}, key, lbl, lang, base_dir, tmp_dir, y, box_px)

    note = note_text(data, lang)
    if note:
        tb, tf = _txbox(slide, B.NOTE_X, B.NOTE_Y, B.NOTE_W, B.NOTE_PX * 1.6)
        tf.word_wrap = False
        _run(tf.paragraphs[0], note, px=B.NOTE_PX, italic=True, color=_rgb(B.NOTE_COLOR))

    if draft:
        # Same lime tab as the HTML draft (render.py .draft): unfinished pages
        # are marked as such; delete the shape once the page is approved.
        tab = _rect(slide, (B.PAGE_W - 370) / 2, 3, 370, 33, fill=_rgb("#DEF166"), line=_rgb(B.BOX_BORDER))
        tf = tab.text_frame
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        _run(p, i18n.labels(lang)["draft"], px=19)


def new_deck() -> Presentation:
    prs = Presentation()
    prs.slide_width = Inches(SLIDE_W)
    prs.slide_height = Inches(SLIDE_H)
    return prs


def main() -> int:
    ap = argparse.ArgumentParser(description="Export GT Hub one-pagers to editable .pptx")
    ap.add_argument("data", nargs="+")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--draft", action="store_true",
                    help="export even with open problems (they are printed as warnings) and stamp "
                         "an ENTWURF/DRAFT tab on the slide")
    ap.add_argument("--combine", default=None,
                    help="write every page into ONE .pptx at this path instead of one file each")
    args = ap.parse_args()

    tmp_dir = Path(".onepager_tmp")
    combined = new_deck() if args.combine else None
    code = 0

    for raw in args.data:
        path = Path(raw).resolve()
        if not path.exists():
            print(f"  ✗ {raw}: not found")
            code = 1
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        problems = validate(data, path)
        if problems and not args.draft:
            print(f"  ✗ {path.name}: {len(problems)} problem(s)")
            for p in problems:
                print(f"      - {p}")
            code = 1
            continue
        if problems:
            print(f"  ! {path.name}: exported as DRAFT with {len(problems)} open problem(s)")

        if combined is not None:
            build_slide(combined, data, path.parent, tmp_dir, draft=bool(problems))
            print(f"  ✓ {path.name} -> slide added")
        else:
            prs = new_deck()
            build_slide(prs, data, path.parent, tmp_dir, draft=bool(problems))
            out_dir = Path(args.out_dir).resolve() if args.out_dir else path.parent
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / f"{path.stem}_onepager.pptx"
            prs.save(str(out))
            print(f"  ✓ {path.name} -> {out}")

    if combined is not None:
        out = Path(args.combine).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        combined.save(str(out))
        print(f"  ✓ combined deck -> {out}")

    if tmp_dir.exists():
        for f in tmp_dir.iterdir():
            f.unlink()
        tmp_dir.rmdir()
    return code


if __name__ == "__main__":
    sys.exit(main())
