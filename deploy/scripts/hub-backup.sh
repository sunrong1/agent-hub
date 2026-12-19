#!/usr/bin/env bash
set -euo pipefail
D=$(date +%Y%m%d)
python3 -c "import sqlite3; s=sqlite3.connect('/opt/hub/hub.db'); d=sqlite3.connect('/tmp/hub-backup.db'); s.backup(d); d.close(); s.close()"
ssh -o BatchMode=yes -o ConnectTimeout=10 root@game.sunrong.site "mkdir -p /root/repos/mybrain/90-Archive/hub-backups"
scp -o BatchMode=yes -o ConnectTimeout=10 /tmp/hub-backup.db root@game.sunrong.site:/root/repos/mybrain/90-Archive/hub-backups/hub-$D.db
ssh -o BatchMode=yes -o ConnectTimeout=10 root@game.sunrong.site "cd /root/repos/mybrain/90-Archive/hub-backups && ls -1 hub-*.db | sort | head -n -3 | xargs -r rm --"
rm -f /tmp/hub-backup.db
echo "$(date '+%F %T') backup-ok hub-$D.db" >> /root/hub-backup.log
