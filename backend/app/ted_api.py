"""TED data via the public GraphQL endpoint: talk listing, YouTube id, English transcript."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import requests

GRAPHQL_URL = "https://www.ted.com/graphql"
_HEADERS = {
    "Content-Type": "application/json",
    "Origin": "https://www.ted.com",
    "User-Agent": "EchoSlice/0.2 (personal study tool)",
}
_SLUG_RE = re.compile(r"^[a-z0-9_]+$")


class TedApiError(RuntimeError):
    pass


@dataclass(frozen=True)
class TedCue:
    t_sec: float  # TED clock
    text: str
    para: int


@dataclass(frozen=True)
class VideoMeta:
    slug: str
    title: str
    duration: int
    viewed_count: int
    video_id: str | None  # YouTube id, None when the talk is not on YouTube
    published_at: str = ""  # ISO date-time


@dataclass(frozen=True)
class Talk:
    slug: str
    title: str
    speaker: str
    duration: int
    video_id: str | None
    cues: list[TedCue] = field(default_factory=list)
    published_at: str = ""
    hls_metadata_url: str | None = None
    hls_stream_url: str | None = None


def _gq(query: str, timeout_sec: int = 15) -> dict:
    try:
        resp = requests.post(GRAPHQL_URL, json={"query": query}, headers=_HEADERS, timeout=timeout_sec)
        resp.raise_for_status()
        body = resp.json()
    except (requests.RequestException, ValueError) as e:
        raise TedApiError(f"TED GraphQL request failed: {e}") from e
    if body.get("errors"):
        raise TedApiError(f"TED GraphQL error: {body['errors'][0].get('message')}")
    data = body.get("data")
    if not isinstance(data, dict):
        raise TedApiError("TED GraphQL returned no data")
    return data


def _youtube_id(node: dict) -> str | None:
    ext = ((node.get("videoPlayerData") or {}).get("external")) or {}
    code = ext.get("code")
    if ext.get("service") == "YouTube" and isinstance(code, str) and code:
        return code
    return None


_VIDEO_FIELDS = (
    "slug title duration viewedCount publishedAt presenterDisplayName "
    "videoPlayerData{external{service code} resources{hls{metadata stream}}}"
)


def count_videos() -> int:
    data = _gq('{ videos(first:1, language:"en"){ totalCount } }')
    return int(data["videos"]["totalCount"])


def list_videos(offset: int, first: int = 50) -> list[VideoMeta]:
    """English videos, newest first. `offset` is how many to skip."""
    if offset < 0 or not 1 <= first <= 100:
        raise ValueError("offset must be >= 0 and first within 1..100")
    data = _gq(
        '{ videos(first:%d, after:"%d", language:"en"){ nodes{ %s } } }' % (first, offset, _VIDEO_FIELDS)
    )
    out = []
    for n in data["videos"]["nodes"] or []:
        if not isinstance(n, dict) or not n.get("slug"):
            continue
        out.append(
            VideoMeta(
                slug=n["slug"],
                title=(n.get("title") or "").strip(),
                duration=int(n.get("duration") or 0),
                viewed_count=int(n.get("viewedCount") or 0),
                video_id=_youtube_id(n),
                published_at=n.get("publishedAt") or "",
            )
        )
    return out


def count_videos_since(date: str, total: int) -> int:
    """How many of the newest-first videos were published on or after `date` (YYYY-MM-DD)."""
    lo, hi = 0, total  # invariant: index < lo is recent, index >= hi is older
    while lo < hi:
        mid = (lo + hi) // 2
        page = list_videos(offset=mid, first=1)
        if page and page[0].published_at[:10] >= date:
            lo = mid + 1
        else:
            hi = mid
    return lo


def fetch_intro_sec(talk: "Talk") -> float | None:
    """Length of the intro TED puts before the talk in its own stream. None if unknown."""
    if not talk.hls_metadata_url:
        return None
    try:
        resp = requests.get(talk.hls_metadata_url, headers={"User-Agent": _HEADERS["User-Agent"]}, timeout=15)
        resp.raise_for_status()
        domains = resp.json().get("domains")
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(domains, list) or not 1 <= len(domains) <= 2:
        return None
    if len(domains) == 1:
        return 0.0
    try:
        return round(float(domains[0]["duration"]), 3)
    except (KeyError, TypeError, ValueError):
        return None


def fetch_talk(slug: str) -> Talk | None:
    """Talk metadata plus English transcript cues (TED clock). None if the slug does not exist."""
    if not _SLUG_RE.match(slug or ""):
        raise ValueError(f"invalid slug: {slug!r}")
    s = json.dumps(slug)
    data = _gq(
        "{ video(slug:%s){ %s } translation(videoId:%s, language:\"en\"){ paragraphs{ cues{ time text } } } }"
        % (s, _VIDEO_FIELDS, s)
    )
    v = data.get("video")
    if not isinstance(v, dict):
        return None

    cues: list[TedCue] = []
    paragraphs = ((data.get("translation") or {}).get("paragraphs")) or []
    for p_idx, p in enumerate(paragraphs):
        for c in (p or {}).get("cues") or []:
            text, t_ms = c.get("text"), c.get("time")
            if isinstance(text, str) and text.strip() and isinstance(t_ms, (int, float)):
                cues.append(TedCue(t_sec=float(t_ms) / 1000.0, text=" ".join(text.split()), para=p_idx))
    cues.sort(key=lambda c: c.t_sec)

    hls = (((v.get("videoPlayerData") or {}).get("resources") or {}).get("hls")) or {}
    return Talk(
        slug=v["slug"],
        title=(v.get("title") or slug).strip(),
        speaker=(v.get("presenterDisplayName") or "").strip(),
        duration=int(v.get("duration") or 0),
        video_id=_youtube_id(v),
        cues=cues,
        published_at=v.get("publishedAt") or "",
        hls_metadata_url=hls.get("metadata"),
        hls_stream_url=hls.get("stream"),
    )


_AUDIO_MEDIA_RE = re.compile(r'^#EXT-X-MEDIA:TYPE=AUDIO.*$', re.MULTILINE)


def fetch_audio_url(talk: "Talk") -> str | None:
    """
    URL of the audio-only track in TED's own stream, without TED's intro, so its clock is
    the transcript's clock. None when the talk has no such track.
    """
    if not talk.hls_stream_url:
        return None
    master = talk.hls_stream_url.split("?")[0]  # the query string is what adds the intro
    try:
        resp = requests.get(master, headers={"User-Agent": _HEADERS["User-Agent"]}, timeout=15)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    lines = _AUDIO_MEDIA_RE.findall(resp.text)
    if not lines:
        return None
    chosen = next((l for l in lines if "DEFAULT=YES" in l), lines[0])
    m = re.search(r'URI="([^"]+)"', chosen)
    if not m:
        return None
    return requests.compat.urljoin(master, m.group(1))
