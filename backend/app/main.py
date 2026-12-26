from app import config  # noqa: F401  (must be first: loads .env)

import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app import supply
from app.db import DB_PATH, count_unreviewed_clips, get_conn, init_db, reset_db
from app.routers.timeslicer import router as timeslicer_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("echoslice")

LA_TZ = ZoneInfo("America/Los_Angeles")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    log.info(
        "started: gemini key %s, admin token %s",
        "set" if config.GEMINI_API_KEY else "MISSING",
        "set" if config.ADMIN_TOKEN else "MISSING (admin endpoints disabled)",
    )
    yield


app = FastAPI(title="EchoSlice API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "https://echoslicefront.vercel.app",
        "https://timeslicer-rose.vercel.app",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(timeslicer_router)


def require_admin(authorization: str | None = Header(default=None)) -> None:
    if not config.ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="admin endpoints are disabled (ADMIN_TOKEN not set)")
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token.encode(), config.ADMIN_TOKEN.encode()):
        raise HTTPException(status_code=401, detail="invalid admin token")


# ---------- time helpers ----------

def today_str_la() -> str:
    return datetime.now(LA_TZ).strftime("%Y-%m-%d")


def now_str_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def la_day_to_utc_bounds(day_str: str) -> tuple[str, str]:
    y, m, d = map(int, day_str.split("-"))
    start_la = datetime(y, m, d, 0, 0, 0, tzinfo=LA_TZ)
    end_la = start_la + timedelta(days=1)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return start_la.astimezone(timezone.utc).strftime(fmt), end_la.astimezone(timezone.utc).strftime(fmt)


# ---------- today queue ----------

def fetch_today_queue(conn, day: str) -> list:
    return conn.execute(
        """
        SELECT tq.position, tq.kind, c.id, c.video_id, c.start_sec, c.end_sec, c.title,
               c.transcript_json, c.difficulty, c.ai_reason, c.wpm, c.talk_slug,
               t.speaker, t.audio_url, t.yt_offset_sec,
               (SELECT COUNT(*) FROM practices p WHERE p.clip_id = c.id AND p.verdict = 'keep') AS keep_count
        FROM today_queue tq
        JOIN clips c ON c.id = tq.clip_id
        LEFT JOIN talks t ON t.slug = c.talk_slug
        WHERE tq.day = %s
        ORDER BY tq.position ASC
        """,
        (day,),
    ).fetchall()


def today_verdicts(conn, day: str) -> dict[int, str]:
    """Latest verdict given today (LA time) per clip."""
    start_utc, end_utc = la_day_to_utc_bounds(day)
    rows = conn.execute(
        """
        SELECT DISTINCT ON (clip_id) clip_id, verdict
        FROM practices
        WHERE practiced_at >= %s::timestamptz AND practiced_at < %s::timestamptz
        ORDER BY clip_id, practiced_at DESC
        """,
        (start_utc, end_utc),
    ).fetchall()
    return {r["clip_id"]: r["verdict"] for r in rows}


def pick_new_clip_ids(conn, limit: int, exclude_ids: list[int], avoid_video_ids: list[str]) -> list[int]:
    """Random never-practiced clips, one per video where possible."""
    if limit <= 0:
        return []
    rows = conn.execute(
        """
        SELECT id, video_id FROM (
          SELECT DISTINCT ON (c.video_id) c.id, c.video_id
          FROM clips c
          WHERE NOT EXISTS (SELECT 1 FROM practices p WHERE p.clip_id = c.id)
            AND NOT (c.id = ANY(%s))
          ORDER BY c.video_id, RANDOM()
        ) one_per_video
        ORDER BY (video_id = ANY(%s)), RANDOM()
        LIMIT %s
        """,
        (exclude_ids, avoid_video_ids, limit),
    ).fetchall()
    ids = [r["id"] for r in rows]

    if len(ids) < limit:  # fewer videos than slots: allow repeats of a video
        more = conn.execute(
            """
            SELECT c.id FROM clips c
            WHERE NOT EXISTS (SELECT 1 FROM practices p WHERE p.clip_id = c.id)
              AND NOT (c.id = ANY(%s))
            ORDER BY RANDOM() LIMIT %s
            """,
            (exclude_ids + ids, limit - len(ids)),
        ).fetchall()
        ids += [r["id"] for r in more]
    return ids


