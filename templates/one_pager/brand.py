"""
GT Hub brand tokens — colors, fonts, the logo, the corner-radius rule.

Source: 241023_GTHub_Styleguide.pdf (the owner's style guide). Page references
below are to that PDF. WHY THIS FILE EXISTS: render.py (HTML) and
export_pptx.py (PowerPoint) are two renderers for the same page; without one
shared source of these constants they drift, exactly the way the visual box
split once did (export_pptx.py had a 50/50 split with a comment wrongly
claiming parity with a 40/60 reference — see its own history). Every brand
constant is defined once, here.

ISOLATION. Like every file in templates/one_pager/, this imports nothing from
the VC-scouting pipeline (FORMAT.md §7) — only stdlib.
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
FONTS_DIR = ASSETS / "fonts"

# ── Colors (style guide p.5) ──────────────────────────────────────────────────
LIME = "#D7F159"      # PANTONE 388U — the brand's signature accent
BLACK = "#000000"
PURPLE = "#7C57FC"
WHITE = "#FFFFFF"
GREY = "#BBBBBB"       # "Neutral Grey"

# Which text color is legible on which fill (style guide p.6, "Farbkontraste"):
# black and white both take lime or purple text for emphasis; lime, grey and
# purple take only black or white body text — never lime-on-purple or similar.
ON_DARK = WHITE        # body text on black or purple
ON_LIGHT = BLACK       # body text on lime, grey or white

# ── Type (style guide p.7) ─────────────────────────────────────────────────────
# Headline: PP Neue Machina. That is a paid Pangram Pangram font this repo has
# no license for, so it is never downloaded or bundled — doing so would ship
# pirated type. Drop a licensed file at HEADLINE_FONT_FILE (woff2 preferred, or
# otf/ttf) and both renderers pick it up automatically; until then the
# headline falls back to Work Sans Bold with tightened tracking, the closest
# unlicensed approximation to the guide's squared-off grotesk.
HEADLINE_FONT_FILE = FONTS_DIR / "PPNeueMachina-Regular.woff2"
HEADLINE_FONT_NAME = "PP Neue Machina" if HEADLINE_FONT_FILE.exists() else "Work Sans"
HEADLINE_IS_LICENSED = HEADLINE_FONT_FILE.exists()

# Subline / body: Work Sans (SIL Open Font License — free to bundle and
# embed), fetched once from Google Fonts and checked into assets/fonts/.
BODY_FONT_NAME = "Work Sans"
WORK_SANS = {
    400: FONTS_DIR / "WorkSans-Regular.ttf",
    600: FONTS_DIR / "WorkSans-SemiBold.ttf",
    700: FONTS_DIR / "WorkSans-Bold.ttf",
}

# ── The logo (style guide p.3-4) ────────────────────────────────────────────────
# Extracted as real vector paths from the style guide PDF itself (page 1's
# cover, which draws the exact "Hauptlogo" — icon + wordmark — as filled
# bezier paths, not a raster image) — a pixel-accurate reproduction, not a
# redrawing. See scripts/extract_gt_hub_logo.py for how these were pulled.
LOGO_SVG = ASSETS / "gt_hub_logo.svg"      # icon + "GT Hub" wordmark (Hauptlogo)
MARK_SVG = ASSETS / "gt_hub_mark.svg"      # icon only (Bildmarke), no wordmark
LOGO_PNG = ASSETS / "gt_hub_logo.png"      # same, rasterized (for PowerPoint)
MARK_PNG = ASSETS / "gt_hub_mark.png"
# The logo's natural aspect ratio (height / width) — both SVGs share this
# box (style guide p.3's "a x a" construction), so one ratio covers either.
LOGO_ASPECT = 667.0 / 605.19


def logo_svg_markup() -> str:
    """The lockup's inline <svg>...</svg> markup, for embedding directly in HTML
    (crisp at any size, no raster artifacts — unlike a <img> of the PNG)."""
    return LOGO_SVG.read_text(encoding="utf-8")


# ── The rounded-rectangle rule (style guide p.9) ────────────────────────────────
# Kept for other GT Hub materials. The one-pager template uses SQUARE corners.
# "Eckenradius = kurze Formatseite / 24" — every rounded container's corner
# radius is a fixed fraction of its OWN shorter side, not a flat pixel value,
# so a small card and a full-page block read as the same brand shape at any
# size. Verified against the guide's own worked example: a 1080x1920 asset
# with a 45px radius -> 1080/45 = 24.
CORNER_DIVISOR = 24


def corner_radius(short_side: float) -> float:
    return short_side / CORNER_DIVISOR


# ── Page geometry, shared by render.py and export_pptx.py ───────────────────────
# THE GT HUB ONE-PAGER TEMPLATE (supplied by the owner, 14 Oct 2026; it
# replaces the layout first built from the style guide alone). Every number
# below was MEASURED from the template image (1357 x 762) and scaled to our
# 1280 x 720 page (x 0.9433) — not eyeballed.
#
#
# Revised 11 Nov 2026 from the owner's updated template (screenshot 1640 x 945,
# slide 1632 x 918, x 0.7843): a dashed frame round the card, a shorter card
# and boxes to make room for the "Interner Hinweis" line underneath, boxes as
# wide as the card, a navy-framed grey logo box, a darker green box border.
#
# One 16:9 page in CSS pixels. export_pptx.py divides by 96 to get inches, so
# the HTML preview and the PowerPoint are the same layout by construction.
PAGE_W, PAGE_H = 1280, 720
PAGE_BG = "#F5F5F5"
TEMPLATE_PURPLE = "#7258F8"     # the template's purple (boxes and claim)
BOX_BORDER = "#315A22"          # dark green, 2px round the purple boxes
BORDER_PX = 2
LOGO_BORDER = "#172C51"         # navy frame of the logo box
LOGO_EMPTY = "#A5A5A5"          # the template's grey logo placeholder

# Header: "GT Hub" left, "Matchmaking-Startups  <n>" right, a 1px rule under both.
HDR_X0, HDR_X1 = 37, 1241
HDR_TEXT_Y = 17                  # top of the 10.5px header text
HDR_RULE_Y = 36
HDR_FONT_PX = 10.5

# Claim: one line of large regular type in the template purple.
CLAIM_X, CLAIM_TOP = 37, 44
CLAIM_MAX_PX, CLAIM_MIN_PX = 46, 26       # 46 = the template's size
CLAIM_W = HDR_X1 - CLAIM_X

# Left white card, square corners, a grey dashed frame.
CARD_X, CARD_Y, CARD_W, CARD_H = 29, 109, 608, 583
CARD_PAD = 10
CARD_BORDER, CARD_BORDER_PX = "#9F9F9F", 1.5
NAME_PX, META_PX, WEB_PX = 24, 16, 12.5
LOGO_W, LOGO_H = 110, 90                   # top-right of the card, flush with its corner
ID_GAP = 14                                # between the name block and the first section

# Right column: two equal purple boxes with a dark green border.
BOX_X, BOX_W = 648, 608
BOX1_Y, BOX_H = 109, 281
BOX2_Y = 403
BOX_LABEL_PX = 23

# Optional "Interner Hinweis: …" line under the card (small, italic, grey).
NOTE_X, NOTE_Y, NOTE_W = 35, 698, 1200
NOTE_PX, NOTE_COLOR = 9, "#707070"

# Sections: heading (bold, underlined) + paragraph, one blank line between.
BODY_MAX_PX, BODY_MIN_PX = 16, 10.0      # 16 = the template's size
LINE_H = 1.33
# Section headings ("Lösung", "Mehrwerte & Leistungen" …) relative to the body
# text. Was 1.0 (same size, bold + underlined) — too small to scan (owner,
# 27 Oct 2026). Fitting counts the larger heading lines, so a long page
# shrinks its type a little more instead of overflowing.
HEADING_SCALE = 1.25
SECTIONS_W = CARD_W - 2 * CARD_PAD - 2 * CARD_BORDER_PX
ID_TEXT_W = CARD_W - 2 * CARD_PAD - LOGO_W - 8   # name / meta / website sit left of the logo box


def _measure(weight: int):
    from PIL import ImageFont
    return ImageFont.truetype(str(WORK_SANS[weight]), 100)


def text_width(text: str, px: float, weight: int = 400) -> float:
    """Rendered width of `text` in Work Sans at `px` (measured with the real font)."""
    return _measure(weight).getlength(text) * px / 100.0


def wrapped_lines(text: str, px: float, width: float, weight: int = 400) -> int:
    """How many lines `text` takes when word-wrapped to `width` at `px`."""
    f = _measure(weight)
    space = f.getlength(" ")
    lines, cur = 1, 0.0
    for word in str(text).split():
        w = f.getlength(word)
        if cur and cur + space + w > width * 100.0 / px:
            lines, cur = lines + 1, w
        else:
            cur = cur + (space if cur else 0.0) + w
    return lines


def fit_claim(text: str) -> float:
    """Largest claim size (<= the template's 46px) that keeps it on one line."""
    t = str(text or "")
    if not t:
        return CLAIM_MAX_PX
    size = CLAIM_MAX_PX
    while size > CLAIM_MIN_PX and text_width(t, size) > CLAIM_W * 0.985:
        size -= 0.5
    return size


def box_label_px(lines) -> float:
    """One size for both purple boxes' titles: the largest (<= 23px) at which
    the longest line, hint included, stays on one line (the template's does)."""
    px = BOX_LABEL_PX
    while px > 14 and max(text_width(t, px) for t in lines) > (BOX_W - 2 * BORDER_PX - 2 * 28) * 0.99:
        px -= 0.5
    return px


def id_block_height(name: str, meta: str, has_website: bool) -> float:
    """Height of the name + meta (+ website) block. A long meta line wraps
    (LIGARO's "2023 (Forschungsstart)") and the sections must start below it."""
    meta_lines = wrapped_lines(meta, META_PX, ID_TEXT_W * 0.96)
    h = NAME_PX * 1.15 + 3 + meta_lines * META_PX * 1.25
    if has_website:
        h += 5 + WEB_PX * 1.3
    return h


def sections_top(name: str, meta: str, has_website: bool) -> float:
    """Where (inside the card) the first section starts: below the name block,
    and never above the bottom of the logo box (the template's gap)."""
    return max(id_block_height(name, meta, has_website) + CARD_PAD, LOGO_H + 10) + ID_GAP - 4


def sections_overflow(items, *, top: float = 100.0, safety: float = 0.97) -> bool:
    """True when the text does NOT fit the card even at the smallest size — the
    card would clip it, so the page must not be exported until it is shortened."""
    width = SECTIONS_W * safety
    return _sections_height(items, BODY_MIN_PX, width) > sections_avail(top)


def sections_avail(top: float) -> float:
    """Height left for the sections inside the card's frame, below `top`."""
    return CARD_H - top - CARD_PAD - 2 * CARD_BORDER_PX


def _sections_height(items, size: float, width: float) -> float:
    """Height of the sections at body size `size`: per section one heading line
    (HEADING_SCALE larger) plus its wrapped body lines, and one blank body line
    between sections — the same spacing render.py and export_pptx.py draw."""
    body_lines = sum(wrapped_lines(t, size, width) for _, t in items) + max(len(items) - 1, 0)
    return (body_lines + len(items) * HEADING_SCALE) * LINE_H * size


def fit_sections(items, *, top: float = 100.0, safety: float = 0.97) -> float:
    """
    Largest body size (<= the template's 16px, >= BODY_MIN_PX) at which every
    (heading, text) in `items` fits the card. The template shows ~3 short lines
    per section; real one-pagers carry 30-50 words, so the type shrinks to fit
    — measured with the real font, so HTML and PowerPoint agree. `safety`
    narrows the usable width a little because renderers wrap slightly
    differently.
    """
    width = SECTIONS_W * safety
    avail = sections_avail(top)
    size = BODY_MAX_PX
    while size > BODY_MIN_PX:
        if _sections_height(items, size, width) <= avail:
            return size
        size -= 0.25
    return BODY_MIN_PX


def display_url(url: str) -> str:
    """'https://www.ligaro.org/' -> 'ligaro.org' for printing on the page."""
    u = str(url or "").strip()
    for prefix in ("https://", "http://"):
        if u.lower().startswith(prefix):
            u = u[len(prefix):]
    if u.lower().startswith("www."):
        u = u[4:]
    return u.rstrip("/")


def href(url: str) -> str:
    u = str(url or "").strip()
    return u if "://" in u else f"https://{u}"
