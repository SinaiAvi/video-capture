"""Daily log files (app/logs/video-capture-YYYY-MM-DD.log, kept 14 days).

Everything that matters for finding bugs later is logged: captures, analysis results,
download start / retries / failures, key matching, piece reuse decisions, link refresh,
schedule actions. Secrets are never written: URLs are shortened (long path parts and
query values masked) and header values are not logged.
"""

import logging
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

KEEP_DAYS = 14
log = logging.getLogger("vc")
_configured = False


def setup(log_dir: Path):
    global _configured
    if _configured:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    for old in log_dir.glob("video-capture-*.log"):  # delete logs older than KEEP_DAYS
        try:
            if time.time() - old.stat().st_mtime > KEEP_DAYS * 86400:
                old.unlink()
        except OSError:
            pass
    handler = logging.FileHandler(log_dir / f"video-capture-{date.today():%Y-%m-%d}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)-12.12s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    _configured = True


def mask(url: str) -> str:
    """https://host/s/AbCdEf123456789/.../index.m3u8?sid=abc -> https://host/s/AbCd…/.../index.m3u8?sid=…"""
    if not url:
        return ""
    try:
        s = urlsplit(url)
    except ValueError:
        return url[:60]
    path = re.sub(r"/([A-Za-z0-9_\-]{4})[A-Za-z0-9_\-]{12,}", r"/\1…", s.path)
    query = re.sub(r"=([^&]{0,3})[^&]*", r"=\1…", s.query)
    return f"{s.scheme}://{s.netloc}{path}" + (f"?{query}" if query else "")
