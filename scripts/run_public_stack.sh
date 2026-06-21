#!/bin/zsh
set -e

ROOT="/Users/hehonghu/Documents/足球数据分析自媒体/football-predictor-site"
cd "$ROOT"
mkdir -p .run

if ! curl -fsS http://127.0.0.1:5055/api/health >/dev/null 2>&1; then
  nohup python3 app.py > .run/flask.log 2>&1 &
  echo $! > .run/flask.pid
  sleep 3
fi

echo "Starting Pinggy public tunnel for http://127.0.0.1:5055"
/usr/bin/ssh \
  -p 443 \
  -o ServerAliveInterval=30 \
  -o ExitOnForwardFailure=yes \
  -o StrictHostKeyChecking=accept-new \
  -R 0:127.0.0.1:5055 \
  a.pinggy.io 2>&1 | while IFS= read -r line; do
    echo "$line"
    url=$(printf "%s" "$line" | /usr/bin/sed -nE 's#.*(https://[-a-zA-Z0-9.]+run\.pinggy-free\.link).*#\1#p' | /usr/bin/tail -n 1)
    if [ -n "$url" ]; then
      printf "%s\n" "$url" > "/Users/hehonghu/.football-predictor/public-url.txt"
    fi
  done