def pick_review_clips(conn, limit: int, day: str) -> list:
    """Kept clips that have not graduated, longest-unseen first. Never one practiced today."""
    if limit <= 0:
        return []
    start_utc, _ = la_day_to_utc_bounds(day)
    return conn.execute(
        """
        SELECT c.id, c.video_id
        FROM clips c
        JOIN (
          SELECT clip_id,
                 COUNT(*) FILTER (WHERE verdict = 'keep') AS keeps,
                 COUNT(*) FILTER (WHERE verdict = 'skip') AS skips,
                 MAX(practiced_at) AS last_at
          FROM practices GROUP BY clip_id
        ) s ON s.clip_id = c.id
        WHERE s.skips = 0 AND s.keeps < %s AND s.last_at < %s::timestamptz
        ORDER BY s.last_at ASC
        LIMIT %s
        """,
        (config.KEEP_GRADUATE_AFTER, start_utc, limit),
    ).fetchall()


def ensure_stock_async(conn) -> None:
    if count_unreviewed_clips(conn) < config.MIN_UNUSED_NEW:
        supply.trigger_background_supply()


def create_today_queue(conn, day: str, limit: int) -> list:
    review = pick_review_clips(conn, min(config.REVIEW_PER_DAY, limit), day)
    review_ids = [r["id"] for r in review]
    new_ids = pick_new_clip_ids(
        conn,
        limit=max(0, limit - len(review_ids)),
        exclude_ids=review_ids,
        avoid_video_ids=[r["video_id"] for r in review],
    )

    conn.execute("DELETE FROM today_queue WHERE day = %s", (day,))
    pos = 0
    for kind, ids in (("review", review_ids), ("new", new_ids)):
        for cid in ids:
            conn.execute(
                """
                INSERT INTO today_queue (day, position, clip_id, kind) VALUES (%s, %s, %s, %s)
                ON CONFLICT (day, position) DO NOTHING
                """,
                (day, pos, cid, kind),
            )
            pos += 1
    conn.commit()
    return fetch_today_queue(conn, day)


def get_or_create_today(conn, day: str) -> list:
    rows = fetch_today_queue(conn, day)
    if not rows:
        rows = create_today_queue(conn, day, config.TODAY_LIMIT)
    ensure_stock_async(conn)
    missing = sorted({r["talk_slug"] for r in rows if r["talk_slug"] and r["yt_offset_sec"] is not None and not r["audio_url"]})
    supply.resolve_audio_urls_async(missing)
    return rows


def clip_payload(r) -> dict[str, Any]:
    try:
        segments = json.loads(r["transcript_json"]) if r["transcript_json"] else []
    except ValueError:
        segments = []
    # audio-only mode plays TED's own track, whose clock is the YouTube clock minus the offset
    audio = None
    if r["audio_url"] and r["yt_offset_sec"] is not None:
        offset = float(r["yt_offset_sec"])
        audio = {
            "url": r["audio_url"],
            "start": round(max(0.0, r["start_sec"] - offset), 3),
            "end": round(r["end_sec"] - offset, 3),
        }
    return {
        "position": r["position"],
        "id": r["id"],
        "videoId": r["video_id"],
        "startSec": r["start_sec"],
        "endSec": r["end_sec"],
        "title": r["title"],
        "speaker": r["speaker"],
        "kind": r["kind"],
        "difficulty": r["difficulty"],
        "reason": r["ai_reason"],
        "wpm": r["wpm"],
        "keepCount": r["keep_count"],
        "audio": audio,
        "segments": segments,
    }


class PracticeCreate(BaseModel):
    clipId: int
    verdict: str  # 'keep' | 'skip'


class RerollOneRequest(BaseModel):
    position: int


# ---------- endpoints ----------

@app.get("/health")
def health():
    return {"status": "ok", "service": "echoslice-backend"}


@app.get("/db/health")
def db_health():
    return {"db": "ok", "path": str(DB_PATH)}


