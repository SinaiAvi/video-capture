"""Parallel HTTP download engine.

- One persistent (keep-alive) connection per worker thread and host, so hundreds
  of small segments don't each pay for a new TCP + TLS handshake.
- Every response body is checked: the number of bytes received must equal the
  Content-Length / requested byte range, otherwise the piece is retried.
- Adaptive concurrency: starts at a few connections and keeps adding more while
  throughput improves; halves immediately when the server pushes back
  (429 / 503 / connection resets), so we use as many connections as both this
  PC and the server can sustain.
"""

import http.client
import os
import re
import ssl
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from logs import log, mask
from media_info import clean_headers

READ_CHUNK = 256 * 1024
TIMEOUT = 30
MAX_ATTEMPTS = 8
START_CONNECTIONS = 8
MAX_CONNECTIONS = 32
THROTTLE_CODES = {429, 503, 509}
EXPIRED_CODES = {401, 403, 404, 410}


class HttpError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


def replace_busy(src, dst, secs: float = 30):
    """os.replace, waiting while another program (virus scanner, indexer, a player) holds one of the files for a
    moment: a finished 570 MB episode was reported as failed because of that (2026-12-20)."""
    end = time.monotonic() + secs
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.5)


class Stopped(Exception):
    """Raised inside workers when the user pressed Stop."""


# ====================================================================== speed limit
class RateLimit:
    """One shared speed limit for ALL downloads (token bucket, 1 second of burst)."""

    def __init__(self):
        self.rate = 0.0  # bytes/sec, 0 = unlimited
        self._allow = 0.0
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def set(self, bytes_per_sec: float):
        with self._lock:
            self.rate = max(0.0, float(bytes_per_sec))
            self._allow = 0.0

    def take(self, n: int, stop: threading.Event | None = None):
        if self.rate <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._allow = min(self.rate, self._allow + (now - self._last) * self.rate)
            self._last = now
            self._allow -= n
            wait = -self._allow / self.rate if self._allow < 0 else 0.0
        if wait > 0:
            if stop is not None:
                stop.wait(wait)
            else:
                time.sleep(wait)


RATE = RateLimit()


# ====================================================================== client
class Http:
    def __init__(self, headers: dict):
        self.headers = clean_headers(headers)
        self.headers.setdefault("User-Agent", "Mozilla/5.0")
        self.headers["Accept-Encoding"] = "identity"  # we verify exact byte counts
        self._local = threading.local()
        self._ctx = ssl.create_default_context()

    def _pool(self) -> dict:
        if not hasattr(self._local, "pool"):
            self._local.pool = {}
        return self._local.pool

    def _conn(self, scheme: str, netloc: str):
        key = (scheme, netloc)
        pool = self._pool()
        if key not in pool:
            if scheme == "https":
                pool[key] = http.client.HTTPSConnection(netloc, timeout=TIMEOUT, context=self._ctx)
            else:
                pool[key] = http.client.HTTPConnection(netloc, timeout=TIMEOUT)
        return key, pool[key]

    def _drop(self, key):
        c = self._pool().pop(key, None)
        if c:
            c.close()

    def close(self):
        for key in list(self._pool()):
            self._drop(key)

    def get(self, url: str, start: int | None = None, end: int | None = None,
            on_data=None, stop: threading.Event | None = None,
            extra_headers: dict | None = None) -> tuple[int, dict, bytes]:
        """GET url (optionally bytes start..end inclusive).

        Body goes to on_data(chunk) if given, else is returned. Raises HttpError if
        the body is shorter/longer than announced, so callers never accept a cut file.
        Returns (status, headers, body_or_b"").
        """
        for _ in range(6):  # redirects
            parts = urlsplit(url)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            headers = dict(self.headers)
            if extra_headers:
                headers.update(clean_headers(extra_headers))
            if start is not None:
                headers["Range"] = f"bytes={start}-" + ("" if end is None else str(end))

            key, conn = self._conn(parts.scheme, parts.netloc)
            try:
                try:
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()
                except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                        http.client.CannotSendRequest, http.client.ResponseNotReady):
                    # stale keep-alive connection: reconnect once
                    self._drop(key)
                    key, conn = self._conn(parts.scheme, parts.netloc)
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()

                rh = {k.lower(): v for k, v in resp.getheaders()}
                if resp.status in (301, 302, 303, 307, 308) and "location" in rh:
                    resp.read()
                    url = urljoin(url, rh["location"])
                    continue
                if resp.status >= 400:
                    resp.read()
                    raise HttpError(f"HTTP {resp.status}", resp.status)

                # A range request answered with 200 means the server ignored the range.
                if start is not None and resp.status == 200 and start > 0:
                    resp.read()
                    raise HttpError("server does not support partial downloads", resp.status)
                if start is not None and resp.status == 206:
                    m = re.match(r"bytes (\d+)-(\d+)/", rh.get("content-range", ""))
                    if not m or int(m.group(1)) != start or (end is not None and int(m.group(2)) != end):
                        resp.read()
                        raise HttpError("server returned the wrong byte range")

                expected = int(rh["content-length"]) if rh.get("content-length", "").isdigit() else None
                received, buf = 0, []
                while True:
                    if stop is not None and stop.is_set():
                        self._drop(key)
                        raise Stopped()
                    chunk = resp.read(READ_CHUNK)
                    if not chunk:
                        break
                    received += len(chunk)
                    RATE.take(len(chunk), stop)
                    if on_data:
                        on_data(chunk)
                    else:
                        buf.append(chunk)

                if expected is not None and received != expected:
                    self._drop(key)
                    raise HttpError(f"incomplete data: got {received:,} of {expected:,} bytes")
                if resp.will_close:
                    self._drop(key)
                return resp.status, rh, b"".join(buf)

            except (OSError, http.client.HTTPException) as e:
                self._drop(key)
                if isinstance(e, http.client.IncompleteRead):
                    raise HttpError("connection cut in the middle of the data") from None
                raise HttpError(f"network error: {e}") from None
        raise HttpError("too many redirects")


