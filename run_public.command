#!/bin/zsh
cd "$(dirname "$0")"
mkdir -p .run

if ! curl -fsS http://127.0.0.1:5055/api/health >/dev/null 2>&1; then
  nohup python3 app.py > .run/flask.log 2>&1 &
  echo $! > .run/flask.pid
  sleep 3
fi

ssh -p 443 -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=accept-new -R 0:127.0.0.1:5055 a.pinggy.io
