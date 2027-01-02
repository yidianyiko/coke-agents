#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$PROJECT_ROOT"

echo "Working directory: $(pwd)"

export env=aliyun

if [ -f ".env" ]; then
    echo "Loading environment variables from .env"
    set -a
    source .env
    set +a
fi

if [ -d ".venv" ]; then
    echo "Activating virtual environment"
    source .venv/bin/activate
fi

mkdir -p luoyun/temp
mkdir -p src/connector/ecloud
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"

echo "Stopping existing processes..."
pkill -f "gunicorn.*ecloud_input" 2>/dev/null || true
pkill -f "ecloud_input.py" 2>/dev/null || true
pkill -f "ecloud_output.py" 2>/dev/null || true
sleep 1

PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "Starting ecloud_input.py with Gunicorn..."
nohup "$PYTHON_BIN" -m gunicorn -w 2 -b 0.0.0.0:8080 --log-level info \
    connector.ecloud.ecloud_input:app > src/connector/ecloud/ecloud.log 2>&1 &
echo "ecloud_input.py (Gunicorn) PID: $!"

echo "Starting ecloud_output.py..."
nohup "$PYTHON_BIN" -u src/connector/ecloud/ecloud_output.py >> src/connector/ecloud/ecloud.log 2>&1 &
echo "ecloud_output.py PID: $!"

echo "Services started. Tailing log..."
tail -f src/connector/ecloud/ecloud.log
