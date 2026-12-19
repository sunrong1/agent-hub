<template>
  <div class="eng-root">
    <div class="eng-toolbar">
      <div>
        <div class="eng-title">Engineering Knowledge</div>
        <div class="muted">架构图 · 模块卡 · ADR · 文档完整性检查（只读）</div>
      </div>
      <div class="eng-toolbar-right">
        <span v-if="graph" class="muted mono">vault {{ (graph.vault_commit || '').slice(0, 8) || '—' }}</span>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </div>

    <el-alert v-if="error" type="error" show-icon :closable="false" :title="error" />
    <div v-if="!graph && !error" class="muted">加载中…</div>

    <div v-if="graph">
      <div class="stat-grid">
        <div class="stat-card">
          <div class="k">模块卡</div>
          <div class="v">{{ modulesData.modules.length }}</div>
          <div class="h">HUB-* 索引与摘要</div>
        </div>
        <div class="stat-card">
          <div class="k">ADR</div>
          <div class="v">{{ modulesData.adrs.length }}</div>
          <div class="h">架构决策记录</div>
        </div>
        <div class="stat-card">
          <div class="k">架构图</div>
          <div class="v">{{ graph.diagrams.length }}</div>
          <div class="h">点击节点查看模块卡</div>
        </div>
        <div class="stat-card">
          <div class="k">doc_guard</div>
          <div class="v">
            <el-tag :type="healthTag(health?.status)" effect="dark" size="large">{{ (health?.status || 'unknown').toUpperCase() }}</el-tag>
          </div>
          <div class="h">{{ healthHint }}</div>
        </div>
      </div>

      <el-card class="panel">
        <template #header>
          <div class="eng-head">
            <span>架构图</span>
            <span class="eng-diagrams">
              <a v-for="(d, i) in diagrams" :key="d.id" class="eng-diagram-tab"
                 :class="{ active: activeDiagram === i }" @click="activeDiagram = i">{{ d.title }}</a>
            </span>
          </div>
        </template>
        <div v-if="currentDiagram" class="eng-diagram-meta">
          <div class="muted">{{ currentDiagram.question }}</div>
          <div class="small muted" style="margin-top: 4px">
            图例：模块节点可点击 → 打开模块卡；步骤节点关联到实现模块；深浅色块表示部署边界。
          </div>
        </div>
        <div v-if="currentDiagram" class="eng-diagram-scroll">
          <div class="eng-diagram-canvas"
               :style="{ width: currentDiagram.width + 'px', height: currentDiagram.height + 'px' }">
            <svg :width="currentDiagram.width" :height="currentDiagram.height" class="eng-svg">
              <defs>
                <marker :id="'eng-arrow-' + currentDiagram.id" viewBox="0 0 10 10"
                        refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                  <path d="M 0 0 L 10 5 L 0 10 z" fill="#5c6b82" />
                </marker>
              </defs>
              <g v-for="lane in currentDiagram.lanes || []" :key="lane.id">
                <rect :x="lane.x" :y="lane.y" :width="lane.w" :height="lane.h" rx="10"
                      class="eng-lane" />
                <text :x="lane.x + 12" :y="lane.y + 20" class="eng-lane-label">{{ lane.label }}</text>
              </g>
              <g v-for="(e, idx) in currentDiagram._edges" :key="idx">
                <line :x1="e.c.x1" :y1="e.c.y1" :x2="e.c.x2" :y2="e.c.y2"
                      class="eng-edge" :marker-end="'url(#eng-arrow-' + currentDiagram.id + ')'" />
                <text v-if="e.label" :x="e.c.mx" :y="e.c.my" class="eng-edge-label">{{ e.label }}</text>
              </g>
            </svg>
            <div v-for="n in currentDiagram.nodes" :key="n.id" class="eng-node"
                 :class="[n.kind, { clickable: isNodeClickable(n), selected: selectedNodeId === n.id }]"
                 :style="{ left: n.x + 'px', top: n.y + 'px', width: (n.w || 140) + 'px', height: (n.h || 46) + 'px' }"
                 :title="n.label" @click="openNode(n)">
              <div class="eng-node-label">{{ n.label }}</div>
              <div class="eng-node-kind">{{ nodeKindLabel(n) }}</div>
            </div>
          </div>
        </div>
      </el-card>

      <el-card class="panel">
        <template #header>模块卡（{{ modulesData.modules.length }}）</template>
        <el-table :data="modulesData.modules" size="small">
          <el-table-column prop="id" label="ID" width="130" />
          <el-table-column prop="title" label="名称" width="140" />
          <el-table-column label="状态" width="100">
            <template #default="s">
              <el-tag size="small" :type="s.row.status === 'implemented' ? 'success' : 'info'">{{ s.row.status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="证据等级" width="180">
            <template #default="s">
              <el-tag size="small" :type="evidenceTag(s.row.evidence_level)">{{ s.row.evidence_level }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="summary" label="摘要" show-overflow-tooltip />
          <el-table-column label="操作" width="80">
            <template #default="s">
              <el-button size="small" link type="primary" @click="openModule(s.row)">详情</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <el-card class="panel">
        <template #header>ADR（{{ modulesData.adrs.length }}）</template>
        <el-table :data="modulesData.adrs" size="small">
          <el-table-column prop="id" label="ID" width="100" />
          <el-table-column prop="title" label="决策" />
          <el-table-column prop="date" label="日期" width="110" />
          <el-table-column label="证据等级" width="180">
            <template #default="s">
              <el-tag size="small" :type="evidenceTag(s.row.evidence_level)">{{ s.row.evidence_level }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="80">
            <template #default="s">
              <el-button size="small" link type="primary" @click="openAdr(s.row)">详情</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <el-card class="panel">
        <template #header>
          文档健康（doc_guard 最近一次检查）
          <span v-if="health?.generated_at" class="muted" style="margin-left: 8px">
            {{ fmt(health.generated_at) }} · commit {{ (health.vault_commit || '').slice(0, 8) }}
          </span>
        </template>
        <el-alert v-if="health?.status === 'unknown'" type="info" :closable="false" show-icon
                  :title="health.note || 'doc_guard 尚未运行'" />
        <template v-else>
          <div class="eng-health-line">
            <span>状态：</span>
            <el-tag :type="healthTag(health?.status)" size="small">{{ health?.status }}</el-tag>
            <span class="muted" style="margin-left: 12px">
              检查对象：{{ health?.checked?.modules ?? 0 }} 模块 /
              {{ health?.checked?.adrs ?? 0 }} ADR / {{ health?.checked?.diagrams ?? 0 }} 图
            </span>
          </div>
          <el-table v-if="(health?.findings || []).length" :data="health.findings" size="small" max-height="320">
            <el-table-column label="级别" width="90">
              <template #default="s">
                <el-tag size="small" :type="sevTag(s.row.severity)">{{ s.row.severity }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="rule" label="规则" width="180" />
            <el-table-column prop="target" label="对象" width="200" show-overflow-tooltip />
            <el-table-column prop="message" label="说明" />
          </el-table>
          <div v-else class="muted">未发现问题（ok）</div>
        </template>
      </el-card>
    </div>

    <el-drawer v-model="drawer" :title="drawerTitle" size="560px">
      <template v-if="selected?.type === 'module' && selectedModule">
        <div class="eng-drawer-tags">
          <el-tag size="small" :type="selectedModule.status === 'implemented' ? 'success' : 'info'">{{ selectedModule.status }}</el-tag>
          <el-tag size="small" :type="evidenceTag(selectedModule.evidence_level)">{{ selectedModule.evidence_level }}</el-tag>
          <span class="muted mono">{{ selectedModule.id }}</span>
        </div>
        <p v-if="selectedModule.summary" class="eng-summary">{{ selectedModule.summary }}</p>
        <div class="eng-section-title">源码</div>
        <ul class="eng-list">
          <li v-for="f in selectedModule.code_links || []" :key="f.path">
            <a v-if="f.url" :href="f.url" target="_blank" rel="noopener" class="mono">{{ f.path }}</a>
            <span v-else class="mono">{{ f.path }}</span>
          </li>
        </ul>
        <div class="eng-section-title">测试</div>
        <ul class="eng-list">
          <li v-for="f in selectedModule.test_links || []" :key="f.path">
            <a v-if="f.url" :href="f.url" target="_blank" rel="noopener" class="mono">{{ f.path }}</a>
            <span v-else class="mono">{{ f.path }}</span>
          </li>
        </ul>
        <template v-if="(selectedModule.jobs || []).length">
          <div class="eng-section-title">关联 Job</div>
          <el-space wrap>
            <el-tag v-for="j in selectedModule.jobs" :key="j" size="small" type="info">{{ j }}</el-tag>
          </el-space>
        </template>
        <template v-if="(selectedModule.related_adrs || []).length">
          <div class="eng-section-title">关联 ADR</div>
          <el-space wrap>
            <el-tag v-for="a in selectedModule.related_adrs" :key="a" size="small"
                    class="eng-click-tag" @click="openAdrId(a)">{{ a }}</el-tag>
          </el-space>
        </template>
        <div class="eng-section-title">模块卡正文</div>
        <pre class="eng-body">{{ selectedModule.body }}</pre>
      </template>

      <template v-else-if="selected?.type === 'adr' && selectedAdr">
        <div class="eng-drawer-tags">
          <el-tag size="small" type="success">{{ selectedAdr.status }}</el-tag>
          <el-tag size="small" :type="evidenceTag(selectedAdr.evidence_level)">{{ selectedAdr.evidence_level }}</el-tag>
          <span class="muted">{{ selectedAdr.date }}</span>
          <span class="muted mono">{{ selectedAdr.id }}</span>
        </div>
        <p v-if="selectedAdr.summary" class="eng-summary">{{ selectedAdr.summary }}</p>
        <template v-if="(selectedAdr.related_modules || []).length">
          <div class="eng-section-title">关联模块</div>
          <el-space wrap>
            <el-tag v-for="m in selectedAdr.related_modules" :key="m" size="small"
                    class="eng-click-tag" @click="openModuleId(m)">{{ m }}</el-tag>
          </el-space>
        </template>
        <template v-if="(selectedAdr.evidence || []).length">
          <div class="eng-section-title">证据锚点</div>
          <ul class="eng-list">
            <li v-for="e in selectedAdr.evidence" :key="e" class="mono">{{ e }}</li>
          </ul>
        </template>
        <div class="eng-section-title">ADR 正文</div>
        <pre class="eng-body">{{ selectedAdr.body }}</pre>
      </template>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

const props = defineProps<{ token: string; active: boolean }>()

const loading = ref(false)
const error = ref('')
const graph = ref<any>(null)
const modulesData = ref<any>({ modules: [], adrs: [], code_repo: {} })
const health = ref<any>(null)
const activeDiagram = ref(0)
const selected = ref<{ type: 'module' | 'adr'; id: string } | null>(null)
const selectedNodeId = ref('')
const drawer = ref(false)

const CRITICAL_STATUS = new Set(['ok', 'warn', 'fail'])

const diagrams = computed(() => {
  const list = graph.value?.diagrams || []
  return list.map((d: any) => {
    const nodes = d.nodes || []
    const byId: Record<string, any> = {}
    nodes.forEach((n: any) => { byId[n.id] = n })
    const edges = (d.edges || []).map((e: any) => {
      const a = byId[e.from]
      const b = byId[e.to]
      if (!a || !b) return { ...e, c: { x1: 0, y1: 0, x2: 0, y2: 0, mx: 0, my: 0 } }
      const x1 = (a.x || 0) + (a.w || 140) / 2
      const y1 = (a.y || 0) + (a.h || 46) / 2
      const x2 = (b.x || 0) + (b.w || 140) / 2
      const y2 = (b.y || 0) + (b.h || 46) / 2
      return { ...e, c: { x1, y1, x2, y2, mx: (x1 + x2) / 2, my: (y1 + y2) / 2 - 4 } }
    })
    return { ...d, _edges: edges }
  })
})
const currentDiagram = computed(() => diagrams.value[activeDiagram.value] || null)

const selectedModule = computed(() =>
  selected.value?.type === 'module'
    ? (modulesData.value.modules || []).find((m: any) => m.id === selected.value?.id) || null
    : null)
const selectedAdr = computed(() =>
  selected.value?.type === 'adr'
    ? (modulesData.value.adrs || []).find((a: any) => a.id === selected.value?.id) || null
    : null)
const drawerTitle = computed(() => {
  if (selected.value?.type === 'module') return selectedModule.value?.title || selectedModule.value?.id || '模块卡'
  if (selected.value?.type === 'adr') return selectedAdr.value?.title || selectedAdr.value?.id || 'ADR'
  return ''
})

async function load() {
  if (!props.token) return
  loading.value = true
  error.value = ''
  const hdr = { Authorization: 'Bearer ' + props.token }
  try {
    const [rg, rm, rh] = await Promise.all([
      fetch('/api/v1/engineering/graph', { headers: hdr }),
      fetch('/api/v1/engineering/modules', { headers: hdr }),
      fetch('/api/v1/engineering/health', { headers: hdr }),
    ])
    if (rg.status === 401 || rm.status === 401) {
      error.value = 'Token 无效：点击右上角 Token 更新'
      return
    }
    if (!rg.ok) {
      const body = await rg.json().catch(() => ({}))
      error.value = '加载 Engineering API 失败 HTTP ' + rg.status + (body?.detail ? '：' + body.detail : '')
      return
    }
    if (!rm.ok) {
      const body = await rm.json().catch(() => ({}))
      error.value = '加载模块卡失败 HTTP ' + rm.status + (body?.detail ? '：' + body.detail : '')
      return
    }
    graph.value = await rg.json()
    modulesData.value = await rm.json()
    health.value = rh.ok ? await rh.json() : null
    activeDiagram.value = 0
  } catch (e: any) {
    error.value = '无法连接 Engineering API：' + (e?.message || e)
  } finally {
    loading.value = false
  }
}

function isNodeClickable(n: any) {
  return n.kind === 'module' || (n.kind === 'step' && !!n.module)
}
function nodeKindLabel(n: any) {
  if (n.kind === 'module') return 'module'
  if (n.kind === 'step') return 'step → ' + (n.module || '')
  if (n.kind === 'machine') return 'machine'
  return 'external'
}
function openNode(n: any) {
  if (n.kind === 'module') { openModuleId(n.id); return }
  if (n.kind === 'step' && n.module) openModuleId(n.module)
}
function openModuleId(id: string) {
  selectedNodeId.value = id
  selected.value = { type: 'module', id }
  drawer.value = true
}
function openModule(row: any) { openModuleId(row.id) }
function openAdrId(id: string) {
  selected.value = { type: 'adr', id }
  drawer.value = true
}
function openAdr(row: any) { openAdrId(row.id) }

function evidenceTag(level: string) {
  if (level === 'implemented_verified') return 'success'
  if (level === 'implemented_unverified') return 'warning'
  if (level === 'design_only') return 'info'
  return 'info'
}
function healthTag(status: string) {
  if (status === 'ok') return 'success'
  if (status === 'warn') return 'warning'
  if (status === 'fail') return 'danger'
  return 'info'
}
function sevTag(sev: string) {
  if (sev === 'critical') return 'danger'
  if (sev === 'high') return 'danger'
  if (sev === 'medium') return 'warning'
  return 'info'
}
function fmt(ts: any) {
  if (!ts) return '—'
  const d = new Date(ts)
  if (isNaN(d.getTime())) return String(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const healthHint = computed(() => {
  const h = health.value
  if (!h) return '暂无结果'
  if (h.status === 'unknown') return h.note || '尚未运行'
  const c = h.counts || {}
  const parts = ['critical', 'high', 'medium', 'low']
    .filter((k) => c[k])
    .map((k) => `${k} ${c[k]}`)
  return parts.length ? parts.join(' · ') : '无问题'
})

watch(() => props.active, (a) => { if (a) load() }, { immediate: true })
watch(() => props.token, () => { if (props.active) load() })
</script>

<style scoped>
.eng-toolbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; gap: 12px; }
.eng-title { font-size: 16px; font-weight: 700; color: #e6edf7; }
.eng-toolbar-right { display: flex; align-items: center; gap: 10px; }
.eng-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.eng-diagrams { display: inline-flex; gap: 6px; flex-wrap: wrap; }
.eng-diagram-tab { font-size: 12px; padding: 4px 10px; border: 1px solid #2b3648; border-radius: 12px; cursor: pointer; color: #9aa7bb; }
.eng-diagram-tab.active { color: #58a6ff; border-color: #58a6ff; background: #15233a; }
.eng-diagram-meta { margin-bottom: 10px; }
.eng-diagram-scroll { overflow: auto; border: 1px solid #232c3a; border-radius: 8px; background: #0f141c; padding: 8px; max-height: 640px; }
.eng-diagram-canvas { position: relative; }
.eng-svg { position: absolute; left: 0; top: 0; }
.eng-lane { fill: #131a24; stroke: #253044; stroke-dasharray: 4 3; }
.eng-lane-label { fill: #6f7f96; font-size: 11px; }
.eng-edge { stroke: #5c6b82; stroke-width: 1.4; }
.eng-edge-label { fill: #7d8da3; font-size: 10px; text-anchor: middle; }
.eng-node { position: absolute; background: #1b2635; border: 1px solid #33445c; border-radius: 7px; padding: 5px 7px; overflow: hidden; }
.eng-node.module { border-color: #2f6fbd; background: #16273d; }
.eng-node.step { border-color: #3f8f6b; background: #142a22; }
.eng-node.external, .eng-node.machine { background: #1a1f28; border-color: #364152; }
.eng-node.clickable { cursor: pointer; }
.eng-node.clickable:hover { border-color: #58a6ff; box-shadow: 0 0 0 1px #58a6ff55; }
.eng-node.selected { border-color: #58a6ff; box-shadow: 0 0 0 2px #58a6ff55; }
.eng-node-label { font-size: 11px; line-height: 1.2; color: #dbe4f0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.eng-node-kind { font-size: 9px; color: #7d8da3; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.eng-health-line { margin-bottom: 8px; font-size: 13px; }
.eng-drawer-tags { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.eng-summary { color: #cfd6e4; font-size: 13px; }
.eng-section-title { font-size: 12px; color: #7d8899; margin: 14px 0 6px; font-weight: 600; }
.eng-list { margin: 0; padding-left: 18px; font-size: 12px; line-height: 1.8; }
.eng-list a { color: #58a6ff; text-decoration: none; }
.eng-click-tag { cursor: pointer; }
.eng-body { white-space: pre-wrap; font-size: 12px; line-height: 1.6; color: #cfd6e4; background: #131a24; border: 1px solid #232c3a; border-radius: 6px; padding: 10px; margin: 0; font-family: inherit; }
</style>
