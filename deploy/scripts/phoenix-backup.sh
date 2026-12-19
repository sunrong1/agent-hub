#!/usr/bin/env bash
set -euo pipefail
D=$(date +%Y%m%d)
python3 -c "import sqlite3; s=sqlite3.connect('file:/opt/phoenix-data/phoenix.db?mode=ro',uri=True); d=sqlite3.connect('/tmp/phx-backup.db'); s.backup(d); d.close(); s.close()"
ssh -o BatchMode=yes -o ConnectTimeout=10 root@game.sunrong.site "mkdir -p /root/backups/phoenix"
scp -o BatchMode=yes -o ConnectTimeout=10 /tmp/phx-backup.db root@game.sunrong.site:/root/backups/phoenix/phoenix-$D.db
ssh -o BatchMode=yes -o ConnectTimeout=10 root@game.sunrong.site "cd /root/backups/phoenix && ls -1 phoenix-*.db | sort | head -n -5 | xargs -r rm --"
rm -f /tmp/phx-backup.db
echo "$(date '+%F %T') backup-ok phoenix-$D.db" >> /root/phoenix-backup.log