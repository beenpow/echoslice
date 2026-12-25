"""
TED transcript times are on TED's clock. The YouTube upload has an intro of a
different length per video, so youtube_time = ted_time + offset. The offset is
found by lining up identical caption lines from both sources.
"""

from __future__ import annotations

import re
import statistics
import threading
import time
from dataclasses import dataclass

from app.ted_api import TedCue

_KEY_WORDS = 5
_MIN_KEY_CHARS = 18
_INLIER_TOL_SEC = 0.25
_MIN_MATCHES = 8
_MIN_INLIER_RATIO = 0.8

# YouTube rate-limits caption requests per IP and blocks for hours once tripped
# (about 30 videos in 90 minutes was enough). Keep requests far apart.
MIN_REQUEST_INTERVAL_SEC = 30.0
_throttle_lock = threading.Lock()
_last_request_at = 0.0


def _throttle() -> None:
    global _last_request_at
    with _throttle_lock:
        wait = _last_request_at + MIN_REQUEST_INTERVAL_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.time()


class YouTubeBlocked(RuntimeError):
    """YouTube refuses caption requests from this host (typical for cloud IPs)."""


class NoCaptions(RuntimeError):
    """The video has no manually created English captions."""


@dataclass(frozen=True)
class OffsetResult:
    offset_sec: float
    matched: int
    inlier_ratio: float


def fetch_youtube_captions(video_id: str) -> list[tuple[float, str]]:
    """Manually created English captions as (start_sec, text)."""
    from youtube_transcript_api import (
        IpBlocked,
        NoTranscriptFound,
        RequestBlocked,
        TranscriptsDisabled,
        VideoUnavailable,
        YouTubeTranscriptApi,
    )

    _throttle()
    try:
        tracks = YouTubeTranscriptApi().list(video_id)
        fetched = tracks.find_manually_created_transcript(["en", "en-US", "en-GB"]).fetch()
    except (RequestBlocked, IpBlocked) as e:
        raise YouTubeBlocked(str(e).strip().splitlines()[0] if str(e).strip() else "blocked") from e
    except (NoTranscriptFound, TranscriptsDisabled, VideoUnavailable) as e:
        raise NoCaptions(type(e).__name__) from e
    return [(float(s.start), s.text) for s in fetched]


def _key(text: str) -> str | None:
    words = re.sub(r"[^a-z0-9 ]", "", text.lower().replace("\n", " ")).split()
    key = " ".join(words[:_KEY_WORDS])
    return key if len(key) >= _MIN_KEY_CHARS else None


def _unique_by_key(items: list[tuple[float, str]]) -> dict[str, float]:
    seen: dict[str, float] = {}
    dup: set[str] = set()
    for t, text in items:
        k = _key(text)
        if k is None:
            continue
        if k in seen:
            dup.add(k)
        seen[k] = t
    return {k: t for k, t in seen.items() if k not in dup}


def compute_offset(ted_cues: list[TedCue], yt_captions: list[tuple[float, str]]) -> OffsetResult | None:
    """None when the two transcripts cannot be lined up confidently."""
    ted = _unique_by_key([(c.t_sec, c.text) for c in ted_cues])
    yt = _unique_by_key(yt_captions)
    diffs = [yt[k] - t for k, t in ted.items() if k in yt]
    if len(diffs) < _MIN_MATCHES:
        return None

    median = statistics.median(diffs)
    inliers = [d for d in diffs if abs(d - median) <= _INLIER_TOL_SEC]
    ratio = len(inliers) / len(diffs)
    if ratio < _MIN_INLIER_RATIO:
        return None
    return OffsetResult(offset_sec=round(statistics.median(inliers), 3), matched=len(diffs), inlier_ratio=ratio)
