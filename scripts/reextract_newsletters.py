"""
Re-read past newsletters for the stories the old relevance filter dropped.

WHY (27 Oct 2026). ingestion/candidate_filter.py matched its keywords as
whole English words, so German stories ("Startups", "Österreichs",
"Gründer", "Seed-Runde") scored 1 of the 2 points they need and never
reached the model — Gründerszene, the largest sender, averaged 1.9 startups
an issue and 44 of 135 issues gave none. Measured over the stored issues the
fix lets 922 more chunks through; sampled, most are real funding and
company stories (Maple Aviation, Sherpa, Polysense, Onstage …).

Those newsletters are already marked processed, so the daily run will never
look at them again. This reads them back from the mailbox (read-only — no
message is marked read) and extracts ONLY the chunks the old filter dropped
and the new one keeps, through the same extract → upsert path the ingestor
uses. Re-storing a company already known is a no-op by design (upsert dedup).

Dry run by default: prints what it would extract. --apply does it, saving
progress per message in logs/reextract_newsletters.json so it can be
stopped and resumed. ~10-20 s of local model time per chunk.

Usage:
    python3 scripts/reextract_newsletters.py                 # dry run
    python3 scripts/reextract_newsletters.py --apply
    python3 scripts/reextract_newsletters.py --apply --limit 20
"""
import argparse
import email
import functools
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

print = functools.partial(print, flush=True)  # noqa: A001

PROGRESS = os.path.join(ROOT, "logs", "reextract_newsletters.json")
OLD_REV = "2ff0f85"          # last commit with the whole-word English-only filter


def old_filter():
    """The pre-fix is_relevant, rebuilt from OLD_REV's config/tuning.yaml."""
    import yaml
    raw = subprocess.run(["git", "-C", ROOT, "show", f"{OLD_REV}:config/tuning.yaml"],
                         capture_output=True, text=True, check=True).stdout
    cfg = (yaml.safe_load(raw) or {}).get("candidate_filter") or {}
    pats = [re.compile(rf"\b(?:{'|'.join(str(t) for t in terms)})\b", re.IGNORECASE)
            for terms in (cfg.get("signals") or {}).values() if terms]
    min_score, min_words = int(cfg.get("min_score", 2)), int(cfg.get("min_words", 25))

    def relevant(chunk: str) -> bool:
        if len(chunk.split()) < min_words:
            return False
        return sum(1 for p in pats if p.search(chunk)) >= min_score
    return relevant


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="extract and store (default: dry run)")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many messages that have chunks to re-read")
    ap.add_argument("--days", type=int, default=365)
    args = ap.parse_args()

    from ingestion.candidate_filter import is_relevant
    from ingestion.chunker import split_blurbs
    from ingestion.gmail_auth import get_imap_connection
    from ingestion.newsletter_ingestor import (NewsletterIngestor, _STATE_PATH, _decode_header_value,
                                               _imap_since_date)

    was_relevant = old_filter()
    ni = NewsletterIngestor()
    processed = set(json.load(open(_STATE_PATH)).get("processed_message_ids", []))
    progress = json.load(open(PROGRESS)) if os.path.exists(PROGRESS) else {"done": {}}

    conn = get_imap_connection()
    conn.select("INBOX", readonly=True)
    typ, data = conn.search(None, f'(SINCE "{_imap_since_date(args.days)}")')
    uids = data[0].split() if data and data[0] else []
    print(f"{len(uids)} messages in the last {args.days} days; {len(progress['done'])} already re-read")

    totals = {"messages": 0, "with_chunks": 0, "chunks": 0, "stored": 0, "failed": 0}
    started = time.time()
    try:
        for uid in uids:
            if args.limit and totals["with_chunks"] >= args.limit:
                break
            typ, d = conn.fetch(uid, "(BODY.PEEK[])")
            if typ != "OK" or not d or not isinstance(d[0], tuple):
                continue
            msg = email.message_from_bytes(d[0][1])
            mid = (msg.get("Message-ID") or "").strip().strip("<>")
            if not mid or mid not in processed or mid in progress["done"]:
                continue            # never ingested (the daily run will) or already re-read
            text = ni._extract_text(msg)
            chunks = [c for c in split_blurbs(text or "") if is_relevant(c) and not was_relevant(c)]
            subject = _decode_header_value(msg.get("Subject", ""))
            sender = _decode_header_value(msg.get("From", ""))
            totals["messages"] += 1
            totals["chunks"] += len(chunks)
            totals["with_chunks"] += bool(chunks)
            print(f"[{totals['messages']}] {len(chunks):2d} new chunk(s) · {sender[:30]} · {subject[:60]}")
            if not args.apply or not chunks:
                if args.apply:
                    progress["done"][mid] = 0
                continue

            provenance = {"source_name": ni._extract_sender_name(sender), "sender": sender, "subject": subject}
            count, failed = _store_chunks(ni, chunks, msg, mid, provenance)
            totals["stored"] += count
            totals["failed"] += failed
            if not failed:
                progress["done"][mid] = count
            os.makedirs(os.path.dirname(PROGRESS), exist_ok=True)
            with open(PROGRESS + ".tmp", "w") as f:
                json.dump(progress, f)
            os.replace(PROGRESS + ".tmp", PROGRESS)
            print(f"      stored {count}{f', {failed} chunk(s) failed — will retry next time' if failed else ''}")
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    mins = (time.time() - started) / 60
    print(f"\n{'APPLIED' if args.apply else 'DRY RUN'}: {totals['messages']} messages, "
          f"{totals['chunks']} chunks the old filter dropped, {totals['stored']} startups stored/staged, "
          f"{totals['failed']} failed chunks, {mins:.0f} min")
    if not args.apply and totals["chunks"]:
        print(f"Model time at ~15 s a chunk: about {totals['chunks'] * 15 / 3600:.1f} h. Re-run with --apply.")
    return 0


def _store_chunks(ni, chunks, msg, mid, provenance):
    """The ingestor's own chunk → extract → upsert loop, over just these
    chunks (each already one blurb, so no re-splitting or re-filtering)."""
    from reasoning.qwen_client import qwen_client
    from processing.storage import upsert_startup

    published = ni._parse_email_date(msg.get("Date", ""))
    stored = failed = 0
    for chunk in chunks:
        try:
            for s in qwen_client.extract_startups(chunk):
                if not s.get("name"):
                    continue
                if not s.get("published_date") and published:
                    s["published_date"] = published
                _, status = upsert_startup(s, source="newsletter", source_url=f"gmail://{mid}",
                                           published_date=published, provenance=provenance)
                if status in ("new_master", "staged_update", "staged_duplicate", "staged_anomaly"):
                    stored += 1
        except Exception as exc:
            failed += 1
            print(f"      chunk failed: {type(exc).__name__}: {str(exc)[:100]}")
    return stored, failed


if __name__ == "__main__":
    raise SystemExit(main())
