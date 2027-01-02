#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$PROJECT_ROOT"

echo "Working directory: $(pwd)"

export env=aliyun

export DISABLE_DAILY_AGENTS="true"
export DISABLE_BACKGROUND_AGENTS="false"
export AGNO_TELEMETRY=false
export AGENT_WORKERS=10

if [ -f ".env" ]; then
    echo "Loading environment variables from .env"
    set -a
    source .env
    set +a
fi

PYTHON_BIN=""
if [ -d ".venv" ]; then
    echo "Activating virtual environment"
    source .venv/bin/activate
    PYTHON_BIN=".venv/bin/python"
fi

if [ -z "$PYTHON_BIN" ] && [ -n "$VIRTUAL_ENV" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
    PYTHON_BIN="$VIRTUAL_ENV/bin/python"
fi
if [ -z "$PYTHON_BIN" ]; then
    PYTHON_BIN="$(command -v python3 || command -v python)"
fi

echo "Using Python: $PYTHON_BIN"

"$PYTHON_BIN" - <<'PYCHECK' >/dev/null 2>&1 || "$PYTHON_BIN" -m pip install -r src/agent/requirements.txt
import pymongo
PYCHECK

mkdir -p src/agent/runner
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"

echo "Stopping existing agent_runner process..."
pkill -f "agent_runner.py" 2>/dev/null || true
sleep 1

if [ "$1" = "--force-clean" ]; then
    echo "Force cleaning ALL locks..."
    "$PYTHON_BIN" - <<'PYCLEAN'
import sys
sys.path.append(".")
from dao.lock import MongoDBLockManager
lock_manager = MongoDBLockManager()
result = lock_manager.locks.delete_many({})
print(f"Force cleaned {result.deleted_count} locks")
PYCLEAN
else
    echo "Cleaning up expired locks..."
    "$PYTHON_BIN" - <<'PYCLEAN'
import sys
sys.path.append(".")
from dao.lock import MongoDBLockManager
from datetime import datetime
lock_manager = MongoDBLockManager()
result = lock_manager.locks.delete_many({"expires_at": {"$lt": datetime.utcnow()}})
print(f"Cleaned {result.deleted_count} expired locks")
PYCLEAN
fi

echo "Starting agent_runner.py in background..."
nohup "$PYTHON_BIN" src/agent/runner/agent_runner.py > src/agent/runner/agent.log 2>&1 &
echo "agent_runner.py PID: $!"

echo "Service started. Tailing log..."
tail -f src/agent/runner/agent.log