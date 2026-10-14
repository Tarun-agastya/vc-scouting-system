import feedparser
import trafilatura
import logging
from datetime import datetime
from typing import List, Optional
from ingestion.sources import RSS_FEEDS

logger = logging.getLogger(__name__)


class RSSParser:
    """
    Ingests startup-focused RSS feeds.
    Fetches articles → extracts text → sends to Qwen for entity extraction
    → stores in Qdrant.
    """

    def __init__(self):
        self.feeds = RSS_FEEDS
        self._stats: dict = {}
        self.last_health: dict = {}

    def ingest_feeds(
        self,
        feed_urls: Optional[List[str]] = None,
        max_entries: int = 50,
        progress=None,
    ) -> List[dict]:
        """
        Main entry point: ingest one or all RSS feeds.

        progress: optional scout_controller.RecordProgress. Updated per feed
          ENTRY so /ingestion/status reports real live movement while the run
          is in flight. Without it the dashboard showed a grid of zeros for
          the whole run — see ScoutController._work_rss's docstring. Optional
          so the CLI (scripts/run_ingestion.py) keeps working unchanged.
        """
        urls = feed_urls or [f["url"] for f in self.feeds]
        all_startups: List[dict] = []
        self._stats = {}
        self.last_health = {}

        # Two passes over the feed list: parse everything first so `total` is
        # a real denominator from the first tick rather than climbing as it
        # goes (a progress bar whose total moves is worse than none). Parsing
        # is the cheap part; extraction is where the time goes.
        parsed = []
        for url in urls:
            try:
                parsed.append((url, feedparser.parse(url).entries[:max_entries]))
            except Exception as exc:
                logger.error(f"[RSS] Failed for {url}: {exc}")
        if progress is not None:
            progress.total = sum(len(entries) for _, entries in parsed)

        for url, entries in parsed:
            logger.info(f"[RSS] Processing: {url} ({len(entries)} entries)")
            for entry in entries:
                if progress is not None:
                    progress.current_name = (getattr(entry, "title", "") or url)[:120]
                try:
                    all_startups.extend(self._process_entry(entry, url))
                except Exception as exc:
                    # One bad entry must never abort the remaining feeds.
                    logger.error(f"[RSS] Entry failed for {url}: {exc}")
                finally:
                    if progress is not None:
                        progress.processed += 1

        self.last_health = self._assess_all()
        for url, h in self.last_health.items():
            if h["problem"]:
                logger.warning(f"[RSS] SOURCE UNREADABLE — {url}: {h['problem']}")
        logger.info(f"[RSS] Total startups extracted: {len(all_startups)}")
        return all_startups

    # ── Source health (14 Oct 2026) ───────────────────────────────────────────
    # Sifted's article pages went behind a Cloudflare bot challenge in early
    # August; its feed has only titles, so every entry's text was a headline
    # under the 80-character floor and was dropped. Nothing errored and nothing
    # reported it for two months. Each feed's outcome is now counted, and a feed
    # whose articles can't be read is reported (log, ResolverRun, owner digest).
    MIN_ENTRIES_TO_JUDGE = 5

    def _stat(self, feed_url: str) -> dict:
        return self._stats.setdefault(feed_url, {"entries": 0, "article_ok": 0,
                                                 "article_failed": 0, "text_ok": 0})

    def _assess_all(self) -> dict:
        return {url: {**st, "problem": self._assess(st)} for url, st in self._stats.items()}

    def _assess(self, st: dict):
        """A reason string when this feed's article text can't be read, else None."""
        n = st["entries"]
        if n < self.MIN_ENTRIES_TO_JUDGE:
            return None
        fetched = st["article_ok"] / n
        usable = st["text_ok"] / n
        if fetched < 0.3 and usable < 0.5:
            return (f"article pages could not be downloaded for {st['article_failed']} of {n} entries "
                    f"and only {st['text_ok']} had enough text from the feed alone — it yields no "
                    f"startups (a bot challenge, a paywall, or a changed site).")
        if fetched < 0.3:
            return (f"article pages could not be downloaded for {st['article_failed']} of {n} entries; "
                    f"working from the feed text only (degraded).")
        return None

    # ── Date Helper ───────────────────────────────────────────────────────────

    def _get_published_date(self, entry) -> Optional[str]:
        """Return ISO 8601 publish date string from a feedparser entry, or None."""
        if getattr(entry, "published_parsed", None):
            try:
                return datetime(*entry.published_parsed[:6]).isoformat()
            except Exception:
                pass
        raw = getattr(entry, "published", None) or getattr(entry, "updated", None)
        if raw:
            try:
                import email.utils
                return email.utils.parsedate_to_datetime(raw).isoformat()
            except Exception:
                pass
        return None

    # ── Private Helpers ───────────────────────────────────────────────────────

    def _process_entry(self, entry, feed_url: str) -> List[dict]:
        """Build full text for one feed entry and extract startups."""
        content_parts = []
        st = self._stat(feed_url)
        st["entries"] += 1

        if hasattr(entry, "title"):
            content_parts.append(entry.title)
        if hasattr(entry, "summary"):
            content_parts.append(entry.summary)

        # Try to fetch the full article text
        link = getattr(entry, "link", "")
        if link:
            got_article = False
            try:
                downloaded = trafilatura.fetch_url(link)
                if downloaded:
                    article_text = trafilatura.extract(downloaded)
                    if article_text:
                        content_parts.append(article_text[:4000])
                        got_article = True
            except Exception:
                pass  # the feed summary may be enough — counted below, not hidden
            st["article_ok" if got_article else "article_failed"] += 1

        full_text = "\n".join(content_parts).strip()
        if len(full_text) >= 80:
            st["text_ok"] += 1
        else:
            return []

        published_date = self._get_published_date(entry)
        # source_url = the specific article (accurate citation); feed_url is
        # passed separately as origin_url so registry name-resolution matches
        # the *feed* entry, not the one-off article permalink (Phase R-4
        # pattern — see upsert_startup's origin_url docstring).
        return self._extract_startups(full_text, link or feed_url, feed_url, published_date)

    def _extract_startups(self, text: str, source_url: str, feed_url: str, published_date: Optional[str] = None) -> List[dict]:
        """
        Run the chunked extraction pipeline on article text.

        Phase 3: replaces the old text[:3500] + single Qwen call.
        Import is deferred so this module can be loaded before Ollama is ready.
        """
        from ingestion.pipeline import pipeline

        try:
            startups = pipeline.run(text, source_url, "rss", published_date)
            stored = 0
            for startup in startups:
                if startup.get("name") and len(startup["name"]) > 1:
                    self._store_startup(startup, source_url, feed_url, published_date)
                    stored += 1
            if stored:
                logger.info(f"[RSS] Stored {stored} startups from {source_url}")
            return startups
        except Exception as exc:
            logger.debug(f"[RSS] Extraction failed: {exc}")
            return []

    def _store_startup(self, startup: dict, source_url: str, feed_url: str, published_date: Optional[str] = None):
        """Write to PostgreSQL first, then sync to Qdrant via the central storage layer."""
        from processing.storage import upsert_startup
        try:
            record_id, _ = upsert_startup(startup, "rss", source_url, published_date, origin_url=feed_url)
            if not record_id:
                logger.debug(f"[RSS] Skipped (no name): {startup}")
        except Exception as exc:
            logger.error(f"[RSS] Store failed for {startup.get('name')}: {exc}")


rss_parser = RSSParser()
