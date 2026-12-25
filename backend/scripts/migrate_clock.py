"""
Move legacy clips (window chosen on TED's clock, clock='ted') onto the YouTube
clock and snap them to whole sentences. Also stores the transcript with each clip.

Dry run by default; pass --apply to write. Run from a machine that can reach
YouTube captions (not a cloud host).
"""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import DB_PATH, get_conn, init_db  # noqa: E402
from app.segments import make_window, overlaps, snap_legacy_window  # noqa: E402
from app.supply import TalkRejected, load_talk  # noqa: E402
from app.yt_offset import YouTubeBlocked  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument(
        "--retire-unpracticed", action="store_true",
        help="delete legacy clips that were never practiced instead of converting them "
             "(their passages were chosen by the old random-window method)",
    )
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    print(f"database: {DB_PATH}   mode: {'APPLY' if args.apply else 'dry run'}")
    init_db()
    with get_conn() as conn:
        clips = conn.execute(
            """
            SELECT c.id, c.video_id, c.start_sec, c.end_sec, c.talk_slug, c.title,
                   EXISTS (SELECT 1 FROM practices p WHERE p.clip_id = c.id) AS reviewed
            FROM clips c WHERE c.clock = 'ted' ORDER BY c.talk_slug, c.start_sec
            """
        ).fetchall()
        print(f"{len(clips)} legacy clip(s)")

        if args.retire_unpracticed:
            retire = [c for c in clips if not c["reviewed"]]
            clips = [c for c in clips if c["reviewed"]]
            print(f"retiring {len(retire)} never-practiced legacy clip(s); converting {len(clips)} with history")
            if args.apply and retire:
                ids = [c["id"] for c in retire]
                conn.execute("DELETE FROM today_queue WHERE clip_id = ANY(%s)", (ids,))
                conn.execute("DELETE FROM clips WHERE id = ANY(%s)", (ids,))
                # today's list lost entries: let the app build a fresh one
                conn.execute(
                    "DELETE FROM today_queue WHERE day = to_char(NOW() AT TIME ZONE 'America/Los_Angeles', 'YYYY-MM-DD')"
                )
                conn.commit()

        by_slug: dict[str, list] = {}
        for c in clips:
            by_slug.setdefault(c["talk_slug"] or "", []).append(c)

        moved = failed = 0
        for slug, rows in by_slug.items():
            if not slug:
                print(f"  (no talk_slug) {len(rows)} clip(s): cannot migrate")
                failed += len(rows)
                continue
            try:
                m = load_talk(conn, slug)
            except TalkRejected as e:
                print(f"  {slug}: cannot migrate ({e}), {len(rows)} clip(s) left as is")
                failed += len(rows)
                continue
            except YouTubeBlocked:
                print("  YouTube is blocking caption requests from this machine. Stopping; run again later.")
                print("  (already migrated clips are kept, the rest stay as they were)")
                break
            if m.talk.video_id != rows[0]["video_id"]:
                print(f"  {slug}: YouTube id changed, {len(rows)} clip(s) left as is")
                failed += len(rows)
                continue

            print(f"  {slug}: offset {m.offset_sec:+.2f}s")
            placed = [
                (float(r["start_sec"]), float(r["end_sec"]))
                for r in conn.execute(
                    "SELECT start_sec, end_sec FROM clips WHERE video_id = %s AND clock = 'youtube'",
                    (m.talk.video_id,),
                ).fetchall()
            ]
            for c in rows:
                old_s, old_e = float(c["start_sec"]), float(c["end_sec"])
                rng = snap_legacy_window(m.cues, m.sentences, old_s + m.offset_sec, old_e + m.offset_sec)
                w = make_window(m.cues, m.sentences, *rng) if rng else None
                why = None
                if w is None:
                    why = "crosses applause/music or has no whole-sentence window"
                elif any(overlaps(w.start, w.end, a, b) for a, b in placed):
                    why = "would overlap another clip"
                if why:
                    failed += 1
                    if c["reviewed"]:
                        # keep review history: shift the clock only
                        s2, e2 = old_s + m.offset_sec, old_e + m.offset_sec
                        segs = [
                            {"start": q.start, "end": q.end, "text": q.text}
                            for q in m.cues if q.end > s2 and q.start < e2 and q.kind != "break"
                        ]
                        print(f"    #{c['id']} {old_s:.0f}-{old_e:.0f}: {why}; has practice history, so only shifted to {s2:.2f}-{e2:.2f}")
                        if args.apply:
                            conn.execute(
                                "UPDATE clips SET start_sec = %s, end_sec = %s, transcript_json = %s, clock = 'youtube' WHERE id = %s",
                                (s2, e2, json.dumps(segs), c["id"]),
                            )
                            conn.commit()
                    else:
                        print(f"    #{c['id']} {old_s:.0f}-{old_e:.0f}: {why}; never practiced, so DELETED")
                        if args.apply:
                            conn.execute("DELETE FROM today_queue WHERE clip_id = %s", (c["id"],))
                            conn.execute("DELETE FROM clips WHERE id = %s", (c["id"],))
                            conn.commit()
                    continue
                placed.append((w.start, w.end))
                moved += 1
                print(
                    f"    #{c['id']} {old_s:.0f}-{old_e:.0f} -> {w.start:.2f}-{w.end:.2f} "
                    f"({w.duration:.1f}s, {w.wpm:.0f} wpm){' [practiced]' if c['reviewed'] else ''}"
                )
                print(f"       starts: {w.segments[0]['text'][:70]!r}")
                print(f"       ends:   {w.segments[-1]['text'][:70]!r}")
                if args.apply:
                    conn.execute(
                        """
                        UPDATE clips SET start_sec = %s, end_sec = %s, transcript_json = %s,
                               wpm = %s, clock = 'youtube', title = %s
                        WHERE id = %s
                        """,
                        (w.start, w.end, json.dumps(w.segments), w.wpm, m.talk.title, c["id"]),
                    )
                    conn.commit()

        if args.apply:
            # slugs blocked only because the old extractor could not find the YouTube id
            n = conn.execute("DELETE FROM bad_slugs WHERE reason = 'no_youtube_id'").rowcount
            conn.commit()
            print(f"unblocked {n} slug(s) that were blocked by the broken YouTube-id lookup")

        print(f"\nmigrated cleanly: {moved}   shifted-only or deleted: {failed}" + ("" if args.apply else "   (dry run, nothing written)"))


if __name__ == "__main__":
    main()
