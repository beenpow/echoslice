"""
Spot-check talks whose offset was taken from TED's intro length against the
offset measured from YouTube captions. Run locally now and then (one YouTube
request per talk, 30 s apart).

  python scripts/check_offsets.py --n 5
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import ted_api  # noqa: E402
from app.db import DB_PATH, get_conn, init_db  # noqa: E402
from app.supply import TalkRejected, measure_offset  # noqa: E402
from app.yt_offset import YouTubeBlocked  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--fix", action="store_true", help="store the measured offset when it differs")
    args = ap.parse_args()

    print(f"database: {DB_PATH}")
    init_db()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT slug, yt_offset_sec FROM talks WHERE offset_source = 'ted_intro' ORDER BY RANDOM() LIMIT %s",
            (args.n,),
        ).fetchall()
        if not rows:
            print("no talks with offset_source = 'ted_intro'")
            return
        bad = 0
        for r in rows:
            talk = ted_api.fetch_talk(r["slug"])
            try:
                measured = measure_offset(talk)
            except YouTubeBlocked:
                print("YouTube is blocking this machine; try again later")
                break
            except TalkRejected as e:
                print(f"  {r['slug']}: cannot measure ({e})")
                continue
            ok = abs(measured - float(r["yt_offset_sec"])) <= 0.15
            bad += not ok
            print(f"  {'ok ' if ok else 'BAD'} {r['slug']}: stored {r['yt_offset_sec']:.2f}s, YouTube {measured:.2f}s")
            if ok:
                conn.execute("UPDATE talks SET offset_source = 'youtube' WHERE slug = %s", (r["slug"],))
            elif args.fix:
                conn.execute(
                    "UPDATE talks SET yt_offset_sec = %s, offset_source = 'youtube' WHERE slug = %s",
                    (measured, r["slug"]),
                )
                print("      offset corrected; clips of this talk still use the old times")
            conn.commit()
        print(f"mismatches: {bad}")


if __name__ == "__main__":
    main()
