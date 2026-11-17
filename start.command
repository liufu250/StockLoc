#!/bin/bash
# macOS 双击启动：优先用仓库里的 .venv，没有再退回系统 python3。
# 首次使用先按 README 的 macOS 一节建好 .venv 并装依赖。
cd "$(dirname "$0")" || exit 1

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="$(command -v python3 || true)"
fi

if [ -z "$PY" ]; then
  echo "找不到 python3。请先安装 Python 3.10+（推荐 3.12）。"
  echo "按任意键关闭…"
  read -r -n 1
  exit 1
fi

exec "$PY" main.py "$@"
