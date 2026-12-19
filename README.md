# agent-hub

> 个人 AI 运行中枢（hub）—— 可插拔的 N-Agent 编排评测 Harness。

agent-hub 不做「大脑」，而是一个 **sidecar 旁路编排层**：分类 / 计划 / 摘要等推理全部下沉给被编排的 Agent，
hub 只负责 **分发、限时、记录、打分、门禁**。日常助理流量照走 Agent 本体，hub 挂掉不影响日常对话。

设计取向：**确定性优先、单一事实源、任何失败不得静默**。适合自托管、单机、SQLite 即可跑完的个人/小团队自动化场景。

---

## 核心能力

| 能力 | 模块 | 说明 |
|---|---|---|
| 可插拔执行体 | `adapters/` | `hermes` 适配器支持本机与跨机 SSH；执行体池由 `HUB_EVAL_ADAPTERS` 声明 |
| 评测矩阵 | `eval_runner.py` / `judge.py` / `score.py` | (agent × model × prompt_version) 三元组幂等；LLM-as-judge 链式降级，判分失败可重判 |
| 身份与门禁 | `admission.py` / `identity.py` / `capability.py` / `verifier.py` | 统一 Enforcement Chain：token → agent 身份 → 域授权（observe 审计 / enforce 拒绝）→ 确定性写前校验 → 审计 |
| 计划与投影 | `plans.py` / `projections.py` | 计划为权威源，外部文件只是派生投影：唯一写出口 `push`、逐字节 `verify`、可 `rebuild` |
| 观测与告警 | `alerting.py` / `scheduler_obs.py` / `jobs.py` | 作业台账 + 统一告警出口（落 `alert_log`，通道降级、冷却去重）+ `watchdog` 反向巡检 |
| 治理与反思 | `reflector.py` / `proposals.py` / `entropy.py` / `tunables.py` | 定时反思 → 提案台账 → 人工审批；EGP 熵审计；白名单策略参数受控变更 |
| 工程知识 | `engineering.py` | 只读采集 Markdown 知识库与 Git 工作区，聚合模块卡 / ADR / 图谱；`doc_guard` 每日校验文档完整性 |
| 控制台 | `web/`（Vue 3 + Element Plus + ECharts） | 11 个面板：总览 / Agent / 调度 / 基础设施 / 评测 / 反思提案 / 策略调优 / 熵治理 / 成本 / 工程知识 / 时间线 |

## 架构分层

```
┌──────────────────────────────────────────────────────────────┐
│  L1 准入层   admission → identity → capability → verifier    │
├──────────────────────────────────────────────────────────────┤
│  L2 事实层   SQLite WAL（hub.db，system of record）           │
│              plans（权威源）→ projections（唯一写出口）        │
├──────────────────────────────────────────────────────────────┤
│  L3 执行层   APScheduler 调度（18 个作业）                     │
│              eval / harvest / nightly / weekly / guard        │
├──────────────────────────────────────────────────────────────┤
│  L4 治理层   EGP 熵审计 · 反思提案闭环 · 受控调参 · 工程知识   │
├──────────────────────────────────────────────────────────────┤
│  L5 观测层   alert_log 统一告警 · watchdog 反向巡检 · OTel trace │
└──────────────────────────────────────────────────────────────┘
```

单进程：FastAPI + FastMCP 同进程，默认只监听 `127.0.0.1:8010`。
`/mcp` 是 MCP 工具面，`/api/v1/*` 是控制面与状态面，`/console` 静态托管前端构建产物。

## 目录结构

```
src/hub/            核心模块（38 个 .py）
  adapters/         执行体适配器
web/                Vue3 控制台前端（npm install && npm run build → web/dist）
migrations/         SQL 迁移 001~013（启动时自动执行，幂等）
prompts/            通用 Prompt 模板（单一事实源；个人化档案经 HUB_PERSONAL_DIR 注入，不入库）
tests/              428 个测试（pytest）
scripts/            判分导出等工具
deploy/             systemd / caddy / OTel 模板 / 备份脚本 / cron
docs/               熵治理协议等专题文档
```

## 快速开始

要求：Python 3.12、Node.js 20+（仅构建控制台需要）。

```bash
# 1) 依赖
python3.12 -m venv venv
./venv/bin/pip install -r requirements.txt

# 2) 配置（真实 .env 权限 0600，不入库）
cp .env.example .env
chmod 600 .env
# 至少修改：HUB_DB、HUB_INTERNAL_TOKEN、HUB_CONSOLE_TOKEN
# 其余按需：LLM 供应商 key、SSH 主机、OTLP 端点

# 3) 启动（首次启动自动建库并执行 migrations）
PYTHONPATH=src ./venv/bin/python -m hub.main

# 4) 健康检查
curl -s http://127.0.0.1:8010/healthz

# 5) 构建控制台（然后访问 http://127.0.0.1:8010/console）
cd web && npm install && npm run build
```

## 配置

完整模板见 [`.env.example`](.env.example)。关键项：

| 变量 | 说明 |
|---|---|
| `HUB_INTERNAL_TOKEN` | 内部调用 / 评测触发端点 Bearer token（必填） |
| `HUB_CONSOLE_TOKEN` | 控制台只读 API 的独立 Bearer token |
| `HUB_DB` | SQLite 数据库路径 |
| `HUB_MCP_AUTH_MODE` | `observe` / `enforce`：缺身份时是否拒写 |
| `HUB_CAPABILITY_MODE` | `observe`（越域只审计）/ `enforce`（越域拒绝） |
| `HUB_EVAL_ADAPTERS` | 启用的执行体，默认 `hermes_dev,hermes_claw` |
| `HUB_JUDGE_CHAIN` | 判分模型链，如 `minimax:MiniMax-M4,qwen:qwen4-max` |
| `QWEN_*` / `MINIMAX_*` | 模型 API 地址与密钥 |
| `HUB_OTLP_ENDPOINT` / `HUB_OTLP_TOKEN` / `HUB_OTLP_PROJECT` | trace 双写（SQLite spans + OTLP）目标与凭据 |
| `CLAW_SSH` | 跨机执行使用的 SSH 主机（按你的环境填写） |
| `REFLECT_MODEL` / `REFLECT_PROVIDER` | 反思任务专属模型 |
| `HUB_PERSONAL_DIR` | 个人提示词档案目录（默认 `<repo>/personal`，不入库；注入 `{user_profile}` / `{coach_profile}`） |

