"""Today-queue rules against a real PostgreSQL. Runs only on a database whose name ends in _test."""

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL", "").endswith("_test"), reason="needs a *_test database"
)


@pytest.fixture()
def conn():
    from app.db import get_conn, init_db

    init_db()
    with get_conn() as c:
        c.execute("TRUNCATE TABLE practices, reviews, today_queue, clips, talks RESTART IDENTITY CASCADE")
        for i in range(1, 13):
            c.execute(
                "INSERT INTO clips (video_id, start_sec, end_sec, title, clock) VALUES (%s, %s, %s, %s, 'youtube')",
                (f"vid{(i + 1) // 2}", 10.0 * i, 10.0 * i + 25, f"clip {i}"),  # two clips per video
            )
        c.commit()
        yield c


def practice(conn, clip_id, verdict, days_ago):
    conn.execute(
        "INSERT INTO practices (clip_id, verdict, practiced_at) VALUES (%s, %s, NOW() - %s * INTERVAL '1 day')",
        (clip_id, verdict, days_ago),
    )
    conn.commit()


def queue(conn):
    from app import config
    from app.main import create_today_queue, today_str_la

    rows = create_today_queue(conn, today_str_la(), config.TODAY_LIMIT)
    return [(r["id"], r["kind"]) for r in rows]


def test_all_new_when_nothing_kept(conn):
    q = queue(conn)
    assert len(q) == 5 and all(kind == "new" for _, kind in q)


def test_new_clips_come_from_different_videos(conn):
    ids = [i for i, _ in queue(conn)]
    videos = {(i + 1) // 2 for i in ids}
    assert len(videos) == 5


def test_one_kept_clip_returns_oldest_first(conn):
    practice(conn, 1, "keep", 3)
    practice(conn, 2, "keep", 9)
    q = queue(conn)
    assert q[0] == (2, "review")
    assert [kind for _, kind in q].count("review") == 1
    assert 1 not in [i for i, _ in q] and len(q) == 5


def test_skipped_clip_never_returns(conn):
    practice(conn, 3, "skip", 5)
    practice(conn, 4, "keep", 8)
    practice(conn, 4, "skip", 2)  # kept once, later skipped
    for _ in range(5):
        ids = [i for i, _ in queue(conn)]
        assert 3 not in ids and 4 not in ids


def test_clip_graduates_after_three_keeps(conn):
    for d in (30, 20, 10):
        practice(conn, 5, "keep", d)
    practice(conn, 6, "keep", 4)
    practice(conn, 6, "keep", 2)
    q = queue(conn)
    assert (6, "review") in q
    assert 5 not in [i for i, _ in q]


def test_clip_kept_today_is_not_todays_review(conn):
    practice(conn, 7, "keep", 0)
    assert 7 not in [i for i, _ in queue(conn)]


def test_practiced_clips_are_not_new_stock(conn):
    from app.db import count_unreviewed_clips

    practice(conn, 8, "keep", 1)
    practice(conn, 9, "skip", 1)
    assert count_unreviewed_clips(conn) == 10


def test_old_ratings_are_carried_over(conn):
    from app.db import migrate_db

    conn.execute("TRUNCATE TABLE practices")
    for clip_id, score in ((1, 5), (2, 3), (3, 2), (4, 1)):
        conn.execute(
            "INSERT INTO reviews (clip_id, score, reviewed_at, next_review_at) VALUES (%s, %s, %s, %s)",
            (clip_id, score, "2026-06-11T04:36:48Z", "2026-06-25T04:36:48Z"),
        )
    conn.commit()
    migrate_db(conn)
    rows = conn.execute("SELECT clip_id, verdict FROM practices ORDER BY clip_id").fetchall()
    assert [(r["clip_id"], r["verdict"]) for r in rows] == [(1, "keep"), (2, "keep"), (3, "skip"), (4, "skip")]
    migrate_db(conn)  # second run must not duplicate
    assert conn.execute("SELECT COUNT(*) FROM practices").fetchone()[0] == 4
