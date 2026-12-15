"""
What may leave the Mac from a pitch deck, decided by the person who uploads
it (owner, 9 Dec 2026: "some pitch decks have sensitive data and some do not
— the user selects there is nothing sensitive, or says what to remove").

Everything here runs ON THIS MAC; nothing in it calls the company GPT.

  Choice      what the person answered for this deck:
                nothing sensitive, or one or more of
                  people     people's names            -> [PERSON_n]
                  figures    every number              -> [FIGURE_n]
                  companies  other companies' names    -> [COMPANY_n]  (the startup's own stays)
                  other      exact words or numbers to remove, one per line or
                             separated by commas ("12 Mio. €", "Bechtle"); matched
                             literally, ignoring case (G3, 15 Dec 2026 — no
                             local model on the server to interpret a request) -> [HIDDEN_n]
              Contact details (emails, phones, street addresses) are always
              cut, whatever the answer — a one-pager never needs them.
  Redactor    swaps the chosen parts for placeholders in everything sent,
              and puts the real values back into the answer — so the
              one-pager is complete, and the company GPT never saw them.
  screen_deck_images
              which deck pictures may be shown to the company GPT: only those
              with no text, no digits and no people (read on this Mac by
              tools/imagecheck, Apple's Vision framework), and none from a
              logo wall (a slide with many small pictures).

No answer for a deck (an old command line, a regenerate without one) means
the deck is NOT sent to the company GPT at all — the local model writes it.
Like the rest of the one-pager tool it imports nothing from HubDrive.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOOLS = Path(__file__).resolve().parent / "tools"
KINDS = ("people", "figures", "companies")
PLACEHOLDER = re.compile(r"\[?(PERSON|FIGURE|COMPANY|HIDDEN)_(\d+)\]?")
LOGO_WALL = 6                 # a slide with this many pictures or more is a logo wall

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d{2,}")
_STREET = re.compile(r"\b[A-ZÄÖÜ][\w.-]*(?:straße|strasse|str\.|weg|platz|allee|gasse|ring|damm|ufer|chaussee)"
                     r"\s+\d+[a-zA-Z]?(?:\s*[-/]\s*\d+[a-zA-Z]?)?(?:,?\s*\d{5}\s+[A-ZÄÖÜ][\w-]+)?", re.I)
_POSTCODE_CITY = re.compile(r"\b\d{5}\s+[A-ZÄÖÜ][a-zäöüß]+(?:\s+(?:am|an der|im)\s+[A-ZÄÖÜ][a-zäöüß]+)?\b")
# a number with what makes it a figure: 30k, 1,7 Mio., 800 %, 11,6x, 2.3M
_FIGURE = re.compile(r"(?<![\w\[])\d[\d.,]*(?:\s?(?:k|K|Tsd\.?|Mio\.?|Mrd\.?|M|Mn|bn|%|x|×)(?![A-Za-zäöü]))?")
_W = r"[A-ZÄÖÜ][\w'’-]+"
_NAME = rf"{_W}(?:[ \t]+(?:von|van|de|der|zu)[ \t]+{_W}|[ \t]+{_W}){{1,2}}"
_ROLES = (r"(?:CEO|CTO|COO|CFO|CPO|Co-?[Ff]ounder(?:in)?|[Ff]ounder|[Mm]itgründer(?:in)?|[Gg]ründer(?:in)?|"
          r"[Gg]eschäftsführer(?:in)?|Managing Director|[Vv]orstand|[Ii]nhaber(?:in)?|Advisor|Berater(?:in)?)")
_BY_ROLE = re.compile(rf"\b{_ROLES}(?:s|innen)?:?[ \t]+({_NAME})")
_ROLE_AFTER = re.compile(rf"({_NAME})[ \t]*(?:,[ \t]*|\([ \t]*|[ \t]+[-–|][ \t]+)(?:Co-|Mit)?{_ROLES}")
_BY_TITLE = re.compile(rf"\b(?:Dr\.?|Prof\.?|Dipl\.-Ing\.)(?:[ \t]+(?:Dr\.?|Prof\.?))*[ \t]+({_NAME}|{_W})")


@dataclass
class Choice:
    nothing_sensitive: bool = False
    people: bool = False
    figures: bool = False
    companies: bool = False
    other: str = ""

    @classmethod
    def parse(cls, raw: Optional[str]) -> Optional["Choice"]:
        """From --sensitive: "none", or JSON {"people": true, ..., "other": "..."}.
        None when there is no answer (the deck then stays local)."""
        if raw is None or not str(raw).strip():
            return None
        if str(raw).strip().lower() in ("none", "nothing", "nothing_sensitive"):
            return cls(nothing_sensitive=True)
        try:
            d = json.loads(raw)
        except ValueError:
            return None
        if d.get("nothing_sensitive"):
            return cls(nothing_sensitive=True)
        c = cls(people=bool(d.get("people")), figures=bool(d.get("figures")),
                companies=bool(d.get("companies")), other=" ".join(str(d.get("other") or "").split())[:500])
        return c if (c.people or c.figures or c.companies or c.other) else None

    def describe(self) -> str:
        if self.nothing_sensitive:
            return "nothing sensitive (contact details still cut)"
        parts = [w for w, on in (("people's names", self.people), ("figures", self.figures),
                                 ("other companies' names", self.companies)) if on]
        if self.other:
            parts.append(f"“{self.other}”")
        return "removed before sending: " + ", ".join(parts) + " (and contact details)"


def literal_items(raw: str) -> List[str]:
    """ "12 Mio. €, Bechtle\nPilot mit X" -> ["12 Mio. €", "Bechtle", "Pilot mit X"] """
    return [" ".join(p.split()) for p in re.split(r"[\n,;]+", raw or "") if len(p.strip()) >= 2]


def cut_contacts(text: str) -> str:
    text = _EMAIL.sub("[email]", text or "")
    text = _PHONE.sub("[phone]", text)
    text = _STREET.sub("[address]", text)
    return _POSTCODE_CITY.sub("[address]", text)


@dataclass
class Redactor:
    """Placeholders for the chosen parts of one deck, kept for one run."""
    choice: Choice
    startup: str = ""
    mapping: Dict[str, str] = field(default_factory=dict)       # placeholder -> original
    _by_value: Dict[str, str] = field(default_factory=dict)     # original -> placeholder
    unresolved: List[str] = field(default_factory=list)

    def _add(self, kind: str, value: str) -> None:
        value = " ".join(value.split()).strip(" ,.;:")
        if not value or value in self._by_value or self._is_startup(value):
            return
        n = sum(1 for k in self.mapping if k.startswith(f"[{kind}_")) + 1
        ph = f"[{kind}_{n}]"
        self.mapping[ph] = value
        self._by_value[value] = ph

    def _is_startup(self, value: str) -> bool:
        a, b = _fold(value), _fold(self.startup)
        return bool(b) and (a == b or a in b.split() or b in a)

    def learn(self, deck_text: str, find_other=None, find_names=None) -> "Redactor":
        """Find what to hide in the deck's text, with the LOCAL model:
        `find_names(text, startup)` -> {"people", "companies"} and
        `find_other(text, instruction)` -> passages for the person's own words.
        Without the local model, people and companies fall back to the simple
        recogniser, which hides too much rather than too little."""
        c = self.choice
        if c.nothing_sensitive:
            return self
        text = deck_text or ""
        found = find_names(text, self.startup) if (find_names and (c.people or c.companies)) else None
        if c.people:
            names = [m.group(1) for r in (_BY_ROLE, _ROLE_AFTER) for m in r.finditer(text)]
            names += [m.group(0) for m in _BY_TITLE.finditer(text)]
            names += found["people"] if found else _people(text)
            for n in names:
                if _fold(n) and _fold(n) in _fold(text):
                    self._add("PERSON", n)
        if c.companies:
            for n in (found["companies"] if found else _companies(text, self.startup)):
                if _fold(n) and _fold(n) in _fold(text) and not re.fullmatch(r"[A-ZÄÖÜ]{1,5}", n):
                    self._add("COMPANY", n)
        if c.other:
            # exact words or numbers, as typed — no model interprets them
            for p in literal_items(c.other):
                for m in re.finditer(r"(?<![\w])" + r"\s+".join(re.escape(w) for w in p.split()) + r"(?![\w])",
                                     text, re.IGNORECASE):
                    self._add("HIDDEN", m.group(0))
        if c.figures:
            for m in _FIGURE.finditer(text):
                self._add("FIGURE", m.group(0))
        return self

    def mask(self, text: str) -> str:
        """Everything sent passes through here: contact details cut, chosen
        parts swapped for their placeholders (longest first)."""
        text = cut_contacts(text)
        for value in sorted(self._by_value, key=len, reverse=True):
            ph = self._by_value[value]
            if ph.startswith("[FIGURE_"):
                # "27 %" is stored with one space; the deck may have a line break there
                pat = r"(?<![\w\[])" + r"\s*".join(re.escape(w) for w in value.split()) + r"(?![\d])"
            else:
                pat = r"(?<![\w])" + r"\s+".join(re.escape(w) for w in value.split()) + r"(?![\w])"
            text = re.sub(pat, ph, text, flags=0 if ph.startswith("[FIGURE_") else re.IGNORECASE)
        return text

    def unmask(self, obj):
        if isinstance(obj, str):
            def put(m):
                ph = f"[{m.group(1)}_{m.group(2)}]"
                if ph in self.mapping:
                    return self.mapping[ph]
                if ph not in self.unresolved:
                    self.unresolved.append(ph)
                return m.group(0)
            return PLACEHOLDER.sub(put, obj)
        if isinstance(obj, list):
            return [self.unmask(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.unmask(v) for k, v in obj.items()}
        return obj

    def system_note(self) -> str:
        if not self.mapping:
            return ""
        return ("\n\nSome details of this text were replaced by placeholders such as [PERSON_1], "
                "[FIGURE_2], [COMPANY_1] or [HIDDEN_1]. Where you use such a detail, write its placeholder "
                "exactly as given; never guess what it stands for and never invent a new one.")

    def counts(self) -> Dict[str, int]:
        return dict(Counter(k.split("_")[0].strip("[") for k in self.mapping))


def _fold(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ß", "ss"))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


_nlp = None


def _spacy():
    global _nlp
    if _nlp is None:
        try:
            import spacy
            _nlp = spacy.load("xx_ent_wiki_sm")
        except Exception:
            _nlp = False
    return _nlp or None


def _looks_like_name(span: str) -> bool:
    words = span.split()
    return ("\n" not in span and 2 <= len(words) <= 4 and not any(ch.isdigit() for ch in span)
            and all(re.match(r"^(?:[A-ZÀ-ÖØ-ÞĀ-ſ][\w'’-]*\.?|von|van|de|der|zu)$", w) for w in words))


def _people(text: str) -> List[str]:
    out = [m.group(1) for r in (_BY_ROLE, _ROLE_AFTER) for m in r.finditer(text)]
    out += [m.group(0) for m in _BY_TITLE.finditer(text)]
    nlp = _spacy()
    if nlp:
        out += [e.text for e in nlp(text[:100_000]).ents if e.label_ == "PER" and _looks_like_name(e.text)]
    return out


def _companies(text: str, startup: str) -> List[str]:
    out = []
    nlp = _spacy()
    if nlp:
        for e in nlp(text[:100_000]).ents:
            t = " ".join(e.text.split())
            if e.label_ == "ORG" and 2 <= len(t) <= 60 and "\n" not in e.text and not t.isdigit():
                out.append(t)
    # legal forms catch what the recogniser misses: "Müller Bau GmbH", "Acme AG"
    out += [m.group(0) for m in re.finditer(
        r"\b(?:[A-ZÄÖÜ][\w&.-]*\s){0,3}[A-ZÄÖÜ][\w&.-]*\s(?:GmbH|AG|SE|KG|UG|Inc\.?|Ltd\.?|LLC|S\.A\.|B\.V\.)\b", text)]
    return out


# ── Pictures ─────────────────────────────────────────────────────────────────

def _checker() -> Optional[Path]:
    """tools/imagecheck (Apple Vision), built from its Swift source on first
    use. Only on macOS; elsewhere None, and _check_portable reads the pictures."""
    import sys
    if sys.platform != "darwin":
        return None
    binary, src = TOOLS / "imagecheck", TOOLS / "imagecheck.swift"
    if binary.exists() and binary.stat().st_mtime >= src.stat().st_mtime:
        return binary
    try:
        subprocess.run(["swiftc", "-O", str(src), "-o", str(binary)], check=True, capture_output=True, timeout=300)
        return binary
    except Exception as exc:
        logger.warning(f"[sanitize] picture checker unavailable ({type(exc).__name__})")
        return None


def _portable_engine():
    """(ocr, faces) for a server without Apple Vision (G4, 15 Dec 2026):
    Tesseract for words and digits, OpenCV's face detector for people. None
    when either is missing — then no deck picture is shown."""
    try:
        import pytesseract
        import cv2
        pytesseract.get_tesseract_version()
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if cascade.empty():
            return None
    except Exception:
        return None

    def ocr(path: Path) -> Tuple[int, int]:
        from PIL import Image
        text = pytesseract.image_to_string(Image.open(path).convert("RGB"), lang="deu+eng", timeout=30)
        words = [w for w in text.split() if sum(ch.isalnum() for ch in w) >= 2]
        return len(words), sum(ch.isdigit() for ch in text)

    def faces(path: Path) -> int:
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return -1
        return len(cascade.detectMultiScale(img, scaleFactor=1.1, minNeighbors=6, minSize=(40, 40)))

    return ocr, faces


def _check_portable(folder: Path, files: List[str]) -> Optional[dict]:
    engine = _portable_engine()
    if engine is None:
        return None
    ocr, faces = engine
    rows = {}
    for f in files:
        try:
            words, digits = ocr(folder / f)
            n_faces = faces(folder / f)
            rows[Path(f).name] = {"ok": n_faces >= 0, "words": words, "digits": digits,
                                  "faces": max(0, n_faces), "people": 0}
        except Exception:
            rows[Path(f).name] = {"ok": False}
    return rows


def screen_deck_images(folder: Path, files: List[str]) -> Tuple[List[str], List[Tuple[str, str]]]:
    """(may be shown to the company GPT, [(file, why not)]). When the checker
    can't run, no deck picture is shown — a person picks them."""
    per_slide = Counter(m.group(1) for f in files for m in [re.match(r"(slide\d+)_img", f)] if m)
    allowed, held = [], []
    candidates = []
    for f in files:
        if "_page." in f:
            held.append((f, "a whole slide"))
            continue
        m = re.match(r"(slide\d+)_img", f)
        if m and per_slide[m.group(1)] >= LOGO_WALL:
            held.append((f, "from a logo wall"))
            continue
        candidates.append(f)
    binary = _checker()
    rows = {}
    if binary is not None:
        try:
            out = subprocess.run([str(binary), *[str(folder / f) for f in candidates]],
                                 capture_output=True, text=True, timeout=300).stdout
            for line in out.splitlines():
                r = json.loads(line)
                rows[r.get("file")] = r
        except Exception as exc:
            logger.warning(f"[sanitize] picture check failed ({type(exc).__name__})")
    else:
        rows = _check_portable(folder, candidates)
        if rows is None:
            return [], held + [(f, "pictures could not be checked on this server") for f in candidates]
    for f in candidates:
        r = rows.get(Path(f).name)
        if not r or not r.get("ok"):
            held.append((f, "could not be read"))
        elif r.get("faces") or r.get("people"):
            held.append((f, "shows people"))
        elif r.get("digits"):
            held.append((f, "shows figures"))
        elif r.get("words"):
            held.append((f, "has text"))
        else:
            allowed.append(f)
    return allowed, held
