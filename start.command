#!/bin/zsh
cd "$(dirname "$0")"

URL="http://127.0.0.1:5055"

if lsof -iTCP:5055 -sTCP:LISTEN >/dev/null 2>&1; then
  open "$URL"
  echo "网站已经在运行：$URL"
  exit 0
fi

if ! python3 -c "import flask, requests" >/dev/null 2>&1; then
  echo "正在安装运行依赖..."
  python3 -m pip install -r requirements.txt
fi

open "$URL"
python3 app.py
