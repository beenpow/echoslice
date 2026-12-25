#!/usr/bin/env bash
# Local dev helper. Uses a local PostgreSQL (never the production Neon DB).
#   ./dev.sh setup     one-time: python deps, node deps, local DB, seed clips
#   ./dev.sh up        start DB + backend (:8000) + frontend (:5173)
#   ./dev.sh down      stop everything started by `up`
#   ./dev.sh check     tsc + eslint + python compile + backend tests
#   ./dev.sh psql      open a SQL shell on the local DB
#   ./dev.sh reseed    wipe the local DB and load the legacy seed clips again
#   ./dev.sh py ...    run backend python against the local DB (e.g. py scripts/supply.py --target 10)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
PG_DATA="$ROOT/backend/.pgdata"
PG_PORT="${PG_PORT:-5433}"
RUN_DIR="$ROOT/.dev"
PY="$ROOT/backend/venv/bin/python"
DEV_DB="${DEV_DB:-echoslice}"  # e.g. DEV_DB=echoslice_prodcopy ./dev.sh up
export DATABASE_URL="postgresql://echoslice@127.0.0.1:$PG_PORT/$DEV_DB"
export ADMIN_TOKEN="${ADMIN_TOKEN:-local-dev-token}"

db_start() {
  if [ ! -d "$PG_DATA" ]; then
    "$PG_BIN/initdb" -D "$PG_DATA" -U echoslice --auth=trust -E UTF8 >/dev/null
  fi
  if ! "$PG_BIN/pg_isready" -q -h 127.0.0.1 -p "$PG_PORT"; then
    "$PG_BIN/pg_ctl" -D "$PG_DATA" -l "$PG_DATA/server.log" \
      -o "-p $PG_PORT -c listen_addresses=127.0.0.1" -w start >/dev/null
  fi
  "$PG_BIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U echoslice -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname='echoslice'" | grep -q 1 ||
    "$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U echoslice echoslice
}

db_stop() {
  [ -d "$PG_DATA" ] && "$PG_BIN/pg_ctl" -D "$PG_DATA" -m fast stop >/dev/null 2>&1 || true
}

stop_pid() {
  local f="$RUN_DIR/$1.pid"
  [ -f "$f" ] || return 0
  local pid; pid="$(cat "$f")"
  pkill -P "$pid" 2>/dev/null || true
  kill "$pid" 2>/dev/null || true
  rm -f "$f"
}

case "${1:-}" in
  setup)
    [ -x "$PY" ] || python3 -m venv "$ROOT/backend/venv"
    "$PY" -m pip install -q -r "$ROOT/backend/requirements.txt" -r "$ROOT/backend/requirements-dev.txt"
    (cd "$ROOT/frontend" && npm install --no-fund --no-audit)
    db_start
    (cd "$ROOT/backend" && "$PY" scripts/seed_local.py)
    ;;
  up)
    mkdir -p "$RUN_DIR"
    db_start
    stop_pid backend; stop_pid frontend
    (cd "$ROOT/backend" && nohup "$PY" -m uvicorn app.main:app --reload \
      --host 127.0.0.1 --port 8000 >"$RUN_DIR/backend.log" 2>&1 & echo $! >"$RUN_DIR/backend.pid")
    (cd "$ROOT/frontend" && nohup npm run dev -- --host 127.0.0.1 --port 5173 --strictPort \
      >"$RUN_DIR/frontend.log" 2>&1 & echo $! >"$RUN_DIR/frontend.pid")
    echo "backend  http://127.0.0.1:8000  (log: .dev/backend.log)"
    echo "frontend http://127.0.0.1:5173  (log: .dev/frontend.log)"
    ;;
  down)
    stop_pid backend; stop_pid frontend; db_stop
    ;;
  check)
    (cd "$ROOT/frontend" && npx tsc -b && npx eslint . || true)
    "$PY" -m compileall -q "$ROOT/backend/app" "$ROOT/backend/scripts"
    db_start
    "$PG_BIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U echoslice -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='echoslice_test'" | grep -q 1 ||
      "$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U echoslice echoslice_test
    (cd "$ROOT/backend" && DATABASE_URL="postgresql://echoslice@127.0.0.1:$PG_PORT/echoslice_test" "$PY" -m pytest -q tests)
    ;;
  py)
    db_start
    shift
    cd "$ROOT/backend" && exec "$PY" "$@"
    ;;
  psql)
    db_start
    shift
    exec "$PG_BIN/psql" "$DATABASE_URL" "$@"
    ;;
  reseed)
    db_start
    (cd "$ROOT/backend" && "$PY" scripts/seed_local.py --wipe)
    ;;
  *)
    sed -n '2,9p' "$0"; exit 1
    ;;
esac
