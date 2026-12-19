#!/usr/bin/env bash
set -euo pipefail
SIZE_MB=$(du -sm /opt/phoenix-data 2>/dev/null | cut -f1)
DISK_PCT=$(df --output=pcent / | tail -1 | tr -dc '0-9')
LOG=/root/phoenix-watermark.log
if [ "${SIZE_MB:-0}" -ge 5120 ] || [ "${DISK_PCT:-0}" -ge 85 ]; then
  MSG="[Phoenix] 数据 ${SIZE_MB}MB / 磁盘 ${DISK_PCT}% — 该清理旧 project 或扩盘"
  /root/.local/bin/hermes send --to feishu "$MSG" >/dev/null 2>&1 || true
  echo "$(date '+%F %T') WARN $MSG" >> "$LOG"
else
  echo "$(date '+%F %T') ok size=${SIZE_MB}MB disk=${DISK_PCT}%" >> "$LOG"
fi