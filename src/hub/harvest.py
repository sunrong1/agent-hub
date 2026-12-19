"""成本收割：只读选手源库，幂等去重。

两个源：
  1) dev 本机 hermes state.db（HERMES_STATEDB）
  2) claw 远端 hermes state.db（2026-12-08 用户授权：hub 对 claw 有只读采集权；
     采集方式 = SSH 执行只读查询脚本，源库以 mode=ro 打开，不做任何写入）

源表 session_model_usage 的列在不同 hermes 版本上有差异，因此按
PRAGMA table_info 取交集动态选列，不能写死 SELECT 列表。

口径修正（2026-12-08 实测）：
  · dev 侧 agent 原硬编码 'hermes'，与 spans.agent_name 的 hermes_dev/hermes_claw
    不一致，本版统一为 hermes_dev；claw 侧写 hermes_claw。
  · cache_read / cache_write / reasoning 三个 token 维度此前没落库，
    而 claw 上 cache_read 是 input 的 14 倍，漏掉会严重低估成本，本版补齐。
  · 成本单价仍为 0：上游 hermes cost_status='unknown'、pricing_version 为空，
    缺的是价格表而不是 token（价格修复属 P1，不在本版）。
"""
import json
import logging
import shlex
import sqlite3
import subprocess
from hub import trace
from datetime import datetime, timezone

log = logging.getLogger("hub.harvest")

# session_model_usage 中我们关心的列（按源库实际可用性取交集）
USAGE_FIELDS = (
    "session_id",
    "model",
    "billing_provider",
    "billing_base_url",
    "billing_mode",
    "task",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "estimated_cost_usd",
    "cost_status",
    "last_seen",
)

DEV_SOURCE = "hermes_statedb"
CLAW_SOURCE = "hermes_statedb_claw"
DEV_AGENT = "hermes_dev"
CLAW_AGENT = "hermes_claw"


def _iso_epoch(v):
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def _available_columns(src, table):
    return {r[1] for r in src.execute("PRAGMA table_info(%s)" % table)}


def _row_ref(r):
    """稳定去重键，对齐上游 session_model_usage 主键中有值的区分维度。

    上游主键6列(session,model,billing_provider,billing_base_url,billing_mode,task)，
    其中 billing_mode 全空不入键。同 session+model 多行是【合法 task 分桶】
    (主任务/compression/background_review…)，各自独立累计，绝不能合并。
    """
    return "%s:%s:%s:%s:%s" % (
        r.get("session_id") or "", r.get("model") or "",
        r.get("billing_provider") or "", r.get("billing_base_url") or "",
        r.get("task") or "")


def _insert_usage(conn, rows, source, agent):
    """UPSERT 累计快照：一个桶(键)永远一行，值为该桶最新累计快照。

    2026-12-11 修复（ChatGPT 方案 §8.5 纠偏）：方案建议 session+model 合并是错的
    ——会错杀 task 分桶、丢失用量。正确键含 task/base_url/provider。同桶重复收割
    UPSERT 覆盖旧值；WHERE 守卫保证数据没变时不写（幂等，返回0）。
    """
    n = 0
    for r in rows:
        ref = _row_ref(r)
        cur = conn.execute(
            "INSERT INTO model_calls(source,source_ref,agent,provider,model,"
            "prompt_tokens,completion_tokens,cache_read_tokens,cache_write_tokens,"
            "reasoning_tokens,cost_estimate,cost_currency,cost_status,called_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source,source_ref) DO UPDATE SET "
            "agent=excluded.agent, "
            "prompt_tokens=excluded.prompt_tokens, "
            "completion_tokens=excluded.completion_tokens, "
            "cache_read_tokens=excluded.cache_read_tokens, "
            "cache_write_tokens=excluded.cache_write_tokens, "
            "reasoning_tokens=excluded.reasoning_tokens, "
            "cost_estimate=excluded.cost_estimate, "
            "cost_status=excluded.cost_status, called_at=excluded.called_at "
            "WHERE model_calls.prompt_tokens IS NOT excluded.prompt_tokens "
            "OR model_calls.completion_tokens IS NOT excluded.completion_tokens "
            "OR model_calls.cache_read_tokens IS NOT excluded.cache_read_tokens "
            "OR model_calls.cost_status IS NOT excluded.cost_status",
            (source, ref, agent, r.get("billing_provider") or "unknown",
             r.get("model") or "unknown", r.get("input_tokens"), r.get("output_tokens"),
             r.get("cache_read_tokens"), r.get("cache_write_tokens"),
             r.get("reasoning_tokens"), r.get("estimated_cost_usd"), "USD",
             r.get("cost_status"), _iso_epoch(r.get("last_seen"))))
        n += cur.rowcount
        if cur.rowcount:
            # span 同步覆盖：Phoenix 里的 token 与 hub.db 最新快照一致。
            trace.record_harvest_span(
                conn, source_ref=ref, agent=agent,
                model=r.get("model") or "unknown",
                input_tokens=r.get("input_tokens"),
                output_tokens=r.get("output_tokens"),
                source=source, called_at=_iso_epoch(r.get("last_seen")))
    conn.commit()
    return n


