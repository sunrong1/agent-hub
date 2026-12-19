#!/usr/bin/env bash
set -euo pipefail
REPO=/root/repos/sunrong1.github.io
LOG=/root/blog-sync.log
alert() {
  local msg="[blog-sync] $1" i sent=0
  echo "$(date "+%F %T") ALERT $msg" >> "$LOG"
  for i in 1 2 3; do
    # 个人微信出口 = claw Hermes 的 weixin home channel（OpenClaw 企微链路已随其停用失效）
    if printf '%s' "$msg" | ssh -o BatchMode=yes -o ConnectTimeout=8 root@claw.sunrong.site \
        '/root/.local/bin/hermes send --to weixin -q' >/dev/null 2>&1; then
      sent=1
      break
    fi
    sleep 3
  done
  if [ "$sent" = "1" ]; then
    echo "$(date "+%F %T") ALERT_SENT ok" >> "$LOG"
  else
    echo "$(date "+%F %T") ALERT_SEND_FAILED $msg" >> "$LOG"
  fi
}
cd "$REPO"
B=$(git branch --show-current)
PULLED=0
for i in 1 2 3; do
  git pull --rebase --autostash origin "$B" && { PULLED=1; break; }
  sleep 5
done
[ "$PULLED" = "1" ] || { alert "pull三次失败，需人工处理"; exit 1; }
if [ -n "$(git ls-files -u)" ] || [ -n "$(git stash list)" ] || git grep -l "^<<<<<<< " >/dev/null 2>&1; then
  alert "合并冲突或残留stash，已中止自动提交，需人工处理"; exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
  git add -A
  git commit -m "auto sync: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  PUSHED=0
  for i in 1 2 3; do
    git push origin "$B" && { PUSHED=1; break; }
    sleep 5
  done
  [ "$PUSHED" = "1" ] || { alert "push三次失败，检查凭据或网络"; exit 1; }
  echo "$(date "+%F %T") synced" >> "$LOG"
else
  echo "$(date "+%F %T") no changes" >> "$LOG"
fi
