"""
Ask HubDrive U4: the first email to a startup, as a draft. HubDrive only
writes the draft — the person copies it into their own mail program and sends
it themselves.

The partner is NOT named unless the person ticks "Name the partner" (off by
default): the draft says "a partner from the <sector> sector" instead. The
line about the startup is its one-liner from the fit judgement, written only
from what HubDrive has stored about it.

Templates are per use case and editable (use_cases.outreach); these are the
defaults. Placeholders: {partner} {needs} {startup} {hook} {signature}.
"""
import re
from urllib.parse import quote

DEFAULT = {
    "de": {
        "subject": "Anfrage: {first_need} – Vorstellung bei einem Partner",
        "body": (
            "Guten Tag,\n\n"
            "ich melde mich vom GT Hub. {partner} sucht derzeit Startups in diesen Bereichen:\n"
            "{needs}\n\n"
            "Dabei ist uns {startup} aufgefallen{hook}\n\n"
            "Hätten Sie Interesse? Dann schicken Sie uns gerne Ihr aktuelles Pitch Deck und "
            "zwei, drei Terminvorschläge für ein 30-minütiges Kennenlernen.\n\n"
            "Viele Grüße\n{signature}"),
    },
    "en": {
        "subject": "Request: {first_need} – introduction to a partner",
        "body": (
            "Hello,\n\n"
            "I'm writing from GT Hub. {partner} is looking for startups in these areas:\n"
            "{needs}\n\n"
            "{startup} caught our attention{hook}\n\n"
            "Would you be interested? If so, please send us your current pitch deck and two or "
            "three times for a 30-minute introductory call.\n\n"
            "Best regards\n{signature}"),
    },
}
LANGS = tuple(DEFAULT)


def partner_phrase(uc, lang: str, name_partner: bool) -> str:
    if name_partner and uc.partner:
        return {"de": f"Unser Partner {uc.partner}", "en": f"Our partner {uc.partner}"}[lang]
    sector = " ".join((uc.partner_sector or "").split())
    if sector:
        return {"de": f"Ein Partnerunternehmen aus dem Bereich {sector}",
                "en": f"A partner from the {sector} sector"}[lang]
    return {"de": "Eines unserer Partnerunternehmen", "en": "One of our corporate partners"}[lang]


def template(uc, lang: str) -> dict:
    saved = ((uc.outreach or {}).get("templates") or {}).get(lang) or {}
    return {"subject": saved.get("subject") or DEFAULT[lang]["subject"],
            "body": saved.get("body") or DEFAULT[lang]["body"]}


def fill(text: str, values: dict) -> str:
    """{name} → its value; anything else is left as typed. Plain replacement,
    not str.format: a template is typed by a person."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), text or "")


def draft(uc, cand, startup, lang: str = "de", name_partner: bool = False, signature: str = "") -> dict:
    from config import settings

    if lang not in LANGS:
        lang = "de"
    areas = [a.get("title") for a in (uc.breakdown or {}).get("areas") or [] if a.get("title")]
    line = (cand.usp_line_de if lang == "de" else "") or cand.usp_line or ""
    hook = f": {line.rstrip('.')}." if line else "."
    values = dict(partner=partner_phrase(uc, lang, name_partner), needs="\n".join(f"– {a}" for a in areas),
                   startup=cand.name, hook=hook, first_need=areas[0] if areas else "",
                   signature=signature or settings.outreach_signature)
    t = template(uc, lang)
    subject, body = fill(t["subject"], values), fill(t["body"], values)
    to = (startup.contact_email if startup is not None else None) or ""
    return {"lang": lang, "to": to, "subject": subject, "body": body, "name_partner": name_partner,
            "template": t, "placeholders": ["{partner}", "{needs}", "{startup}", "{hook}", "{signature}",
                                            "{first_need}"],
            "contact_source_url": startup.contact_source_url if startup is not None else None,
            "contact_status": startup.contact_status if startup is not None else None,
            "mailto": f"mailto:{quote(to)}?subject={quote(subject)}&body={quote(body)}"}
