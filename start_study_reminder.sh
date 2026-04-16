#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SESSION_NAME="${SESSION_NAME:-study-reminder}"
CONFIG_PATH="${CONFIG_PATH:-$SCRIPT_DIR/study_reminder.config.json}"
SCRIPT_PATH="${SCRIPT_PATH:-$SCRIPT_DIR/wechat_study_reminder.py}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
LOG_PATH="${LOG_PATH:-$SCRIPT_DIR/study_reminder.log}"

if ! command -v tmux >/dev/null 2>&1; then
  echo "tmux not found in PATH" >&2
  exit 1
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "python executable not found: $PYTHON_BIN" >&2
  exit 1
fi

if [ ! -f "$CONFIG_PATH" ]; then
  echo "config file not found: $CONFIG_PATH" >&2
  exit 1
fi

if [ ! -f "$SCRIPT_PATH" ]; then
  echo "reminder script not found: $SCRIPT_PATH" >&2
  exit 1
fi

if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
  echo "tmux session already running: $SESSION_NAME"
  exit 0
fi

touch "$LOG_PATH"

tmux new-session \
  -d \
  -s "$SESSION_NAME" \
  -c "$SCRIPT_DIR" \
  "$PYTHON_BIN" \
  -u \
  "$SCRIPT_PATH" \
  --config \
  "$CONFIG_PATH" \
  run

PIPE_COMMAND="$(printf 'cat >> %q' "$LOG_PATH")"
tmux pipe-pane -o -t "${SESSION_NAME}:0.0" "$PIPE_COMMAND"

echo "tmux session started: $SESSION_NAME"
