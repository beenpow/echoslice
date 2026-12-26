"""
Fill in the audio-only track URL for talks that do not have one (TED requests only).
The server also does this by itself in the background; this is for doing it in one go.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import DB_PATH, get_conn, init_db  # noqa: E402
from app.supply import resolve_audio_urls  # noqa: E402


def main():
    print(f"database: {DB_PATH}")
    init_db()
    with get_conn() as conn:
        slugs = [r["slug"] for r in conn.execute("SELECT slug FROM talks WHERE audio_url IS NULL ORDER BY slug").fetchall()]
    print(f"{len(slugs)} talk(s) without an audio url")
    print("resolved:", resolve_audio_urls(slugs))


if __name__ == "__main__":
    main()
