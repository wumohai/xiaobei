#!/usr/bin/env bash
# publish-center.sh — 多平台内容发布中心顶层 wrapper（薄转发）
# 让 main agent 用 `publish-center <cmd>` 走 PATH，不拼接脚本路径。
set -euo pipefail
SELF="${BASH_SOURCE[0]}"
while [ -L "$SELF" ]; do SELF="$(readlink -f "$SELF")"; done
SCRIPT_DIR="$(cd "$(dirname "$SELF")" && pwd)"
export PYTHONUTF8=1
exec python3 "$SCRIPT_DIR/scripts/publish_center.py" "$@"