# ====================================================================== concurrency
class Limiter:
    """How many requests may run at once; tuned live from measured throughput."""

    def __init__(self, start=START_CONNECTIONS, maximum=MAX_CONNECTIONS):
        self.limit, self.maximum = start, maximum
        self.active = 0
        self._cond = threading.Condition()
        self._best = 0.0
        self._last_throttle = 0.0

    def acquire(self, stop: threading.Event):
        with self._cond:
            while self.active >= self.limit:
                if stop.is_set():
                    raise Stopped()
                self._cond.wait(0.5)
            self.active += 1

    def release(self):
        with self._cond:
            self.active -= 1
            self._cond.notify_all()

    def throttle(self):
        with self._cond:
            now = time.monotonic()
            if now - self._last_throttle > 3:  # one cut per burst of errors
                self.limit = max(2, self.limit // 2)
                self._best = 0.0
            self._last_throttle = now

    def tune(self, throughput: float):
        """Called every ~2s with bytes/sec."""
        with self._cond:
            if time.monotonic() - self._last_throttle < 8:
                return
            if throughput > self._best * 1.05 and self.active >= self.limit - 1:
                self._best = throughput
                self.limit = min(self.maximum, self.limit + 4)
                self._cond.notify_all()
            elif throughput > self._best:
                self._best = throughput


# ====================================================================== progress
@dataclass
class Progress:
    total_bytes: int = 0          # 0 = unknown
    done_bytes: int = 0
    total_parts: int = 0
    done_parts: int = 0
    speed: float = 0.0            # bytes/sec, smoothed
    connections: int = 0
    phase: str = "Starting"
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, n: int):
        with self.lock:
            self.done_bytes += n

    def estimated_total(self) -> int:
        """Exact total if known (direct files), else estimated from the average piece size."""
        if self.total_bytes:
            return self.total_bytes
        if self.done_parts >= 3 and self.total_parts:
            return int(self.done_bytes / self.done_parts * self.total_parts)
        return 0


# ====================================================================== task runner
@dataclass
class Task:
    url: str
    start: int | None = None      # byte range (inclusive); None = whole resource
    end: int | None = None
    path: str = ""                # separate file (segments)...
    offset: int | None = None     # ...or write into a shared file at this offset (chunks)
    name: str = ""                # for error messages
    optional: bool = False        # subtitles: failure is a warning, not a fatal error
    headers: dict | None = None   # extra headers for this request (e.g. the player's key authorization)
    expected_size: int | None = None  # exact size required (AES keys are 16 bytes)
    fail_message: str = ""        # explanation shown if this piece is refused (401/403)


