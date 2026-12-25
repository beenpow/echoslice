"""
Seed the LOCAL dev database with clips from the old SQLite snapshot
(backend/echoslice.db). Refuses to run against a non-local DATABASE_URL.
"""

import os
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

url = os.getenv("DATABASE_URL", "")
if "127.0.0.1" not in url and "localhost" not in url:
    sys.exit("seed_local.py only runs against a local DATABASE_URL")

from app.db import get_conn, init_db  # noqa: E402


def main():
    init_db()
    src = sqlite3.connect(BACKEND / "echoslice.db")
    rows = src.execute(
        "SELECT video_id, start_sec, end_sec, title, talk_slug, source FROM clips ORDER BY id"
    ).fetchall()

    with get_conn() as conn:
        if "--wipe" in sys.argv:
            conn.execute(
                "TRUNCATE TABLE practices, reviews, today_queue, clips, gemini_calls, bad_slugs RESTART IDENTITY"
            )
        for r in rows:
            conn.execute(
                """
                INSERT INTO clips (video_id, start_sec, end_sec, title, talk_slug, source)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (video_id, start_sec, end_sec) DO NOTHING
                """,
                r,
            )
        total = conn.execute("SELECT COUNT(*) FROM clips").fetchone()[0]
    print(f"seeded: {len(rows)} source rows, {total} clips in local DB")


if __name__ == "__main__":
    main()