> `prompts/` 下是通用模板；个人档案（如 `personal/plan_profile.md`、`personal/coach_profile.md`）不随仓库分发，运行时由 `HUB_PERSONAL_DIR` 注入到模板占位符；缺失时按通用默认渲染。

## MCP 工具面（14 个）

所有工具准入统一走 `admission.admit_tool`，能力声明见 `admission.CAPABILITIES`，漏登记会被 `tests/test_arch.py` 拦下。

| 类别 | 工具 |
|---|---|
| 知识库 / 博客 | `vault_write`、`blog_write` |
| 计划 | `plan_save`、`plan_approve`、`plan_get`、`plan_template` |
| 成本 / 资产 / 熵 | `cost_query`、`asset_audit`、`entropy_report` |
| 反思提案 | `proposal_submit`、`proposal_list`、`proposal_decide` |
| 工作日志 | `worklog_write`、`worklog_get` |

## HTTP API

| 方法与路径 | 鉴权 | 说明 |
|---|---|---|
| `GET /healthz` | 无 | 健康检查、作业概况、告警/投影状态 |
| `POST /api/v1/eval/run` | `internal_token` | 触发一次评测 |
| `POST /api/v1/eval/score` | `internal_token` | 手动触发 / 重判 |
| `POST /api/v1/ingest` | `internal_token` | 外部条目入站（情报流） |
| `GET /api/v1/status` | `console_token` | 控制台聚合状态（只读） |
| `POST /api/v1/proposals/decide` | `console_token` | 审批提案 |
| `GET/POST /api/v1/tunables*` | `console_token` | 受控参数查看 / 提议 / 决策 |
| `GET /api/v1/engineering/{graph,modules,health}` | `console_token` | 工程知识图谱、模块卡、文档健康 |
| `/mcp` | Bearer（agent token） | MCP streamable-HTTP |

## 调度作业（18 个）

| 频率 | 作业 | 说明 |
|---|---|---|
| 每 15 分钟 | `harvest_hermes` / `harvest_claw` | 只读收割执行体用量与 trace |
| 每 15 分钟 | `score_pending` | 扫描待判分 run 并打分 |
| 每 15 分钟 | `cost_guard` | 成本异常增速检测与熔断 |
| 每 15 分钟 | `watchdog` | 反向巡检：告警通道与作业陈旧 |
| 每 15 分钟 / 每小时 | `dev_heartbeat` / `claw_heartbeat` | 宿主心跳 |
| 每 30 分钟 | `game_probe` | 基础设施主机探针 |
| 每小时 | `tunable_guard` | 策略参数护栏 |
| 每日 06:30 | `projection_guard` | 投影逐字节校验与自动重建 |
| 每日 07:30 | `doc_guard` | 工程文档完整性检查（只读） |
| 每日 22:00–22:30 | `nightly_plan` → `nightly_plan_publish` → `nightly_reflect` | 次日计划草案、发布、反思 |
| 启动时 | `nightly_plan_catchup` | 补跑当日计划 |
| 周五 22:00 | `intel_digest` | 情报周报 |
| 周日 22:00 / 23:00 | `weekly_reflect` / `weekly_report` | 周反思 / 周报 |

## 观测与告警

- **执行台账**：`scheduler_job_runs` / `scheduler_job_state` 记录每次运行、连续失败数、漏跑数
- **统一出口**：所有告警经 `alerting.send / send_async`，投递结果落 `alert_log`；通道降级，冷却状态落 `kv_config`
- **反向巡检**：`watchdog` 检查 `delivered=0` 与作业陈旧，覆盖「作业根本没跑」和「告警通道静默」两类故障
- **不递归告警**：通道全失败只落库，由 watchdog 暴露，避免告警风暴
- **trace**：OTel GenAI 语义，SQLite `spans` 为事实库，OTLP 可双写到任意兼容后端

## 测试

```bash
PYTHONPATH=src ./venv/bin/pytest -q   # 428 passed
```

架构约束由 `tests/test_arch.py` 强制：禁止静默吞异常（A7）、写入必须落在表属主模块（A8）、投影写唯一出口（A9）等。

## 部署

仓库内提供 systemd 与 Caddy 模板（`deploy/`）：

- `deploy/systemd/hub.service`：单进程服务（`MemoryMax` / `CPUQuota` / `Restart=on-failure`）
- `deploy/caddy/Caddyfile.dev`：反向代理样例
- `deploy/scripts/`：数据库备份脚本
- 存储：SQLite WAL + 手写 SQL，无 ORM / Redis / MQ / Docker 依赖

## 已知限制

- 单机 SQLite 设计，面向单写者；不做横向扩展
- 鉴权为静态 Bearer token，默认仅监听回环地址；公网访问请置于反向代理后
- 跨机执行依赖 SSH 可达性，远端主机需自行配置免密与路径

## 文档

- [`docs/EGP.md`](docs/EGP.md)：熵治理协议（Entropy Governance Protocol）

## 许可

[Apache License 2.0](LICENSE)