def run_tasks(tasks: list[Task], http: Http, progress: Progress, stop: threading.Event,
              shared_file: str | None = None, on_task_done=None) -> list[str]:
    """Download all tasks in parallel. Returns warnings; raises HttpError on fatal failure.

    A task's data is only accepted after its byte count is verified; segment files are
    written as *.part and renamed only when complete, so a crash never leaves a cut
    segment that looks finished.
    """
    limiter = Limiter()
    pending = list(reversed(tasks))
    pending_lock = threading.Lock()
    fatal: list[str] = []
    warnings: list[str] = []
    progress.total_parts += len(tasks)

    def next_task():
        with pending_lock:
            return pending.pop() if pending else None

    def do_task(t: Task):
        attempt = 0
        while True:
            attempt += 1
            limiter.acquire(stop)
            got = 0
            try:
                if t.offset is not None:
                    with open(shared_file, "r+b") as f:
                        f.seek(t.offset)

                        def sink(chunk, f=f):
                            nonlocal got
                            f.write(chunk)
                            got += len(chunk)
                            progress.add(len(chunk))
                        http.get(t.url, t.start, t.end, on_data=sink, stop=stop)
                    if t.end is not None and got != t.end - t.start + 1:
                        raise HttpError(f"incomplete data: got {got:,} of {t.end - t.start + 1:,} bytes")
                else:
                    tmp = t.path + ".part"
                    with open(tmp, "wb") as f:
                        def sink(chunk, f=f):
                            nonlocal got
                            f.write(chunk)
                            got += len(chunk)
                            progress.add(len(chunk))
                        http.get(t.url, t.start, t.end, on_data=sink, stop=stop, extra_headers=t.headers)
                    if t.end is not None and got != t.end - t.start + 1:
                        raise HttpError(f"incomplete data: got {got:,} of {t.end - t.start + 1:,} bytes")
                    if got == 0:
                        raise HttpError("server sent an empty piece")
                    if t.expected_size is not None and got != t.expected_size:
                        raise HttpError(f"invalid data: expected {t.expected_size} bytes, got {got}", 403)
                    replace_busy(tmp, t.path)
                with progress.lock:
                    progress.done_parts += 1
                if on_task_done:
                    on_task_done(t)
                return
            except HttpError as e:
                progress.add(-got)  # this attempt's bytes are discarded
                log.warning("retry %d/%d %s: %s (%s)", attempt, MAX_ATTEMPTS, t.name, e, mask(t.url))
                if e.status in THROTTLE_CODES:  # server says "too many" - back off
                    limiter.throttle()
                    log.warning("server busy -> connections limited to %d", limiter.limit)
                # 401/403/404: allow a few retries (some servers refuse bursts), then stop
                expired = (e.status in EXPIRED_CODES and attempt >= 4) or \
                    (e.status == 509 and attempt >= 2)   # a used-up transfer allowance: hours, not seconds
                if attempt >= MAX_ATTEMPTS or expired:
                    msg = f"{t.name or t.url}: {e}"
                    if e.status in EXPIRED_CODES:
                        msg += " - " + (t.fail_message or "the link probably expired: replay the video in the "
                                                          "browser and download again")
                    if t.optional:
                        warnings.append(msg)
                        with progress.lock:
                            progress.done_parts += 1
                        return
                    raise HttpError(msg, e.status) from None
            finally:
                limiter.release()
            # back off before retrying: 0.5, 1, 2, 4 ... max 20 seconds
            if stop.wait(min(20, 0.5 * 2 ** (attempt - 1))):
                raise Stopped()

    def worker():
        try:
            while not stop.is_set() and not fatal:
                t = next_task()
                if t is None:
                    return
                do_task(t)
        except Stopped:
            pass
        except HttpError as e:
            fatal.append(str(e))
            stop.set()
        except OSError as e:  # disk full, permission...
            fatal.append(f"disk error: {e}")
            stop.set()
        finally:
            http.close()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(MAX_CONNECTIONS, len(tasks)))]
    for th in threads:
        th.start()

    last_bytes, last_t, tick = progress.done_bytes, time.monotonic(), 0
    while any(th.is_alive() for th in threads):
        time.sleep(0.5)
        now = time.monotonic()
        with progress.lock:
            delta = progress.done_bytes - last_bytes
            last_bytes = progress.done_bytes
            inst = max(0.0, delta / (now - last_t))
            progress.speed = inst if progress.speed == 0 else progress.speed * 0.7 + inst * 0.3
            progress.connections = limiter.active
        last_t = now
        tick += 1
        if tick % 2 == 0:  # every second
            limiter.tune(progress.speed)
    for th in threads:
        th.join()
    progress.connections = 0

    if fatal:
        raise HttpError(fatal[0])
    if stop.is_set():
        raise Stopped()
    return warnings
