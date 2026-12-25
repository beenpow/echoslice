# EchoSlice Backend (FastAPI + PostgreSQL)

## Run locally

From the repo root (uses a local PostgreSQL, never production):

```bash
./dev.sh setup   # once
./dev.sh up      # backend :8000, frontend :5173
./dev.sh check   # type check, lint, backend tests
```

## Environment

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `GEMINI_API_KEY` | clip selection |
| `ADMIN_TOKEN` | required for `POST /db/reset` and `POST /admin/supply` (`Authorization: Bearer ...`). Unset = those endpoints are disabled |
| `SUPPLY_MODEL` | optional, default `gemini-2.5-flash` |

`.env` in this folder is loaded automatically; real environment variables win.

## How clips are made

1. `ted_api.py` lists talks and fetches the transcript from TED's GraphQL API.
2. The clock offset (YouTube time = TED time + offset) is stored per talk in `talks`.
   Talks published from `TED_INTRO_OFFSET_FROM` (2022-10-01) on: the offset is the length of
   the intro in TED's own stream, no YouTube request. Older talks: `yt_offset.py` lines the
   TED transcript up with the YouTube captions.
3. `segments.py` groups caption lines into sentences. A clip is always whole sentences.
4. `selector.py` gives Gemini the numbered sentences and validates the ranges it picks.
   A second, blind Gemini call then sees only each passage's text and discards the ones
   a first-time listener could not follow. There is no non-AI substitute: if Gemini is
   unavailable, no clips are made.
5. `supply.py` stores the clip with its transcript, difficulty, reason and words per minute.

The server supplies itself from recent talks only. YouTube blocks caption requests
from cloud hosts and rate-limits home connections, so older talks are added from a
local machine:

```bash
DATABASE_URL='<production url>' venv/bin/python scripts/supply.py --target 60 --include-old
```

`scripts/check_offsets.py` spot-checks intro-based offsets against YouTube (run locally).

`scripts/migrate_clock.py` converts clips created before the offset fix (dry run
unless `--apply`).
