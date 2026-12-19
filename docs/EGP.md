# PAOS Entropy Governance Protocol（EGP 熵治理协议）v1.0

> 2026-12-10 起 PAOS 全体 Agent 与 Hub 共同遵循的系统治理约定。
> EGP 不是一个 Agent，也不是一个新服务——它是横向治理能力，任何新组件的准入标准。

## 0. 为什么需要

系统熵 = 冗余、冲突、过期、失效信息和管理复杂度的积累。它多数发生在系统"正常运行"时：
Agent 每天成功写入知识，却没有去重、更新和过期机制；短期产出越来越多，长期知识库越来越难用。

目标不是零熵，而是**受控熵增 + 持续熵减**：新增复杂度必须带来真实价值，
系统必须具备发现、解释和消除无效复杂度的能力。

## 1. 五类熵模型（观察域，不做万能熵值）

| 编号 | 熵类型 | 典型表现 | 第一版可观察指标 |
|---|---|---|---|
| E1 | Knowledge | 重复/冲突/过期知识 | 熵债台账中 knowledge 类计数 |
| E2 | Context | Session 膨胀、记忆污染 | 暂无数据源，观察 |
| E3 | Workflow | 任务积压、重复、失败重试 | 长期未完成 plans 数 |
| E4 | Agent | Prompt 漂移、Skill 冗余 | 暂无数据源，观察 |
| E5 | System | 架构偏离、自动化失败 | `scheduler_job_runs` 失败率、未解决熵债数 |

## 2. 三层职责分工

| 层 | 承担者 | 职责 | 现有载体 |
|---|---|---|---|
| L1 局部预防 | 每个 Agent | 管好自己的 Session/任务/产出；创建前先查重 | Agent 工作规范 |
| L2 全局审计 | Reflection Hermes（dev 22:30 / claw 22:30+07:00） | 发现跨 Agent 的重复、冲突、漂移；产出结构化改进提案 | `reflector.py`「改进提案」章节 |
| L3 治理基建 | PAOS Hub | 熵债台账、指标、审计、门禁、审批接口 | `proposals.py` / `audit.py` / `identity.py` |
| 人工决策位 | max | 高风险知识变更、架构变更、生产 Prompt 发布 | 微信批准流 |

## 3. 六条核心规则

1. **Create Carefully**：创建新知识、任务、Skill、组件前，先检查是否已存在。
2. **Maintain Locally**：每个 Agent 对自己的上下文、任务和产出负责，不制造垃圾等清洁工。
3. **Preserve Authority**：每类重要事实必须有唯一权威来源（见 §5），其他位置只存引用或摘要。
4. **Detect Globally**：Reflection 定期检查跨 Agent 的重复、冲突和漂移——局部 Agent 看不到全局熵。
5. **Reduce Safely**：所有熵债必须有证据、负责人和处理状态；重要变更必须人工批准。
6. **Learn from Recurrence**：同类问题反复出现时修根因，不做无限重复清理。

## 4. 八条架构不变量（违反即评审不通过）

1. 不重复实现 Agent Runtime。
2. 不为单一功能创建 Agent（先回答：现有 Hermes/Hub 能否完成？）。
3. 不创建没有明确权威性的重复数据源。
4. 不随意增加基础设施（Redis/Kafka/独立 Orchestrator 类）。
5. 不允许 Agent 绕过 Hub 的授权边界（身份门禁 + capability 检查）。
6. 不允许 Reflection 自动发布生产配置变更（只提议，人批准）。
7. 不改变 Vault 原始目录体系；熵减不做大规模自动删除。
8. 新增复杂度必须有可说明的业务收益和退出条件。

## 5. 权威来源表（SSOT）

| 数据类型 | 权威来源 | 其他位置 |
|---|---|---|
| Agent Token 用量 | hermes/claw StateDB（6 列主键上游） | Hub `model_calls` 汇总（收割投影） |
| 评测结果 | Hub SQLite `eval_runs`/`eval_scores` | Reflection 引用 |
| 反思笔记与提案 | Hub SQLite `reflections`（findings_json/proposals_json 单一存储） | Vault 副本（只归档） |
| 计划与审批 | Hub SQLite `plans` | claw 晨间提醒文件（投影） |
| 用户长期知识 | Vault（game，git 管理） | Agent 检索读取 |
| 系统运行状态 | 实际运行环境 | Hub 观测记录/healthz |

## 6. 分级自动化边界

| 操作 | 自动化程度 |
|---|---|
| 识别重复文件 / 检测失效链接 / 统计积压 / 生成冲突候选 | 自动 |
| 提议知识合并 / 生成改进提案 | 自动提议（进台账 pending） |
| 更新权威知识 / 删除原始知识 | **人工批准** |
| 修改生产 Prompt / Skill / 权限 / Agent 配置 / 架构 | **人工批准** |

流程固定为：发现 → 证据与候选 → 人工审批 → 修改/归档 → 验证结果 → 关闭熵债。

## 7. 熵债台账与度量

- 存储：`reflections.proposals_json`（不另建表；评估/发现/审批是不同语义，不塞 eval_runs/plans）。
- 接口：MCP `proposal_list` / `proposal_decide`（均过身份门禁）。
- 每周度量（挂进周反思或 audit）：
  - `E_net(t) = E_new(t) − E_resolved(t)`：连续为正说明治理负担在积累，需查根因。
  - 未解决熵债数（按 severity 分层，不把 10 个 Low 等同 1 个 Critical）。
  - 自动化失败率（`scheduler_job_runs`）、长期未完成 plans 数。
- 熵债字段：id / category(knowledge|context|workflow|agent|system) / description /
  evidence / severity(low|medium|high|critical) / status(pending|approved|rejected) / decided_at。

## 8. 实施状态（2026-12-10）

| 阶段 | 内容 | 状态 |
|---|---|---|
| E0 | 本协议成文；proposals 台账可用（12-09 起有数据）；P0 安全三项（MCP 门禁 + ContextVar reset）修复（13ea69c） | ✅ |
| E1 | 周反思增加「熵审计」小节（E_net、台账分布、失败率、积压 plans）；4 个有数据源指标（entropy.py，确定性统计注入 findings_json.entropy） | ✅ 2026-12-10 |
| E2 | 精简版：只读熵报告 MCP（entropy_report，过读门禁）+ entropy_trend 按周切片趋势（不建表，台账单一存储未被证明不够用前不建 entropy_findings）；task 终态枚举扩展与独立表继续等待数据验证 | ✅ 精简版 2026-12-10 |