def harvest_hermes(conn, statedb_path: str) -> int:
    """收割 dev 本机 hermes state.db。"""
    src = sqlite3.connect("file:%s?mode=ro" % statedb_path, uri=True)
    src.row_factory = sqlite3.Row
    cols = _available_columns(src, "session_model_usage")
    want = [c for c in USAGE_FIELDS if c in cols]
    if not want:
        src.close()
        raise RuntimeError(
            "harvest: source table session_model_usage lacks expected columns")
    rows = [dict(r) for r in src.execute(
        "SELECT %s FROM session_model_usage" % ",".join(want))]
    src.close()
    return _insert_usage(conn, rows, source=DEV_SOURCE, agent=DEV_AGENT)


def _run(cmd, timeout=60):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       errors="replace")
    return p.returncode, p.stdout, p.stderr


def _claw_script(statedb_path):
    """远端只读查询脚本：mode=ro 打开源库，输出 usage 行 JSON。"""
    return (
        "import json,sqlite3;"
        "c=sqlite3.connect('file:%s?mode=ro',uri=True);"
        "c.row_factory=sqlite3.Row;"
        "cols={r[1] for r in c.execute('PRAGMA table_info(session_model_usage)')};"
        "want=[x for x in %r if x in cols];"
        "print('[]' if not want else json.dumps([dict(r) for r in c.execute("
        "'SELECT '+','.join(want)+' FROM session_model_usage')]))"
        % (statedb_path, USAGE_FIELDS)
    )


def harvest_claw(conn, opts, runner=None) -> int:
    """经 SSH 只读采集 claw 侧 hermes state.db。

    只读边界：远端只执行 SELECT，源库以 mode=ro 打开，hub 不在 claw 上写任何文件。
    SSH 失败视为作业失败（由调度层记录并告警），不静默吞掉。
    """
    runner = runner or _run
    host = opts.get("claw_ssh") or "root@claw.sunrong.site"
    statedb = opts.get("claw_statedb_path") or "/root/.hermes/state.db"
    remote = "python3 -c " + shlex.quote(_claw_script(statedb))
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote]
    rc, out, err = runner(cmd)
    if rc != 0:
        raise RuntimeError("claw harvest ssh failed rc=%s: %s"
                           % (rc, (err or "").strip()[-200:]))
    rows = None
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if not line.startswith("["):
            continue
        try:
            rows = json.loads(line)
            break
        except ValueError:
            continue
    if rows is None:
        raise RuntimeError("claw harvest: unparsable payload")
    return _insert_usage(conn, rows, source=CLAW_SOURCE, agent=CLAW_AGENT)
