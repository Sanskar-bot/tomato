#!/bin/sh
# One deployable, two processes. If either stops, exit so the host restarts both.
python -m app.dispatch.worker & W=$!
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" & S=$!
while kill -0 $W 2>/dev/null && kill -0 $S 2>/dev/null; do sleep 2; done
exit 1