@app.get("/db/stats")
def db_stats():
    with get_conn() as conn:
        def count(sql: str) -> int:
            return conn.execute(sql).fetchone()[0]

        total_clips = count("SELECT COUNT(*) FROM clips")
        unreviewed = count_unreviewed_clips(conn)
        by_source = {
            r["source"]: r["cnt"]
            for r in conn.execute("SELECT source, COUNT(*) AS cnt FROM clips GROUP BY source").fetchall()
        }
        by_clock = {
            r["clock"]: r["cnt"]
            for r in conn.execute("SELECT clock, COUNT(*) AS cnt FROM clips GROUP BY clock").fetchall()
        }
        return {
            "clips": {"total": total_clips, "practiced": total_clips - unreviewed, "unpracticed": unreviewed},
            "practices": {
                "keep": count("SELECT COUNT(*) FROM practices WHERE verdict = 'keep'"),
                "skip": count("SELECT COUNT(*) FROM practices WHERE verdict = 'skip'"),
            },
            "todayQueue": count("SELECT COUNT(*) FROM today_queue"),
            "geminiCalls": count("SELECT COUNT(*) FROM gemini_calls"),
            "badSlugs": count("SELECT COUNT(*) FROM bad_slugs"),
            "talks": count("SELECT COUNT(*) FROM talks"),
            "clipsBySource": by_source,
            "clipsByClock": by_clock,
            "lastSupplyRun": supply.last_run,
        }


@app.post("/db/reset", dependencies=[Depends(require_admin)])
def reset_database():
    """Deletes ALL data. Irreversible."""
    try:
        result = reset_db()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reset failed: {e}")
    return {"status": "success", "deleted": result["deleted"], "dbPath": str(DB_PATH)}


@app.post("/admin/supply", dependencies=[Depends(require_admin)])
def admin_supply():
    """Start a background supply run (fills unreviewed stock up to MIN_UNUSED_NEW)."""
    return {"started": supply.trigger_background_supply(), "lastRun": supply.last_run}


@app.get("/today")
def get_today_payload():
    day = today_str_la()
    with get_conn() as conn:
        rows = get_or_create_today(conn, day)
        verdicts = today_verdicts(conn, day)
    return {
        "day": day,
        "clips": [clip_payload(r) for r in rows],
        "verdicts": {str(cid): v for cid, v in verdicts.items()},
        "completedClipIds": sorted(verdicts),  # kept for older frontends
        "graduateAfter": config.KEEP_GRADUATE_AFTER,
    }


@app.get("/clips/today")
def get_today_clips() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = get_or_create_today(conn, today_str_la())
    return [clip_payload(r) for r in rows]


@app.get("/clips/{clip_id}/transcript")
def get_clip_transcript_endpoint(clip_id: int):
    with get_conn() as conn:
        clip = conn.execute("SELECT transcript_json FROM clips WHERE id = %s", (clip_id,)).fetchone()
    if not clip:
        raise HTTPException(status_code=404, detail="clip not found")
    try:
        return {"segments": json.loads(clip["transcript_json"]) if clip["transcript_json"] else []}
    except ValueError:
        return {"segments": []}


@app.post("/clips/today/reroll_one")
def reroll_today_one(req: RerollOneRequest):
    day = today_str_la()
    with get_conn() as conn:
        slot = conn.execute(
            "SELECT clip_id, kind FROM today_queue WHERE day = %s AND position = %s",
            (day, req.position),
        ).fetchone()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")
        if slot["kind"] != "new":
            raise HTTPException(status_code=400, detail="Only 'new' slots can be rerolled")

        queued = conn.execute(
            "SELECT c.id, c.video_id FROM today_queue tq JOIN clips c ON c.id = tq.clip_id WHERE tq.day = %s",
            (day,),
        ).fetchall()
        picked = pick_new_clip_ids(
            conn,
            limit=1,
            exclude_ids=[r["id"] for r in queued],
            avoid_video_ids=[r["video_id"] for r in queued],
        )
        if not picked:
            raise HTTPException(status_code=400, detail="No available new clips to reroll")

        conn.execute(
            "UPDATE today_queue SET clip_id = %s WHERE day = %s AND position = %s",
            (picked[0], day, req.position),
        )
        conn.commit()
        ensure_stock_async(conn)

    return {"ok": True, "day": day, "position": req.position, "clipId": picked[0]}


@app.post("/practice")
def create_practice(payload: PracticeCreate):
    if payload.verdict not in ("keep", "skip"):
        raise HTTPException(status_code=400, detail="verdict must be 'keep' or 'skip'")
    with get_conn() as conn:
        if not conn.execute("SELECT id FROM clips WHERE id = %s", (payload.clipId,)).fetchone():
            raise HTTPException(status_code=404, detail="clip not found")
        row = conn.execute(
            "INSERT INTO practices (clip_id, verdict) VALUES (%s, %s) RETURNING id, practiced_at",
            (payload.clipId, payload.verdict),
        ).fetchone()
        ensure_stock_async(conn)
    return {"id": row["id"], "clipId": payload.clipId, "verdict": payload.verdict}
