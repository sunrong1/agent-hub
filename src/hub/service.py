"""常驻调度装配器（L3 执行层）。

作业实现与调度声明已迁至 `jobs.py`（`JobSpec` + handler）。本模块只保留三件事：

  1. **装配**：按 `jobs.JOBS` 把作业注册到 AsyncIOScheduler
  2. **统一包装 `_tracked`**：执行台账 + 三项运行指标
     （last_success_at / last_failure_at / missed_runs）+ 超时保护 +
     连续失败告警（走 dev 本机飞书，独立于被监控对象，规约 22）
  3. **启动恢复**：misfire_grace_time + coalesce，漏跑由 missed_runs 记账

线程约定：作业里的 DB 写入要么在事件循环线程（async 作业用主 conn），
要么在作业内自开连接（threadpool 作业用 ctx.open_conn()）——sqlite3 连接
有线程亲和性，12-08 收割作业踩过这个坑。
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from hub import jobs, scheduler_obs
from hub.jobs import NIGHTLY_TIMEOUT, tomorrow_plan_date  # noqa: F401  (对外兼容重导出)

log = logging.getLogger("hub.service")

DEFAULT_JOB_TIMEOUT = 300
DEFAULT_ALERT_AFTER = 2
# 停机后恢复：1 小时内的错过触发会补跑，再久就记为漏跑（missed_runs）
MFIRE_GRACE = 3600


def _db_path_of(conn) -> str:
    """从既有连接反查 hub.db 绝对路径（内存库返回空串）。"""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        if row and len(row) >= 3 and row[2]:
            return row[2]
    except Exception:
        pass
    return ""


def _register(s: AsyncIOScheduler, spec: jobs.JobSpec, func):
    """按 JobSpec.trigger 装配到 scheduler。

    misfire_grace_time / coalesce / max_instances 一律显式传，不依赖 job_defaults——
    job_defaults 在 start() 时才落到 job 上，显式传更可测（test_service 直接读 job 属性）。
    """
    t = dict(spec.trigger)
    kind = t.pop("type")
    common = dict(id=spec.id, coalesce=True, max_instances=1,
                  misfire_grace_time=spec.misfire)
    if kind == "date":
        run_now = bool(t.pop("run_now", False))
        t.pop("misfire", None)
        s.add_job(func, "date", run_date=datetime.now() if run_now else None, **common)
    else:
        s.add_job(func, kind, **t, **common)


def _make_runner(spec: jobs.JobSpec, ctx: jobs.JobContext, tracked):
    """生成无参协程（APScheduler 调用契约，测试也直接 asyncio.run(func())）。"""
    async def runner():
        await tracked(spec, lambda: spec.handler(ctx))
    return runner


def build_scheduler(conn, statedb_path: str, opts=None) -> AsyncIOScheduler:
    opts = opts or {}
    # 12-08 实测根因：裸 AsyncIOScheduler() 的 misfire_grace_time 默认 1s ——
    # 进程在 cron 触发点后 1 秒内重启/错过，该 job 永不补跑（21:30 nightly 静默丢任务）。
    # dev 当天重启 8 次；修法：给足补跑窗口 + 合并同批触发。
    s = AsyncIOScheduler(job_defaults={
        "misfire_grace_time": int(opts.get("misfire_grace_time", MFIRE_GRACE)),
        "coalesce": True,
        "max_instances": 1,
    })
    db_path = opts.get("db_path") or _db_path_of(conn)
    timeout = int(opts.get("job_timeout_sec") or DEFAULT_JOB_TIMEOUT)
    alert_after = int(opts.get("job_alert_after_failures") or DEFAULT_ALERT_AFTER)

    ctx = jobs.JobContext(conn=conn, opts=opts, db_path=db_path,
                          statedb_path=statedb_path)

    async def _notify(level, source, title, body, dedup_key, cooldown_s):
        """告警统一出口（L5）。投递结果落 alert_log，不再只 log.exception。

        改造前：直接调 health.notify_feishu 并 `except Exception: log.exception`——
        通道失败时告警凭空消失，返回值（失败的 target 列表）被完全丢弃。

        用 send_async 而非 send：投递会阻塞在 subprocess 上（hermes send 数十秒），
        同步调用会卡住整个事件循环（MCP 请求、其他作业全部排队）。
        """
        from hub import alerting
        return await alerting.send_async(
            conn, level, source, title, body,
            dedup_key=dedup_key, cooldown_s=cooldown_s, opts=opts)

    async def _tracked(spec, factory):
        """执行作业并落台账/指标；失败按 severity 告警，恢复发通知。

        告警口径（12-14 修）：原来所有作业统一「连续 2 次失败才告警」。
        对 15 分钟的收割作业是 30 分钟，合理；对**周报**是两周——等于永久静默
        （12-13 周报失败一次就是这样没人知道）。现在按 `spec.alert_severity` 分级：
          critical（cron/date，低频）→ 首次失败即告警
          normal  （interval，高频）→ 仍按 alert_after 阈值，避免抖动刷屏
        """
        job_id = spec.id
        started = datetime.now(timezone.utc)
        t0 = time.monotonic()
        status, err = scheduler_obs.OK, None
        budget = int(spec.timeout) if spec.timeout else timeout
        try:
            await asyncio.wait_for(factory(), budget)
        except asyncio.TimeoutError:
            status, err = scheduler_obs.TIMEOUT, "timeout after %ss" % budget
        except Exception as e:
            status, err = scheduler_obs.ERROR, "%s: %s" % (type(e).__name__, e)
        duration_ms = int((time.monotonic() - t0) * 1000)
        try:
            job = s.get_job(job_id)
            trigger = job.trigger if job else None
            state, recovered = scheduler_obs.record(
                conn, job_id, status, started_at=started, duration_ms=duration_ms,
                error=err, trigger=trigger)
        except Exception:
            log.exception("record job state failed job=%s", job_id)
            return
        if status != scheduler_obs.OK:
            log.error("job %s failed status=%s error=%s", job_id, status, err)
            fails = int((state or {}).get("consecutive_failures") or 0)
            critical = spec.alert_severity == "critical"
            threshold = 1 if critical else alert_after
            if fails >= threshold:
                from hub import alerting
                await _notify(
                    alerting.LEVEL_CRITICAL if critical else alerting.LEVEL_WARNING,
                    "job:%s" % job_id,
                    "[hub 作业告警] %s 连续 %d 次失败" % (job_id, fails),
                    "时间: %s\n状态: %s\n错误: %s"
                    % (scheduler_obs._iso(started), status, err),
                    dedup_key="job:%s:failed" % job_id, cooldown_s=3600)
        elif recovered:
            from hub import alerting
            await _notify(
                alerting.LEVEL_INFO, "job:%s" % job_id,
                "[hub 作业恢复] %s 已恢复" % job_id,
                "时间: %s" % scheduler_obs._iso(started),
                dedup_key="job:%s:recovered" % job_id, cooldown_s=0)
        else:
            log.info("job %s ok status=%s duration=%sms", job_id, status, duration_ms)

    for spec in jobs.JOBS:
        if spec.enabled is not None and not spec.enabled(opts):
            log.info("job %s 由 opts 关闭，不注册", spec.id)
            continue
        _register(s, spec, _make_runner(spec, ctx, _tracked))

    log.info("scheduler 装配完成：%d 个作业", len(s.get_jobs()))
    return s
