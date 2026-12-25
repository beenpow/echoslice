"""Settings. Imported first so .env is loaded before anything reads the environment."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

_env_path = BASE_DIR / ".env"
if _env_path.exists():
    load_dotenv(_env_path)  # real environment variables win over .env

DATABASE_URL = os.getenv("DATABASE_URL", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
GEMINI_API_KEY = (
    os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or os.getenv("GENAI_API_KEY") or ""
)

# --- today queue ---
TODAY_LIMIT = 5
REVIEW_PER_DAY = 1        # how many earlier "keep" clips come back each day
KEEP_GRADUATE_AFTER = 3   # a clip kept this many times is not shown again
MIN_UNUSED_NEW = 30       # start a background supply run when fewer unpracticed clips remain

# --- clip shape (seconds, YouTube clock) ---
CLIP_MIN_SEC = 12.0
CLIP_TARGET_SEC = 25.0
CLIP_MAX_SEC = 38.0
CLIP_PROMPT_MAX_SEC = 30.0  # what the model is told; it tends to overshoot
CLIP_LEAD_IN_SEC = 0.3  # captions start slightly after the speech does; begin a little early
CLIP_MIN_WPM = 80.0   # outside this range the timing data is suspect
CLIP_MAX_WPM = 230.0

# --- supply ---
SUPPLY_MODEL = os.getenv("SUPPLY_MODEL", "gemini-2.5-flash")
SUPPLY_PER_TALK = 3
SUPPLY_TIME_BUDGET_SEC = 5 * 60
SUPPLY_RETRY_COOLDOWN_SEC = 6 * 60 * 60  # after a failed run (e.g. YouTube blocks this host)
SUPPLY_PAUSE_SEC = 3.0
GEMINI_DAILY_LIMIT = 50
# From this date on the YouTube upload opens with the same intro as TED's own stream,
# so the clock offset equals TED's intro length (17 of 17 talks measured 2026-12-24;
# talks from 2020-2021 did not match).
TED_INTRO_OFFSET_FROM = "2022-10-01"
TALK_MIN_DURATION_SEC = 4 * 60
TALK_MAX_DURATION_SEC = 25 * 60

LEARNER_PROFILE = (
    "Korean native speaker, upper-intermediate English, living and working in the US. "
    "Practices shadowing daily to improve fluency, rhythm, intonation and natural phrasing."
)
