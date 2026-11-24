"""
Keep search words out of the log files, and keep the log files small.

Found 24 Nov 2026, before HubDrive was opened to colleagues: the logs held
what people searched for, word for word — 428 dashboard searches in
logs/api.log (uvicorn's access line, "GET /scout/list?q=dachser…"), 863
web-search URLs in logs/api.error.log (httpx logs every request it makes,
query string included) and 1,224 "[WebSearch] … for 'query'" lines across
the API and worker logs. A search is often a partner's name or a person's;
it has no place in a file that is kept for months and copied into backups.

install() puts a filter on every log handler of the process: each value in
a URL's query string becomes "…" (numbers stay, so "limit=50" still reads
as it did). Parameter names and paths are kept — "/scout/list?q=…" still
says what was called, never what was asked. The API and the worker call it
once at start, after logging is set up.

rotate() moves a log file into logs/archive/ once it passes a size, gzipped,
and empties it in place. launchd holds api.log / worker.log open in append
mode, so emptying (not deleting) the file is what lets it keep writing.
Called by the nightly backup job's housekeeping.
"""
import gzip
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

LOGS_DIR = Path(__file__).resolve().parent.parent / "logs"

# "?q=dachser" / "&country=DE" — a parameter name, then its value up to the
# next separator. Values are matched across the characters a log line can
# put after a URL (quotes, spaces, brackets) so they are never swallowed.
_QUERY_VALUE = re.compile(r"([?&][\w.\-\[\]%]+=)([^&\s'\"#)>\]]*)")


def redact(text: str) -> str:
    """Every query-string value in `text` becomes "…"; numbers are kept."""
    if "=" not in text:
        return text
    return _QUERY_VALUE.sub(
        lambda m: m.group(1) + (m.group(2) if m.group(2).isdigit() or not m.group(2) else "…"), text)


class RedactQueries(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) >= 3:
            # uvicorn's AccessFormatter unpacks the args tuple
            # (client, method, path, http_version, status), so the path is
            # redacted in place rather than the message flattened.
            args = list(record.args)
            args[2] = redact(str(args[2]))
            record.args = tuple(args)
        else:
            msg = record.getMessage()
            clean = redact(msg)
            if clean != msg:
                record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            # An HTTP error's message carries the URL it failed on.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        return True


_FILTER = RedactQueries()


def install() -> None:
    """Filter every handler that writes this process's logs. Safe to call twice."""
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)


def redact_file(path: Path) -> int:
    """Rewrite one existing log file with its query values redacted, in place.
    Returns the number of lines changed. For the logs written before install()."""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".redacting")
    changed = 0
    with open(path, encoding="utf-8", errors="replace") as src, open(tmp, "w", encoding="utf-8") as out:
        for line in src:
            clean = redact(line)
            changed += clean != line
            out.write(clean)
    # Copy back over the original instead of renaming, so a process holding
    # it open in append mode keeps writing to the same file.
    with open(tmp, encoding="utf-8") as src, open(path, "r+", encoding="utf-8") as dst:
        shutil.copyfileobj(src, dst)
        dst.truncate()
    tmp.unlink()
    return changed


def rotate(logs_dir: Path = LOGS_DIR, max_mb: int = 50, keep: int = 6) -> dict:
    """Archive and empty every *.log in logs_dir above max_mb; keep the newest
    `keep` archives per log. Returns {log name: archive file} for those rotated."""
    logs_dir = Path(logs_dir)
    archive = logs_dir / "archive"
    rotated = {}
    for log in sorted(logs_dir.glob("*.log")):
        if log.stat().st_size < max_mb * 1024 * 1024:
            continue
        archive.mkdir(exist_ok=True)
        target = archive / f"{log.stem}-{datetime.now():%Y-%m-%d-%H%M}.log.gz"
        with open(log, "rb") as src, gzip.open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        with open(log, "r+b") as f:
            f.truncate(0)
        rotated[log.name] = target.name
        for old in sorted(archive.glob(f"{log.stem}-*.log.gz"))[:-keep]:
            old.unlink()
    return rotated
