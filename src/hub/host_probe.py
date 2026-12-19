"""基础设施主机探针（非 hermes agent 宿主）。

与 agent_health 分开存放（host_probes 表）：agent_health 是 hermes 运行时心跳
（控制台「Agent 中心」），host_probes 是基础设施节点探针（控制台「基础设施」）。
game = Vault(mybrain) + 博客仓库宿主；探针只读：SSH 可达 + mybrain git 状态。
不直连 game 的库、不做任何写操作。
"""
from __future__ import annotations

import json
import logging
import shlex
import subprocess
from datetime import datetime, timezone

log = logging.getLogger("hub.host_probe")

HOST_GAME = "game"

_PROBE_PY = """
import json, os, subprocess, datetime
repo = '/root/repos/mybrain'
res = {'repo_exists': os.path.isdir(repo)}
def g(*a):
    try:
        p = subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as e:
        return -1, '', str(e)
if res['repo_exists']:
    rc, out, err = g('status', '--porcelain')
    if rc == 0:
        res['dirty'] = len([l for l in out.splitlines() if l.strip()])
    rc, out, err = g('log', '-1', '--format=%cI')
    if rc == 0:
        res['last_commit_at'] = out
    rc, out, err = g('rev-parse', '--short', 'HEAD')
    if rc == 0:
        res['head'] = out
    rc, out, err = g('rev-parse', '--abbrev-ref', 'HEAD')
    branch = out if rc == 0 and out else 'HEAD'
    rc, out, err = g('rev-list', '--left-right', '--count', 'origin/%s...HEAD' % branch)
    if rc == 0 and out:
        parts = out.split()
        res['behind'] = int(parts[0]); res['ahead'] = int(parts[1])
    try:
        mt = os.path.getmtime(os.path.join(repo, '.git', 'FETCH_HEAD'))
        res['fetch_at'] = datetime.datetime.fromtimestamp(
            mt, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    except Exception:
        pass
print(json.dumps(res, ensure_ascii=False))
"""


def _run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    return p.returncode, p.stdout, p.stderr


def probe_game(opts=None, runner=None):
    """SSH 探测 game：可达性 + mybrain 仓库 git 状态（只读）。"""
    runner = runner or _run
    host = (opts or {}).get("game_ssh", "root@game.sunrong.site")
    remote = "python3 -c " + shlex.quote(_PROBE_PY)
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, remote]
    try:
        rc, out, err = runner(cmd)
    except Exception as e:
        return False, {"reason": "probe_exception",
                       "error": "%s: %s" % (type(e).__name__, e)}
    if rc != 0:
        return False, {"reason": "ssh_failed", "rc": rc,
                       "stderr": (err or "")[:200]}
    try:
        data = json.loads((out or "").strip().splitlines()[-1])
    except Exception:
        return False, {"reason": "unparsable", "stdout": (out or "")[:200]}
    if not data.get("repo_exists"):
        data["note"] = "vault_repo_missing"
    return True, data


def check_game(conn, opts=None, now=None, runner=None):
    """探测 + 落库 host_probes + 防抖告警（口径同 check_claw）。"""
    alive, detail = probe_game(opts, runner=runner)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = conn.execute(
        "SELECT alive, fail_streak FROM host_probes WHERE host=? "
        "ORDER BY id DESC LIMIT 1", (HOST_GAME,)).fetchone()
    streak = 0 if alive else (int(prev[1]) if prev else 0) + 1
    conn.execute(
        "INSERT INTO host_probes(host,checked_at,alive,detail,fail_streak) "
        "VALUES(?,?,?,?,?)",
        (HOST_GAME, ts, 1 if alive else 0,
         json.dumps(detail, ensure_ascii=False), streak))
    conn.commit()
    detail_txt = json.dumps(detail, ensure_ascii=False)
    alert = None
    if not alive and streak >= 2:
        alert = ("[hub 存活告警] game 连续 %d 次探测失败\n"
                 "时间: %s\n原因: %s" % (streak, ts, detail_txt))
    elif alive and prev is not None and int(prev[0]) == 0:
        alert = ("[hub 恢复通知] game 已恢复\n时间: %s\n%s" % (ts, detail_txt))
    return {"alive": alive, "checked_at": ts, "fail_streak": streak,
            "detail": detail, "alert": alert}


def latest(conn, host=HOST_GAME):
    row = conn.execute(
        "SELECT checked_at, alive, fail_streak, detail FROM host_probes "
        "WHERE host=? ORDER BY id DESC LIMIT 1", (host,)).fetchone()
    if not row:
        return None
    return {"checked_at": row[0], "alive": bool(row[1]),
            "fail_streak": int(row[2]), "detail": row[3]}
