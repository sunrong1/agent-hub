<template>
  <div class="layout">
    <header class="topbar">
      <div class="brand">
        <span class="logo">PAOS</span>
        <span class="sub">Control Center · Personal AI Operating System</span>
      </div>
      <div class="top-right">
        <el-tag v-if="status" :type="statusTagType" effect="dark" size="large">
          {{ (status.overview.status || 'unknown').toUpperCase() }}
        </el-tag>
        <span v-if="status" class="muted">更新 {{ fmt(status.generated_at) }} · {{ countdown }}s 后刷新</span>
        <el-button size="small" @click="load">立即刷新</el-button>
        <el-button size="small" @click="openToken">Token</el-button>
      </div>
    </header>

    <div class="body">
      <aside class="side">
        <div v-for="t in tabs" :key="t.key" class="nav-item"
             :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</div>
      </aside>

      <main class="main">
        <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />

        <div v-if="status">
          <!-- ============ OVERVIEW ============ -->
          <section v-if="tab === 'overview'">
            <el-alert v-if="status.overview.problems.length" type="warning" show-icon :closable="false"
                      :title="'发现问题：' + status.overview.problems.join('；')" />
            <div class="stat-grid">
              <div class="stat-card">
                <div class="k">Active Agents</div>
                <div class="v">{{ status.overview.agents_total }}</div>
                <div class="h">异常 {{ status.overview.agents_unhealthy }}</div>
              </div>
              <div class="stat-card">
                <div class="k">Scheduler Jobs</div>
                <div class="v">{{ status.overview.jobs_total - status.overview.jobs_failing }}/{{ status.overview.jobs_total }}</div>
                <div class="h">24h 运行 {{ status.jobs.active_runs_24h }} 次</div>
              </div>
              <div class="stat-card">
                <div class="k">Pending Proposals</div>
                <div class="v">{{ status.overview.pending_proposals }}</div>
                <div class="h">待你审批</div>
              </div>
              <div class="stat-card">
                <div class="k">E_net (7d 熵净值)</div>
                <div class="v">{{ status.overview.entropy_e_net ?? '—' }}</div>
                <div class="h">EGP 熵治理</div>
              </div>
              <div class="stat-card">
                <div class="k">Tokens / 7d</div>
                <div class="v">{{ fmtNum(status.cost.total_tokens) }}</div>
                <div class="h">{{ status.cost.calls }} 次调用</div>
              </div>
              <div class="stat-card">
                <div class="k">Eval Runs</div>
                <div class="v">{{ status.overview.eval_runs_total }}</div>
                <div class="h">avg {{ status.eval.scores.avg ?? '—' }}</div>
              </div>
            </div>

            <div class="two-col">
              <el-card class="panel">
                <template #header>Agent 状态</template>
                <el-table :data="status.agents" size="small">
                  <el-table-column prop="name" label="Agent" width="120" />
                  <el-table-column label="状态" width="110">
                    <template #default="s">
                      <el-tag :type="agentTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="最后活动">
                    <template #default="s">{{ fmt(s.row.checked_at || s.row.last_call_at) }}</template>
                  </el-table-column>
                  <el-table-column label="Tokens 7d" width="110">
                    <template #default="s">{{ fmtNum(s.row.tokens_7d) }}</template>
                  </el-table-column>
                </el-table>
              </el-card>

              <el-card class="panel">
                <template #header>调度摘要（L1 作业）</template>
                <div class="small" style="margin-bottom: 8px">
                  共 {{ status.jobs.total_jobs }} 个作业 · 失败：{{ status.jobs.failing.length ? status.jobs.failing.join(', ') : '无' }}
                </div>
                <el-table :data="status.jobs.recent_runs.slice(0, 8)" size="small">
                  <el-table-column prop="job_id" label="Job" width="140" />
                  <el-table-column label="时间" width="150">
                    <template #default="s">{{ fmt(s.row.started_at) }}</template>
                  </el-table-column>
                  <el-table-column label="结果" width="80">
                    <template #default="s">
                      <el-tag :type="s.row.status === 'ok' ? 'success' : 'danger'" size="small">{{ s.row.status }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="duration_ms" label="ms" width="70" />
                </el-table>
              </el-card>

              <el-card class="panel">
                <template #header>告警（L5 观测层）</template>
                <el-descriptions :column="2" border size="small">
                  <el-descriptions-item label="7d 总数">{{ status.overview.alerts.total ?? 0 }}</el-descriptions-item>
                  <el-descriptions-item label="未送达">{{ status.overview.alerts.undelivered ?? 0 }}</el-descriptions-item>
                  <el-descriptions-item label="投递成功率">
                    {{ status.overview.alerts.ok_rate == null ? '—' : (status.overview.alerts.ok_rate * 100).toFixed(1) + '%' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="通道失败">未送达会由 watchdog 巡检</el-descriptions-item>
                </el-descriptions>
                <el-table v-if="status.overview.alerts_undelivered.length" :data="status.overview.alerts_undelivered" size="small" style="margin-top: 8px">
                  <el-table-column prop="title" label="未送达告警" />
                  <el-table-column prop="created_at" label="时间" width="160" />
                </el-table>
              </el-card>

              <el-card class="panel">
                <template #header>投影（L4 事实层）</template>
                <el-table :data="status.overview.projections" size="small">
                  <el-table-column prop="id" label="投影" width="110" />
                  <el-table-column prop="last_ok" label="写入OK" width="70" />
                  <el-table-column prop="drift" label="漂移" width="60" />
                  <el-table-column label="最近校验" width="150">
                    <template #default="s">{{ fmt(s.row.verified_at) }}</template>
                  </el-table-column>
                  <el-table-column prop="last_error" label="错误" />
                </el-table>
              </el-card>

              <el-card class="panel">
                <template #header>采集 & 反思</template>
                <el-descriptions :column="2" border size="small">
                  <el-descriptions-item label="7d 调用数">{{ status.overview.harvest.calls_7d }}</el-descriptions-item>
                  <el-descriptions-item label="最近收割">{{ fmt(status.overview.harvest.last_harvest_at) }}</el-descriptions-item>
                  <el-descriptions-item label="最近反思">{{ fmt(status.overview.last_reflection_at) }}</el-descriptions-item>
                  <el-descriptions-item label="待定提案">{{ status.overview.pending_proposals }}</el-descriptions-item>
                </el-descriptions>
              </el-card>

              <el-card class="panel">
                <template #header>基础设施概览</template>
                <el-table :data="status.infrastructure.servers" size="small">
                  <el-table-column prop="name" label="节点" width="70" />
                  <el-table-column label="状态" width="95">
                    <template #default="s">
                      <el-tag :type="agentTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="role" label="角色" />
                </el-table>
              </el-card>
            </div>
          </section>

          <!-- ============ AGENTS ============ -->
          <section v-if="tab === 'agents'">
            <el-card v-for="a in status.agents" :key="a.name" class="panel">
              <template #header>
                {{ a.name }} · {{ a.role }}
                <el-tag :type="agentTag(a.status)" size="small" style="margin-left: 8px">{{ a.status }}</el-tag>
              </template>
              <el-descriptions :column="3" border size="small">
                <el-descriptions-item label="alive">{{ a.alive === null ? '无探针' : (a.alive ? '在线' : '离线') }}</el-descriptions-item>
                <el-descriptions-item label="最后心跳">{{ fmt(a.checked_at) }}</el-descriptions-item>
                <el-descriptions-item label="心跳距今">{{ a.age_minutes == null ? '—' : a.age_minutes + ' 分钟' }}</el-descriptions-item>
                <el-descriptions-item label="连续失败">{{ a.fail_streak }}</el-descriptions-item>
                <el-descriptions-item label="来源">{{ a.source }}</el-descriptions-item>
                <el-descriptions-item label="最近调用">{{ fmt(a.last_call_at) }}</el-descriptions-item>
                <el-descriptions-item label="7d 调用">{{ a.calls_7d }}</el-descriptions-item>
                <el-descriptions-item label="7d Tokens">{{ fmtNum(a.tokens_7d) }}</el-descriptions-item>
                <el-descriptions-item label="Hermes 作业">{{ a.hermes?.jobs ?? '—' }} / 启用 {{ a.hermes?.enabled ?? '—' }}</el-descriptions-item>
              </el-descriptions>
              <template v-if="a.hermes?.reflects?.length">
                <div class="small" style="margin: 10px 0 6px">Hermes 内部反思作业（来自心跳 detail）：</div>
                <el-table :data="a.hermes.reflects" size="small">
                  <el-table-column prop="name" label="名称" />
                  <el-table-column prop="script" label="script" />
                  <el-table-column label="上次运行" width="150">
                    <template #default="s">{{ s.row.last_run_at || '—' }}</template>
                  </el-table-column>
                  <el-table-column prop="last_status" label="结果" width="70" />
                  <el-table-column label="下次运行" width="170">
                    <template #default="s">{{ s.row.next_run_at || '—' }}</template>
                  </el-table-column>
                  <el-table-column prop="state" label="state" width="90" />
                </el-table>
              </template>
            </el-card>
          </section>

          <!-- ============ OPERATIONS ============ -->
          <section v-if="tab === 'operations'">
            <el-card class="panel">
              <template #header>调度作业状态（{{ status.jobs.total_jobs }}）</template>
              <el-table :data="status.jobs.states" size="small">
                <el-table-column prop="job_id" label="Job" width="160" />
                <el-table-column label="状态" width="90">
                  <template #default="s">
                    <el-tag :type="jobTag(s.row)" size="small">{{ jobLabel(s.row) }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="最近成功" width="150">
                  <template #default="s">{{ fmt(s.row.last_success_at) }}</template>
                </el-table-column>
                <el-table-column label="最近失败" width="150">
                  <template #default="s">{{ fmt(s.row.last_failure_at) }}</template>
                </el-table-column>
                <el-table-column prop="consecutive_failures" label="连续失败" width="80" />
                <el-table-column prop="missed_runs" label="漏跑" width="60" />
                <el-table-column prop="missed_total" label="累计漏跑" width="80" />
                <el-table-column label="成功/总数" width="95">
                  <template #default="s">{{ (s.row.total_runs || 0) - (s.row.total_failures || 0) }}/{{ s.row.total_runs || 0 }}</template>
                </el-table-column>
                <el-table-column label="下次运行" width="160">
                  <template #default="s">{{ s.row.next_run || '—' }}</template>
                </el-table-column>
                <el-table-column prop="last_error" label="最近错误" />
              </el-table>
            </el-card>
            <el-card class="panel">
              <template #header>最近运行（25 条）</template>
              <el-table :data="status.jobs.recent_runs" size="small">
                <el-table-column prop="job_id" label="Job" width="160" />
                <el-table-column label="开始" width="150">
                  <template #default="s">{{ fmt(s.row.started_at) }}</template>
                </el-table-column>
                <el-table-column label="结果" width="80">
                  <template #default="s">
                    <el-tag :type="s.row.status === 'ok' ? 'success' : 'danger'" size="small">{{ s.row.status }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="duration_ms" label="耗时 ms" width="90" />
                <el-table-column prop="error" label="错误" />
              </el-table>
            </el-card>
          </section>

          <!-- ============ INFRASTRUCTURE ============ -->
          <section v-if="tab === 'infrastructure'">
            <el-alert type="info" :closable="false" show-icon
                      title="只做服务级探针：未采集项一律标 unknown，不伪造绿灯；ai 机仅 shadowsocks 代理，不在 PAOS 主链路" />
            <el-card class="panel">
              <template #header>节点</template>
              <el-table :data="status.infrastructure.servers" size="small">
                <el-table-column prop="name" label="节点" width="80" />
                <el-table-column prop="role" label="角色" width="240" />
                <el-table-column label="状态" width="95">
                  <template #default="s">
                    <el-tag :type="agentTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="evidence" label="证据" />
                <el-table-column label="检测时间" width="150">
                  <template #default="s">{{ fmt(s.row.checked_at) }}</template>
                </el-table-column>
              </el-table>
            </el-card>
            <el-card class="panel">
              <template #header>依赖链路</template>
              <el-table :data="status.infrastructure.links" size="small">
                <el-table-column prop="from" label="From" width="120" />
                <el-table-column prop="to" label="To" width="150" />
                <el-table-column label="状态" width="95">
                  <template #default="s">
                    <el-tag :type="agentTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="mode" label="方式" />
                <el-table-column prop="evidence" label="证据" />
              </el-table>
            </el-card>
          </section>

          <!-- ============ EVALUATION ============ -->
          <section v-if="tab === 'evaluation'">
            <div class="stat-grid">
              <div class="stat-card">
                <div class="k">Runs Total</div><div class="v">{{ status.eval.runs_total }}</div>
                <div class="h">
                  <span v-for="(n, k) in status.eval.by_status" :key="k" style="margin-right: 8px">{{ k }}:{{ n }}</span>
                </div>
              </div>
              <div class="stat-card">
                <div class="k">Judge Scores</div><div class="v">{{ status.eval.scores.avg ?? '—' }}</div>
                <div class="h">{{ status.eval.scores.total }} 条评分</div>
              </div>
            </div>
            <div class="two-col">
              <el-card class="panel">
                <template #header>最近评测</template>
                <el-table :data="status.eval.recent" size="small">
                  <el-table-column prop="id" label="ID" width="50" />
                  <el-table-column prop="batch_id" label="Batch" width="140" />
                  <el-table-column prop="agent" label="Agent" width="70" />
                  <el-table-column prop="model" label="Model" width="120" />
                  <el-table-column prop="prompt_version" label="Prompt" width="65" />
                  <el-table-column label="状态" width="80">
                    <template #default="s">
                      <el-tag :type="s.row.status === 'ok' ? 'success' : 'danger'" size="small">{{ s.row.status }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="时间" width="150">
                    <template #default="s">{{ fmt(s.row.created_at) }}</template>
                  </el-table-column>
                </el-table>
              </el-card>
              <el-card class="panel">
                <template #header>按 criterion 平均分</template>
                <ChartBox v-if="status.eval.by_criterion.length" :option="evalChartOption" height="240px" />
                <el-table v-else :data="[]" size="small" empty-text="暂无评分" />
              </el-card>
              <el-card class="panel">
                <template #header>按 Agent × Model</template>
                <el-table :data="status.eval.by_agent_model" size="small">
                  <el-table-column prop="agent" label="Agent" />
                  <el-table-column prop="model" label="Model" />
                  <el-table-column prop="n" label="次数" width="70" />
                  <el-table-column prop="ok" label="成功" width="70" />
                </el-table>
              </el-card>
            </div>
          </section>

          <!-- ============ REFLECTION ============ -->
          <section v-if="tab === 'reflection'">
            <div class="stat-grid">
              <div class="stat-card"><div class="k">待审批</div><div class="v">{{ status.reflections.pending }}</div></div>
              <div class="stat-card"><div class="k">已批准</div><div class="v">{{ status.reflections.metrics?.approved_total ?? status.reflections.approved }}</div>
                <div class="h">含已实施/已验证</div></div>
              <div class="stat-card"><div class="k">已实施</div><div class="v">{{ status.reflections.metrics?.implemented_total ?? 0 }}</div></div>
              <div class="stat-card"><div class="k">已验证</div><div class="v">{{ status.reflections.metrics?.verified_total ?? 0 }}</div></div>
              <div class="stat-card"><div class="k">已拒绝</div><div class="v">{{ status.reflections.rejected }}</div></div>
              <div class="stat-card"><div class="k">闭环转化</div>
                <div class="v">{{ metricPct(status.reflections.metrics?.approve_rate) }} → {{ metricPct(status.reflections.metrics?.implement_rate) }} → {{ metricPct(status.reflections.metrics?.verify_rate) }}</div>
                <div class="h">批准 → 实施 → 验证</div></div>
            </div>
            <el-card class="panel">
              <template #header>提案台账（反思产出 · 人工审批 · 不自动改生产）</template>
              <el-table :data="status.reflections.all" size="small" max-height="320">
                <el-table-column prop="period" label="Period" width="130" />
                <el-table-column prop="id" label="ID" width="45" />
                <el-table-column label="状态" width="90">
                  <template #default="s">
                    <el-tag :type="propTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="text" label="提案内容" show-overflow-tooltip />
                <el-table-column label="决定时间" width="150">
                  <template #default="s">{{ fmt(s.row.decided_at) }}</template>
                </el-table-column>
                <el-table-column label="操作" width="110">
                  <template #default="s">
                    <template v-if="s.row.status === 'pending'">
                      <el-button size="small" type="success" link
                                 :disabled="deciding === s.row.period + s.row.id"
                                 @click="decide(s.row, 'approved')">批准</el-button>
                      <el-button size="small" type="danger" link
                                 :disabled="deciding === s.row.period + s.row.id"
                                 @click="decide(s.row, 'rejected')">拒绝</el-button>
                    </template>
                    <template v-else-if="s.row.status === 'approved'">
                      <el-button size="small" type="primary" link
                                 :disabled="deciding === s.row.period + s.row.id"
                                 @click="decide(s.row, 'implemented')">标记实施</el-button>
                    </template>
                    <template v-else-if="s.row.status === 'implemented'">
                      <el-button size="small" type="success" link
                                 :disabled="deciding === s.row.period + s.row.id"
                                 @click="decide(s.row, 'verified')">标记验证</el-button>
                    </template>
                    <span v-else class="muted">已决</span>
                  </template>
                </el-table-column>
              </el-table>
            </el-card>
            <el-card v-for="r in status.reflections.recent" :key="r.id" class="panel">
              <template #header>{{ r.period }} · {{ fmt(r.created_at) }} · 提案 {{ r.proposals }} 条</template>
              <div style="white-space: pre-wrap; font-size: 12px; line-height: 1.7">{{ r.note_excerpt }}</div>
            </el-card>
          </section>

          <!-- ============ TUNING (P1 受控自改进) ============ -->
          <section v-if="tab === 'tuning'">
            <el-card class="panel">
              <template #header>白名单策略参数（P1 受控自改进 · 每 7 天最多 3 次生效 · 可一键回滚）</template>
              <el-table :data="tunables.catalog" size="small">
                <el-table-column prop="name" label="参数" width="230" />
                <el-table-column prop="value" label="当前值" width="120" />
                <el-table-column prop="default" label="默认" width="90" />
                <el-table-column label="范围" width="160">
                  <template #default="s">{{ s.row.lo }} ~ {{ s.row.hi }} {{ s.row.unit }}</template>
                </el-table-column>
                <el-table-column prop="description" label="说明" show-overflow-tooltip />
              </el-table>
            </el-card>
            <el-card class="panel">
              <template #header>提交变更（propose 只落台账不生效，批准才写 kv_config 生效）</template>
              <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap">
                <el-select v-model="tuneForm.name" size="small" placeholder="选择参数" style="width: 230px">
                  <el-option v-for="t in tunables.catalog" :key="t.name" :label="t.name" :value="t.name" />
                </el-select>
                <el-input-number v-model="tuneForm.value" size="small" :controls="false" style="width: 130px" />
                <el-input v-model="tuneForm.reason" size="small" placeholder="理由（必填）" style="flex: 1; min-width: 180px" />
                <el-button size="small" type="primary" @click="proposeTune">提交变更</el-button>
              </div>
            </el-card>
            <el-card class="panel">
              <template #header>变更台账（shadow 回放 · 基线快照 · 回滚记录）</template>
              <el-table :data="tunables.changes" size="small" max-height="360">
                <el-table-column prop="id" label="#" width="45" />
                <el-table-column prop="name" label="参数" width="210" />
                <el-table-column label="值" width="110">
                  <template #default="s">{{ s.row.old_value }} → {{ s.row.new_value }}</template>
                </el-table-column>
                <el-table-column label="状态" width="110">
                  <template #default="s">
                    <el-tag :type="tuneTag(s.row.status)" size="small">{{ s.row.status }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="shadow 回放" width="150">
                  <template #default="s">
                    <span v-if="s.row.shadow?.replayable">{{ s.row.shadow.old_breaches }} → {{ s.row.shadow.new_breaches }} 命中</span>
                    <span v-else class="muted">—</span>
                  </template>
                </el-table-column>
                <el-table-column prop="reason" label="理由" show-overflow-tooltip />
                <el-table-column label="提交时间" width="150">
                  <template #default="s">{{ fmt(s.row.proposed_at) }}</template>
                </el-table-column>
                <el-table-column label="操作" width="140">
                  <template #default="s">
                    <template v-if="s.row.status === 'proposed'">
                      <el-button size="small" type="success" link @click="decideTune(s.row, 'approve')">批准</el-button>
                      <el-button size="small" type="danger" link @click="decideTune(s.row, 'reject')">驳回</el-button>
                    </template>
                    <template v-else-if="s.row.status === 'active'">
                      <el-button size="small" type="warning" link @click="decideTune(s.row, 'rollback')">回滚</el-button>
                    </template>
                    <span v-else class="muted">{{ s.row.rollback_reason || s.row.decision_note || '—' }}</span>
                  </template>
                </el-table-column>
              </el-table>
            </el-card>
          </section>

          <!-- ============ ENTROPY ============ -->
          <section v-if="tab === 'entropy'">
            <div class="stat-grid">
              <div class="stat-card"><div class="k">E_net (7d)</div><div class="v">{{ status.entropy.stats.e_net ?? '—' }}</div></div>
              <div class="stat-card"><div class="k">新增熵</div><div class="v">{{ status.entropy.stats.entropy_new ?? '—' }}</div></div>
              <div class="stat-card"><div class="k">解决熵</div><div class="v">{{ status.entropy.stats.entropy_resolved ?? '—' }}</div></div>
              <div class="stat-card">
                <div class="k">调度失败率</div>
                <div class="v">{{ status.entropy.stats.scheduler ? (status.entropy.stats.scheduler.failure_rate * 100).toFixed(2) + '%' : '—' }}</div>
                <div class="h">{{ status.entropy.stats.scheduler?.total ?? 0 }} 次运行</div>
              </div>
              <div class="stat-card"><div class="k">计划积压</div><div class="v">{{ status.entropy.stats.plans_stale ?? '—' }}</div></div>
            </div>
            <el-card class="panel">
              <template #header>E_net 周趋势（EGP）</template>
              <ChartBox v-if="entropyChartOption" :option="entropyChartOption" height="260px" />
            </el-card>
          </section>

          <!-- ============ COST ============ -->
          <section v-if="tab === 'cost'">
            <div class="stat-grid">
              <div class="stat-card"><div class="k">Calls / 7d</div><div class="v">{{ status.cost.calls }}</div></div>
              <div class="stat-card"><div class="k">Tokens / 7d</div><div class="v">{{ fmtNum(status.cost.total_tokens) }}</div>
                <div class="h">prompt {{ fmtNum(status.cost.prompt_tokens) }} · completion {{ fmtNum(status.cost.completion_tokens) }}</div></div>
              <div class="stat-card"><div class="k">Cache Read / 7d</div><div class="v">{{ fmtNum(status.cost.cache_read_tokens) }}</div></div>
              <div class="stat-card"><div class="k">成本</div><div class="v">{{ costSummary }}</div>
                <div class="h">{{ costHint }}</div></div>
            </div>
            <el-alert type="info" :closable="false" show-icon :title="status.cost.note" />
            <el-card class="panel">
              <template #header>每日 Token 用量（7d）</template>
              <ChartBox v-if="costChartOption" :option="costChartOption" height="280px" />
            </el-card>
            <el-card class="panel">
              <template #header>按 Agent</template>
              <el-table :data="status.cost.by_agent" size="small">
                <el-table-column prop="agent" label="Agent" />
                <el-table-column prop="calls" label="调用" width="90" />
                <el-table-column label="Tokens" width="140">
                  <template #default="s">{{ fmtNum(s.row.tokens) }}</template>
                </el-table-column>
              </el-table>
              <div class="small" style="margin-top: 8px">
                最近调用 {{ fmt(status.cost.last_call_at) }} · 最近收割 {{ fmt(status.cost.last_harvest_at) }}
              </div>
            </el-card>
          </section>

          <!-- ============ ENGINEERING ============ -->
          <section v-if="tab === 'engineering'">
            <EngineeringPanel :token="token" :active="tab === 'engineering'" />
          </section>

          <!-- ============ TIMELINE ============ -->
          <section v-if="tab === 'timeline'">
            <el-card class="panel">
              <template #header>
                System Timeline
                <el-checkbox-group v-model="tlFilter" style="display: inline-flex; margin-left: 16px">
                  <el-checkbox v-for="t in tlTypes" :key="t.key" :value="t.key">{{ t.label }}</el-checkbox>
                </el-checkbox-group>
              </template>
              <el-timeline>
                <el-timeline-item v-for="(e, i) in filteredTimeline" :key="i" :timestamp="fmt(e.ts)"
                                  :type="tlTag(e.status)" placement="top">
                  <el-tag size="small" :type="tlTag(e.status)" style="margin-right: 6px">{{ e.type }}</el-tag>
                  {{ e.title }}
                  <span v-if="e.detail" class="muted"> · {{ e.detail }}</span>
                </el-timeline-item>
              </el-timeline>
            </el-card>
          </section>
        </div>
        <div v-else-if="!error" class="muted">加载中…</div>
      </main>
    </div>

    <el-dialog v-model="showToken" title="控制台 Access Token" width="460px">
      <div class="small" style="margin-bottom: 8px">
        与 hub 的 <span class="mono">HUB_CONSOLE_TOKEN</span> 保持一致（dev 机 /opt/hub/.env）。仅存浏览器 localStorage。
      </div>
      <el-input v-model="tokenInput" type="password" show-password placeholder="Bearer token" />
      <template #footer>
        <el-button @click="showToken = false">取消</el-button>
        <el-button type="primary" @click="saveToken">保存并加载</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import ChartBox from './components/ChartBox.vue'
import EngineeringPanel from './components/EngineeringPanel.vue'

const tabs = [
  { key: 'overview', label: '总览' },
  { key: 'agents', label: 'Agent 中心' },
  { key: 'operations', label: '调度作业' },
  { key: 'infrastructure', label: '基础设施' },
  { key: 'evaluation', label: '评测' },
  { key: 'reflection', label: '反思与提案' },
  { key: 'tuning', label: '策略调优' },
  { key: 'entropy', label: '熵治理' },
  { key: 'cost', label: 'Token / 成本' },
  { key: 'engineering', label: '工程知识' },
  { key: 'timeline', label: 'System Timeline' },
]
const tlTypes = [
  { key: 'job', label: 'job' }, { key: 'trace', label: 'trace' },
  { key: 'alert', label: 'alert' }, { key: 'reflection', label: 'reflection' },
  { key: 'eval', label: 'eval' }, { key: 'plan', label: 'plan' },
]
const tab = ref('overview')
const status = ref<any>(null)
const error = ref('')
const token = ref(localStorage.getItem('paos_console_token') || '')
const tokenInput = ref(token.value)
const showToken = ref(false)
const countdown = ref(30)
const tlFilter = ref<string[]>(tlTypes.map(t => t.key))
const deciding = ref('')
let timer: any = null

async function decide(row: any, decision: 'approved' | 'rejected' | 'implemented' | 'verified') {
  const key = row.period + row.id
  if (deciding.value === key) return
  deciding.value = key
  try {
    const r = await fetch('/api/v1/proposals/decide', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token.value },
      body: JSON.stringify({ period: row.period, id: row.id, decision }),
    })
    if (r.status === 401) { ElMessage.error('Token 无效'); showToken.value = true; return }
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      ElMessage.error('操作失败 HTTP ' + r.status + (body?.detail ? '：' + JSON.stringify(body.detail) : ''))
      return
    }
    const label: Record<string, string> = {
      approved: '已批准 ', rejected: '已拒绝 ', implemented: '已实施 ', verified: '已验证 ',
    }
    ElMessage.success((label[decision] || '已更新 ') + row.id)
    await load()
  } catch (e: any) {
    ElMessage.error('请求失败：' + (e?.message || e))
  } finally {
    deciding.value = ''
  }
}

function metricPct(v: any) {
  return v == null ? '—' : Math.round(Number(v) * 100) + '%'
}

// ---- P1 受控自改进：策略参数调优 ----
const tunables = ref<any>({ catalog: [], changes: [] })
const tuneForm = reactive({ name: '', value: 0, reason: '' })

async function loadTunables() {
  if (!token.value) return
  try {
    const r = await fetch('/api/v1/tunables', { headers: { Authorization: 'Bearer ' + token.value } })
    if (!r.ok) return
    tunables.value = await r.json()
  } catch (e) {
    // 调优面板拉取失败不影响主状态刷新
  }
}

async function postTune(path: string, body: any) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token.value },
    body: JSON.stringify(body),
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    ElMessage.error('操作失败 HTTP ' + r.status + (data?.detail ? '：' + data.detail : ''))
    return null
  }
  return data
}

async function proposeTune() {
  if (!tuneForm.name) { ElMessage.warning('请选择参数'); return }
  if (!String(tuneForm.reason || '').trim()) { ElMessage.warning('请填写理由'); return }
  const d = await postTune('/api/v1/tunables/propose', {
    name: tuneForm.name, value: tuneForm.value, reason: tuneForm.reason,
  })
  if (d) {
    ElMessage.success('已提交变更 #' + d.id)
    tuneForm.reason = ''
    await loadTunables()
  }
}

async function decideTune(row: any, action: 'approve' | 'reject' | 'rollback') {
  let reason = ''
  if (action !== 'approve') {
    try {
      const res = await ElMessageBox.prompt(
        action === 'reject' ? '驳回理由（必填）' : '回滚理由（必填）',
        action === 'reject' ? '驳回变更' : '回滚变更',
        { confirmButtonText: '确定', cancelButtonText: '取消' })
      reason = res.value || ''
    } catch { return }
    if (!reason.trim()) { ElMessage.warning('必须填写理由'); return }
  }
  const d = await postTune('/api/v1/tunables/decide', { id: row.id, action, reason })
  if (d) {
    const label: Record<string, string> = { approve: '批准生效', reject: '驳回', rollback: '回滚' }
    ElMessage.success('已' + label[action] + ' #' + row.id)
    await loadTunables()
  }
}

function tuneTag(s: string) {
  if (s === 'active') return 'success'
  if (s === 'rolled_back') return 'warning'
  if (s === 'rejected') return 'danger'
  return 'info'
}

async function load() {
  if (!token.value) { showToken.value = true; return }
  try {
    const r = await fetch('/api/v1/status', { headers: { Authorization: 'Bearer ' + token.value } })
    if (r.status === 401) { error.value = 'Token 无效：点击右上角 Token 更新'; showToken.value = true; return }
    if (!r.ok) { error.value = '请求失败 HTTP ' + r.status; return }
    status.value = await r.json()
    error.value = ''
    loadTunables()
  } catch (e: any) {
    error.value = '无法连接 /api/v1/status：' + (e?.message || e)
  }
  countdown.value = 30
}

function openToken() { tokenInput.value = token.value; showToken.value = true }
function saveToken() {
  token.value = tokenInput.value.trim()
  localStorage.setItem('paos_console_token', token.value)
  showToken.value = false
  load()
}

function fmt(ts: any) {
  if (!ts) return '—'
  const d = new Date(ts)
  if (isNaN(d.getTime())) return String(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
function fmtNum(n: any) {
  if (n == null) return '—'
  n = Number(n)
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M'
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K'
  return String(n)
}

const statusTagType = computed(() => {
  const s = status.value?.overview?.status
  if (s === 'healthy') return 'success'
  if (s === 'degraded') return 'warning'
  return 'info'
})
function agentTag(s: string) {
  if (s === 'healthy') return 'success'
  if (s === 'degraded' || s === 'stale') return 'warning'
  if (s === 'offline') return 'danger'
  return 'info'
}
function jobTag(job: any) {
  if ((job.consecutive_failures || 0) > 0) return 'danger'
  if ((job.missed_runs || 0) > 0) return 'warning'
  return 'success'
}
function jobLabel(job: any) {
  if ((job.consecutive_failures || 0) > 0) return '失败'
  if ((job.missed_runs || 0) > 0) return '漏跑'
  return '健康'
}
function propTag(s: string) {
  if (s === 'verified') return 'success'
  if (s === 'implemented') return 'info'
  if (s === 'approved') return 'primary'
  if (s === 'rejected') return 'danger'
  return 'warning'
}
function tlTag(s: string) {
  if (s === 'ok' || s === 'info') return 'success'
  if (s === 'error') return 'danger'
  return 'info'
}
const filteredTimeline = computed(() => {
  if (!status.value) return []
  return status.value.timeline.filter((e: any) => tlFilter.value.includes(e.type))
})

const costSummary = computed(() => {
  const c = status.value?.cost
  if (!c) return '—'
  const unknown = Number(c.cost_unknown_calls || 0)
  const total = Object.values(c.cost_status || {}).reduce((a: number, b: any) => a + Number(b), 0)
  if (!unknown) return total ? '—' : '—'
  return unknown >= total ? '未采集' : '未采集 ' + unknown + '/' + total
})
const costHint = computed(() => {
  const cs = status.value?.cost?.cost_status || {}
  const parts = Object.entries(cs).map(([k, v]) => k + ' ' + v + ' 条')
  return parts.length ? parts.join(' · ') : '—'
})

const costChartOption = computed(() => {
  const days = status.value?.cost?.by_day || []
  return {
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    grid: { left: 84, right: 24, top: 30, bottom: 30 },
    xAxis: { type: 'category', data: days.map((d: any) => d.date), axisLabel: { color: '#9aa7bb' } },
    yAxis: { type: 'value', axisLabel: { color: '#9aa7bb' } },
    series: [{
      name: 'tokens', type: 'bar', data: days.map((d: any) => d.tokens),
      itemStyle: { color: '#58a6ff' },
    }],
  }
})

const entropyChartOption = computed(() => {
  const trend = status.value?.entropy?.trend
  if (!Array.isArray(trend) || !trend.length) return null
  return {
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    legend: { textStyle: { color: '#9aa7bb' } },
    grid: { left: 50, right: 20, top: 40, bottom: 30 },
    xAxis: { type: 'category', data: trend.map((t: any) => t.week), axisLabel: { color: '#9aa7bb' } },
    yAxis: { type: 'value', axisLabel: { color: '#9aa7bb' } },
    series: [
      { name: 'entropy_new', type: 'bar', data: trend.map((t: any) => t.entropy_new), itemStyle: { color: '#f0a020' } },
      { name: 'entropy_resolved', type: 'bar', data: trend.map((t: any) => t.entropy_resolved), itemStyle: { color: '#3fb950' } },
      { name: 'e_net', type: 'line', data: trend.map((t: any) => t.e_net), itemStyle: { color: '#58a6ff' } },
    ],
  }
})

const evalChartOption = computed(() => {
  const rows = status.value?.eval?.by_criterion || []
  return {
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    grid: { left: 130, right: 20, top: 20, bottom: 30 },
    xAxis: { type: 'value', min: 0, max: 1, axisLabel: { color: '#9aa7bb' } },
    yAxis: { type: 'category', data: rows.map((r: any) => r.criterion), axisLabel: { color: '#9aa7bb', width: 120, overflow: 'truncate' } },
    series: [{ type: 'bar', data: rows.map((r: any) => r.avg), itemStyle: { color: '#a371f7' } }],
  }
})

onMounted(() => {
  load()
  timer = setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0) load()
  }, 1000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>
