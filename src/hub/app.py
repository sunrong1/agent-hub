"""最小 HTTP 面 + MCP 面（同进程）。healthz / 评测触发 / MCP tools。"""
import asyncio
import json
import os
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from hub import db as hubdb
from hub import eval_runner
from hub import score
from hub import capability, identity
from hub.adapters.hermes import HermesAdapter, read_default_model


def create_app(db_path: str, internal_token: str, **opts) -> FastAPI:
    conn = hubdb.connect(db_path)
    migrations = opts.get("migrations_dir",
                          str(Path(__file__).resolve().parents[2] / "migrations"))
    hubdb.migrate(conn, migrations)
    capability.ensure_seed(conn)

    mcp_app = None
    if opts.get("enable_mcp"):
        from hub.mcp_face import build_mcp
        mcp_app = build_mcp(conn, opts).streamable_http_app(streamable_http_path="/")

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        # 调度器必须在这里启：FastAPI 一旦传了自定义 lifespan，
        # Starlette 就不再执行 on_event("startup") 处理器（12-08 踩过：
        # 收割/判分/计划/反思/周报等定时作业自 12-06 起从未自动跑过）
        from hub.service import build_scheduler
        scheduler = build_scheduler(
            conn, opts.get("statedb_path", "/root/.hermes/state.db"), opts)
        app.state.scheduler = scheduler
        scheduler.start()
        try:
            if mcp_app is not None:
                async with mcp_app.router.lifespan_context(app):
                    yield
            else:
                yield
        finally:
            scheduler.shutdown(wait=False)

    app = FastAPI(title="agent-hub", lifespan=lifespan)
    if mcp_app is not None:
        app.mount("/mcp", mcp_app)

    app.state.conn = conn
    app.state.opts = opts

    @app.middleware("http")
    async def _mcp_identity_mw(request: Request, call_next):
        # 只对 MCP 面做身份解析；解析失败不阻断（observe），由写工具决定是否拦
        if request.url.path.startswith("/mcp"):
            agent, reason = identity.resolve(
                request.headers.get("authorization"),
                request.headers.get(identity.AGENT_HEADER))
            if agent:
                # P0：finally reset —— SSE/流式长连接复用任务上下文，
                # 不 reset 会让下一个无身份请求继承上一个 agent 的身份（串号越权）。
                tok = identity.set_current_agent(agent)
                try:
                    return await call_next(request)
                finally:
                    identity.reset_current_agent(tok)
            else:
                import logging
                logging.getLogger("hub.identity").warning(
                    "mcp identity unresolved: %s path=%s mode=%s",
                    reason, request.url.path, identity.auth_mode())
        return await call_next(request)

    @app.get("/healthz")
    async def healthz():
        from hub import alerting
        from hub import health
        from hub import projections
        from hub import scheduler_obs
        n = conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0]
        sched = getattr(app.state, "scheduler", None)
        jobs = []
        if sched is not None:
            states = {s["job_id"]: s for s in scheduler_obs.snapshot(conn)}
            for j in sched.get_jobs():
                st = states.get(j.id) or {}
                jobs.append({"id": j.id, "next_run": str(j.next_run_time),
                             "last_success_at": st.get("last_success_at"),
                             "last_failure_at": st.get("last_failure_at"),
                             "missed_runs": st.get("missed_runs"),
                             "missed_total": st.get("missed_total"),
                             "consecutive_failures": st.get("consecutive_failures")})
        return {"ok": True, "eval_runs": n,
                "scheduler": {"running": bool(sched is not None and sched.running),
                              "jobs": jobs},
                "scheduler_jobs": scheduler_obs.snapshot(conn),
                # L5：告警通道自身的健康度。「有告警记录」不等于「告警送出去了」，
                # 这里直接给出 24 小时投递成功率与最近未送达明细。
                "alerts": alerting.stats(conn, since_hours=24),
                "alerts_undelivered": alerting.undelivered(conn, since_hours=24,
                                                           limit=5),
                # L4：投影台账（最近写入是否成功、最近校验是否漂移）
                "projections": projections.state(conn),
                "agents": {"claw": health.latest(conn)}}

    @app.post("/api/v1/eval/run")
    async def eval_run(request: Request):
        if request.headers.get("Authorization") != f"Bearer {internal_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        body = await request.json()
        case_ids = body.get("case_ids") or []
        if not case_ids:
            raise HTTPException(status_code=422, detail="case_ids required")
        hermes_cli = opts.get("hermes_cli", "hermes")
        dm = read_default_model(opts.get("hermes_config", "/root/.hermes/config.yaml"))
        want = [a.strip() for a in
                (os.environ.get("HUB_EVAL_ADAPTERS") or "hermes_dev,hermes_claw").split(",")
                if a.strip()]
        all_adapters = {
            "hermes_dev": HermesAdapter(cli_path=hermes_cli, default_model=dm, name="hermes_dev"),
            "hermes_claw": HermesAdapter(cli_path="/root/.local/bin/hermes", default_model=dm,
                                         ssh_host=opts.get("claw_ssh"),
                                         name="hermes_claw"),
        }
        adapters = {k: v for k, v in all_adapters.items() if k in want}
        if not adapters:
            raise HTTPException(status_code=422,
                                detail="no valid adapters in HUB_EVAL_ADAPTERS=%s" % want)
        batch_id = str(uuid.uuid4())
        results = []
        for cid in case_ids:
            results += await eval_runner.run_case(conn, cid, adapters,
                                                  batch_id=batch_id,
                                                  model=body.get("model"),
                                                  prompt_version=body.get("prompt_version", "v1"))
        return {"batch_id": batch_id, "runs": results}

    @app.post("/api/v1/eval/score")
    async def eval_score(request: Request):
        if request.headers.get("Authorization") != f"Bearer {internal_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        raw = await request.body()
        body = json.loads(raw) if raw else {}
        run_ids = body.get("run_ids") or []
        if run_ids:
            out = [await score.score_run(conn, int(rid)) for rid in run_ids]
        else:
            out = await score.score_pending(conn, limit=int(body.get("limit") or 50))
        return {"results": out}

    @app.post("/api/v1/ingest")
    async def ingest(request: Request):
        if request.headers.get("Authorization") != f"Bearer {internal_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        b = await request.json()
        for k in ("source", "url", "title", "fetched_at"):
            if not b.get(k):
                raise HTTPException(status_code=422, detail=f"{k} required")
        cur = conn.execute(
            "INSERT OR IGNORE INTO ingest_items(source,url,title,fetched_at) VALUES(?,?,?,?)",
            (b["source"], b["url"], b["title"], b["fetched_at"]))
        conn.commit()
        return {"ok": True, "duplicated": cur.rowcount == 0}

    console_token = opts.get("console_token", "")
    console_dir = opts.get("console_dir") or str(
        Path(__file__).resolve().parents[2] / "web" / "dist")

    @app.get("/api/v1/status")
    async def api_status(request: Request):
        # 控制台数据面：只读聚合，单 Bearer token（独立于 internal_token）
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        from hub import console_status
        return console_status.build_status(conn, scheduler=getattr(app.state, "scheduler", None))

    @app.post("/api/v1/proposals/decide")
    async def api_decide_proposal(request: Request):
        # 控制台唯一写入口：反思提案的批准/否决（落 reflections.proposals_json 台账）。
        # 只改 status/时间戳，不改生产配置——人工审批制，不自动生效。
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        try:
            b = await request.json()
        except Exception:
            raise HTTPException(status_code=422, detail="invalid json body")
        b = b or {}
        period = str(b.get("period") or "").strip()
        pid = str(b.get("id") or "").strip()
        decision = str(b.get("decision") or "").strip()
        note = str(b.get("note") or "").strip()
        if not period or not pid or decision not in ("approved", "rejected",
                                                     "implemented", "verified"):
            raise HTTPException(status_code=422,
                                detail="period, id, decision(approved|rejected|implemented|verified) required")
        from hub import proposals
        try:
            if decision in proposals.VALID_PROGRESS:
                return proposals.mark_progress(conn, period, pid, decision, note=note)
            return proposals.decide_proposal(conn, period, pid, decision, note=note)
        except ValueError as e:
            # 找不到 period/提案 → 404；状态流转非法（跳步）→ 409
            raise HTTPException(
                status_code=404 if "not found" in str(e) else 409, detail=str(e))

    @app.get("/api/v1/tunables")
    async def api_tunables(request: Request):
        # P1 受控自改进：白名单策略参数 + 变更台账（只读目录）
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        from hub import tunables
        return {"catalog": tunables.catalog(conn),
                "changes": tunables.list_changes(conn)}

    @app.post("/api/v1/tunables/propose")
    async def api_tunables_propose(request: Request):
        # 提一条参数变更（不生效）：带校验 + shadow 回放 + 基线快照
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        try:
            b = await request.json()
        except Exception:
            raise HTTPException(status_code=422, detail="invalid json body")
        b = b or {}
        name = str(b.get("name") or "").strip()
        reason = str(b.get("reason") or "").strip()
        try:
            value = int(b.get("value"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="value 需为整数")
        from hub import tunables
        try:
            return tunables.propose(conn, name, value, reason)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))

    @app.post("/api/v1/tunables/decide")
    async def api_tunables_decide(request: Request):
        # 批准(生效)/驳回/一键回滚；驳回与回滚必须给理由（12-17 门禁口径）
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")
        try:
            b = await request.json()
        except Exception:
            raise HTTPException(status_code=422, detail="invalid json body")
        b = b or {}
        cid = b.get("id")
        action = str(b.get("action") or "").strip()
        reason = str(b.get("reason") or "").strip()
        if cid is None or action not in ("approve", "reject", "rollback"):
            raise HTTPException(status_code=422,
                                detail="id, action(approve|reject|rollback) required")
        from hub import tunables
        try:
            if action == "approve":
                return tunables.approve(conn, int(cid), actor="user")
            if action == "reject":
                return tunables.reject(conn, int(cid), actor="user", reason=reason)
            return tunables.rollback(conn, int(cid), actor="user", reason=reason)
        except ValueError as e:
            msg = str(e)
            if "not found" in msg:
                raise HTTPException(status_code=404, detail=msg)
            if "reason required" in msg:
                raise HTTPException(status_code=422, detail=msg)
            raise HTTPException(status_code=409, detail=msg)

    def _require_console(request: Request):
        if not console_token or request.headers.get("Authorization") != f"Bearer {console_token}":
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/api/v1/engineering/graph")
    async def api_engineering_graph(request: Request):
        # Engineering Console V1：只读工程知识（架构图 / 模块卡 / ADR / 文档健康）
        _require_console(request)
        from hub import engineering
        try:
            return await asyncio.to_thread(engineering.api_graph, opts)
        except engineering.EngineeringError as e:
            raise HTTPException(status_code=503, detail="%s: %s" % (e.code, e))

    @app.get("/api/v1/engineering/modules")
    async def api_engineering_modules(request: Request):
        _require_console(request)
        from hub import engineering
        try:
            return await asyncio.to_thread(engineering.api_modules, opts)
        except engineering.EngineeringError as e:
            raise HTTPException(status_code=503, detail="%s: %s" % (e.code, e))

    @app.get("/api/v1/engineering/health")
    async def api_engineering_health(request: Request):
        _require_console(request)
        from hub import engineering
        return engineering.latest(conn)

    if Path(console_dir).is_dir():
        from fastapi.staticfiles import StaticFiles
        app.mount("/console", StaticFiles(directory=console_dir, html=True), name="console")

    return app
