"""
Run a supply pass from this machine against DATABASE_URL.
Talks from TED_INTRO_OFFSET_FROM on need no YouTube request and can be supplied
anywhere (the server does this itself). Older talks need YouTube captions, which
cloud hosts cannot fetch: run this locally with --include-old for those.

  python scripts/supply.py                # fill up to MIN_UNUSED_NEW
  python scripts/supply.py --target 60
  python scripts/supply.py --include-old     # also talks before TED_INTRO_OFFSET_FROM (asks YouTube)
  python scripts/supply.py --slug simon_sinek_how_great_leaders_inspire_action
"""

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.db import DB_PATH, get_conn, init_db  # noqa: E402
from app.supply import run_supply, supply_talk  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=config.MIN_UNUSED_NEW)
    ap.add_argument("--slug", help="supply one specific talk")
    ap.add_argument("--minutes", type=float, default=20.0)
    ap.add_argument("--include-old", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(f"database: {DB_PATH}")
    init_db()
    with get_conn() as conn:
        if args.slug:
            print("inserted:", supply_talk(conn, args.slug, config.SUPPLY_PER_TALK))
        else:
            print(run_supply(conn, args.target, time_budget_sec=args.minutes * 60, include_old=args.include_old))


if __name__ == "__main__":
    main()
