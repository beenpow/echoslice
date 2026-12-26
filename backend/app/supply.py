"""Create new clips: pick talks, line up the clocks, let the selector choose, store."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass

from app import config, ted_api
from app.db import block_slug, count_unreviewed_clips, get_conn, is_slug_blocked, rated_clip_texts
from app.segments import Cue, Sentence, build_cues, build_sentences, is_usable_transcript, make_window
from app.selector import Pick, SelectorUnavailable, select_with_ai
from app.ted_api import Talk, TedApiError
from app.yt_offset import NoCaptions, YouTubeBlocked, compute_offset, fetch_youtube_captions

log = logging.getLogger("echoslice.supply")


class TalkRejected(RuntimeError):
    """The talk can never yield clips; the slug gets blocked with this reason."""


@dataclass(frozen=True)
class TalkMaterial:
    talk: Talk
    offset_sec: float
    cues: list[Cue]
    sentences: list[Sentence]


def get_offset(conn, talk: Talk) -> float:
    """YouTube-minus-TED clock offset for the talk, cached in the talks table."""
    row = conn.execute("SELECT video_id, yt_offset_sec FROM talks WHERE slug = %s", (talk.slug,)).fetchone()
    if row and row["video_id"] == talk.video_id:
        conn.execute(
            "UPDATE talks SET title = %s, speaker = %s WHERE slug = %s AND (speaker IS NULL OR title IS NULL)",
            (talk.title, talk.speaker, talk.slug),
        )
        conn.commit()
        return float(row["yt_offset_sec"])

    offset: float | None = None
    source = "ted_intro"
    if talk.published_at[:10] >= config.TED_INTRO_OFFSET_FROM:
        offset = ted_api.fetch_intro_sec(talk)
    if offset is None:
        offset, source = measure_offset(talk), "youtube"

    conn.execute(
        """
        INSERT INTO talks (slug, video_id, title, speaker, yt_offset_sec, offset_source, audio_url)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (slug) DO UPDATE SET
          video_id = EXCLUDED.video_id, title = EXCLUDED.title, speaker = EXCLUDED.speaker,
          yt_offset_sec = EXCLUDED.yt_offset_sec, offset_source = EXCLUDED.offset_source,
          audio_url = COALESCE(EXCLUDED.audio_url, talks.audio_url)
        """,
        (talk.slug, talk.video_id, talk.title, talk.speaker, offset, source, ted_api.fetch_audio_url(talk)),
    )
    conn.commit()
    log.info("offset %s: %+.3fs (%s)", talk.slug, offset, source)
    return offset


def measure_offset(talk: Talk) -> float:
    """Offset measured from the YouTube captions. Raises TalkRejected or YouTubeBlocked."""
    try:
        captions = fetch_youtube_captions(talk.video_id)
    except NoCaptions as e:
        raise TalkRejected(f"no_yt_captions:{e}") from e
    result = compute_offset(talk.cues, captions)
    if result is None:
        raise TalkRejected("offset_unreliable")
    return result.offset_sec


def load_talk(conn, slug: str) -> TalkMaterial:
    """Raises TalkRejected, YouTubeBlocked or TedApiError."""
    talk = ted_api.fetch_talk(slug)
    if talk is None:
        raise TalkRejected("not_found")
    if not talk.video_id:
        raise TalkRejected("no_youtube_id")
    if not talk.cues:
        raise TalkRejected("no_transcript")

    offset = get_offset(conn, talk)
    cues = build_cues(talk.cues, offset)
    sentences = build_sentences(cues)
    if not is_usable_transcript(sentences):
        raise TalkRejected("transcript_unusable")
    return TalkMaterial(talk=talk, offset_sec=offset, cues=cues, sentences=sentences)


def taken_ranges(conn, video_id: str, offset_sec: float) -> list[tuple[float, float]]:
    rows = conn.execute(
        "SELECT start_sec, end_sec, clock FROM clips WHERE video_id = %s", (video_id,)
    ).fetchall()
    out = []
    for r in rows:
        shift = offset_sec if r["clock"] == "ted" else 0.0
        out.append((float(r["start_sec"]) + shift, float(r["end_sec"]) + shift))
    return out


def insert_picks(conn, m: TalkMaterial, picks: list[Pick], source: str) -> int:
    inserted = 0
    for p in picks:
        w = make_window(m.cues, m.sentences, p.i, p.j)
        if w is None:
            continue
        cur = conn.execute(
            """
            INSERT INTO clips
              (video_id, start_sec, end_sec, title, talk_slug, source,
               transcript_json, clock, difficulty, ai_reason, wpm)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'youtube', %s, %s, %s)
            ON CONFLICT (video_id, start_sec, end_sec) DO NOTHING
            """,
            (
                m.talk.video_id, w.start, w.end, m.talk.title, m.talk.slug, source,
                json.dumps(w.segments), p.difficulty, p.reason, w.wpm,
            ),
        )
        inserted += cur.rowcount
    conn.commit()
    return inserted


def supply_talk(conn, slug: str, k: int) -> int:
    """
    Returns the number of clips created. Blocks the slug when it can never work.
    Raises SelectorUnavailable when Gemini cannot be used: no clips are made without it.
    """
    try:
        m = load_talk(conn, slug)
    except TalkRejected as e:
        block_slug(conn, slug, str(e))
        log.info("skip %s: %s", slug, e)
        return 0

    taken = taken_ranges(conn, m.talk.video_id, m.offset_sec)
    liked, disliked = rated_clip_texts(conn)
    picks = select_with_ai(
        conn, slug=slug, title=m.talk.title, speaker=m.talk.speaker,
        cues=m.cues, sentences=m.sentences, k=k, taken=taken, liked=liked, disliked=disliked,
    )
    if not picks:
        block_slug(conn, slug, "no_good_clips")
        return 0
    return insert_picks(conn, m, picks, "ai")


def _candidate_slugs(conn, pool: int, per_round: int) -> list[str]:
    """`pool` = how many of the newest videos to draw from."""
    offset = random.randint(0, max(0, pool - 50))
    videos = ted_api.list_videos(offset=offset, first=50)
    usable = [
        v for v in videos
        if v.video_id and config.TALK_MIN_DURATION_SEC <= v.duration <= config.TALK_MAX_DURATION_SEC
    ]
    usable.sort(key=lambda v: v.viewed_count, reverse=True)

    out = []
    for v in usable:
        if len(out) >= per_round:
            break
        if is_slug_blocked(conn, v.slug):
            continue
        if conn.execute("SELECT 1 FROM clips WHERE talk_slug = %s LIMIT 1", (v.slug,)).fetchone():
            continue
        out.append(v.slug)
    return out


def run_supply(
    conn, target_unreviewed: int, time_budget_sec: float | None = None, include_old: bool = False
) -> dict:
    """
    Add clips until `target_unreviewed` unreviewed clips exist, or something stops the run.
    By default only talks recent enough to need no YouTube request are used; `include_old`
    draws from all talks (needs a machine YouTube does not block).
    """
    budget = config.SUPPLY_TIME_BUDGET_SEC if time_budget_sec is None else time_budget_sec
    started = time.time()
    before = count_unreviewed_clips(conn)
    stats = {"before": before, "talksTried": 0, "inserted": 0, "status": "ok", "detail": None}

    def finish(status: str, detail: str | None = None) -> dict:
        stats["status"], stats["detail"] = status, detail
        stats["after"] = count_unreviewed_clips(conn)
        log.info("supply finished: %s", stats)
        return stats

    try:
        pool = ted_api.count_videos()
        if not include_old:
            pool = ted_api.count_videos_since(config.TED_INTRO_OFFSET_FROM, pool)
    except TedApiError as e:
        return finish("ted_error", str(e))
    stats["pool"] = pool

    ted_errors = 0
    while count_unreviewed_clips(conn) < target_unreviewed:
        if time.time() - started > budget:
            return finish("time_budget")
        try:
            slugs = _candidate_slugs(conn, pool, per_round=4)
        except TedApiError as e:
            ted_errors += 1
            if ted_errors >= 3:
                return finish("ted_error", str(e))
            continue

        for slug in slugs:
            if count_unreviewed_clips(conn) >= target_unreviewed:
                break
            if time.time() - started > budget:
                return finish("time_budget")
            stats["talksTried"] += 1
            try:
                stats["inserted"] += supply_talk(conn, slug, config.SUPPLY_PER_TALK)
            except YouTubeBlocked as e:
                return finish("youtube_blocked", str(e)[:200])
            except SelectorUnavailable as e:
                return finish("selector_unavailable", str(e)[:200])
            except TedApiError as e:
                ted_errors += 1
                if ted_errors >= 3:
                    return finish("ted_error", str(e))
            time.sleep(config.SUPPLY_PAUSE_SEC)

    return finish("ok")


_bg_lock = threading.Lock()
_bg_next_allowed = 0.0
last_run: dict | None = None


def trigger_background_supply() -> bool:
    """Start a supply run in a thread unless one is running or a failed run is cooling down."""
    global _bg_next_allowed
    if time.time() < _bg_next_allowed or not _bg_lock.acquire(blocking=False):
        return False

    def work() -> None:
        global _bg_next_allowed, last_run
        try:
            with get_conn() as conn:
                last_run = run_supply(conn, config.MIN_UNUSED_NEW)
            if last_run["status"] != "ok":
                _bg_next_allowed = time.time() + config.SUPPLY_RETRY_COOLDOWN_SEC
        except Exception:
            log.exception("background supply crashed")
            _bg_next_allowed = time.time() + config.SUPPLY_RETRY_COOLDOWN_SEC
        finally:
            _bg_lock.release()

    threading.Thread(target=work, name="supply", daemon=True).start()
    return True


_audio_lock = threading.Lock()


def resolve_audio_urls(slugs: list[str]) -> int:
    """Fill in talks.audio_url for talks that do not have one yet. Returns how many were found."""
    found = 0
    with get_conn() as conn:
        for slug in slugs:
            try:
                talk = ted_api.fetch_talk(slug)
            except (TedApiError, ValueError):
                continue
            url = ted_api.fetch_audio_url(talk) if talk else None
            if url:
                conn.execute("UPDATE talks SET audio_url = %s WHERE slug = %s", (url, slug))
                conn.commit()
                found += 1
    return found


def resolve_audio_urls_async(slugs: list[str]) -> None:
    if not slugs or not _audio_lock.acquire(blocking=False):
        return

    def work() -> None:
        try:
            n = resolve_audio_urls(slugs)
            log.info("audio urls resolved: %d of %d", n, len(slugs))
        except Exception:
            log.exception("resolving audio urls failed")
        finally:
            _audio_lock.release()

    threading.Thread(target=work, name="audio-urls", daemon=True).start()
