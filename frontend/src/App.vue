<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { apiGet, apiPost, assetImgUrl } from './api'
import MarkdownText from './components/MarkdownText.vue'
import TreeNodeItem from './components/TreeNodeItem.vue'
import QuestionCard from './components/QuestionCard.vue'

const state = ref<any>(null)
const activeTab = ref<'view1' | 'view2' | 'view3'>('view2')
const selectedNodeId = ref<string | null>(null)
const multiSelectedNodeIds = ref<string[]>([])
const selectedArtifactId = ref<string | null>(null)
const toastMsg = ref('')
const continueBanner = ref('')
const showSlotModal = ref(false)
const showPinModal = ref(false)
const pinScope = ref<'topic_node' | 'artifact_item' | 'asset'>('topic_node')
const pinTargetIds = ref<string[]>([])
const pinInstruction = ref('')
const remergeNotice = ref('')
const newNodeTitle = ref('')
const renameNodeTitle = ref('')
const nodeAnnotationInput = ref('')
const dragSectionIdx = ref<number | null>(null)
const dragAssetId = ref<string | null>(null)
const slotApiKeys = ref<Record<string, string>>({})

async function reload() {
  const data = await apiGet('/api/studio/bootstrap')
  state.value = data
  if (!selectedNodeId.value && data.tree?.root_nodes?.length) {
    selectedNodeId.value = data.tree.root_nodes[0].node_id
  }
  if (!selectedArtifactId.value && data.artifacts?.length) {
    selectedArtifactId.value = data.artifacts[0].meta.artifact_id
  }
}

function notify(msg: string) {
  toastMsg.value = msg
  window.setTimeout(() => {
    if (toastMsg.value === msg) toastMsg.value = ''
  }, 3200)
}

const assetsById = computed<Record<string, any>>(() => {
  const out: Record<string, any> = {}
  for (const a of state.value?.assets || []) out[a.asset_id] = a
  return out
})

const sourceAssets = computed(() => (state.value?.assets || []).filter((a: any) => a.origin === 'source'))
const redrawnBySource = computed<Record<string, any[]>>(() => {
  const m: Record<string, any[]> = {}
  for (const a of state.value?.assets || []) {
    if (a.origin === 'redrawn' && a.derived_from) {
      ;(m[a.derived_from] ||= []).push(a)
    }
  }
  return m
})

function flattenNodes(nodes: any[]): any[] {
  const out: any[] = []
  for (const n of nodes || []) {
    out.push(n)
    out.push(...flattenNodes(n.children || []))
  }
  return out
}

const allNodesMap = computed<Record<string, any>>(() => {
  const m: Record<string, any> = {}
  for (const n of flattenNodes(state.value?.tree?.root_nodes || [])) m[n.node_id] = n
  return m
})

const selectedNode = computed(() => (selectedNodeId.value ? allNodesMap.value[selectedNodeId.value] : null))

const selectedArtifact = computed(() =>
  (state.value?.artifacts || []).find((a: any) => a.meta.artifact_id === selectedArtifactId.value) || null,
)

// ---------------- View 1 Actions ----------------
async function changeSourceRole(docId: string, role: string) {
  const res = await apiPost('/api/studio/sources/role', { doc_id: docId, role })
  if (res.warning) remergeNotice.value = res.warning
  await reload()
}

async function toggleExcludeAsset(assetId: string, excluded: boolean) {
  await apiPost('/api/studio/assets/toggle-exclude', { asset_id: assetId, excluded })
  await reload()
}

async function requestVlmReread(assetId: string) {
  const res = await apiPost('/api/studio/assets/vlm-reread', { asset_id: assetId })
  notify(res.queued_for_agent ? '已记录视觉重读请求，确认后交给 Agent 处理' : '视觉模型已完成重读')
  await reload()
}

async function reviewRedraw(assetId: string, decision: 'approved' | 'rejected') {
  await apiPost('/api/studio/assets/review-redraw', { asset_id: assetId, decision })
  notify(decision === 'approved' ? '已审核通过重绘图' : '已驳回重绘图')
  await reload()
}

// ---------------- View 2 Actions ----------------
async function patchTree(ops: any[]) {
  if (!state.value?.tree) return
  await apiPost('/api/studio/tree/patch', { base_version: state.value.tree.version, ops })
  await reload()
}

function selectNode(nid: string) {
  selectedNodeId.value = nid
  const n = allNodesMap.value[nid]
  renameNodeTitle.value = n?.title || ''
  nodeAnnotationInput.value = n?.user_annotation || ''
}

function toggleMultiNode(nid: string) {
  const s = new Set(multiSelectedNodeIds.value)
  if (s.has(nid)) s.delete(nid)
  else s.add(nid)
  multiSelectedNodeIds.value = Array.from(s)
}

function openPinForNodes(ids: string[]) {
  pinScope.value = 'topic_node'
  pinTargetIds.value = ids
  pinInstruction.value = ''
  showPinModal.value = true
}

function openPinForItem(itemId: string) {
  pinScope.value = 'artifact_item'
  pinTargetIds.value = [itemId]
  pinInstruction.value = '请换一个设问角度重新生成本题'
  showPinModal.value = true
}

async function submitPinRequest() {
  if (!pinInstruction.value.trim() || !pinTargetIds.value.length) return
  await apiPost('/api/studio/pinned', {
    target_scope: pinScope.value,
    artifact_id: pinScope.value === 'artifact_item' ? selectedArtifactId.value : undefined,
    target_ids: pinTargetIds.value,
    user_instruction: pinInstruction.value.trim(),
  })
  showPinModal.value = false
  multiSelectedNodeIds.value = []
  notify('已加入交给 Agent 修改待办队列')
  await reload()
}

// ---------------- View 3 Actions ----------------
async function saveBlueprintChange(bp: any) {
  if (!selectedArtifact.value) return
  await apiPost('/api/studio/artifact/blueprint', {
    artifact_id: selectedArtifact.value.meta.artifact_id,
    base_version: bp.version,
    blueprint: bp,
  })
  await reload()
}

async function onDropNarrativeCard(targetIdx: number) {
  const bp = selectedArtifact.value?.blueprint
  if (!bp || dragSectionIdx.value === null || dragSectionIdx.value === targetIdx) return
  const secs = [...(bp.sections || [])]
  const [moved] = secs.splice(dragSectionIdx.value, 1)
  secs.splice(targetIdx, 0, moved)
  dragSectionIdx.value = null
  await saveBlueprintChange({ ...bp, sections: secs })
}

async function onDropAssetOntoCard(sectionIdx: number) {
  const bp = selectedArtifact.value?.blueprint
  if (!bp || !dragAssetId.value) return
  const secs = [...(bp.sections || [])]
  const sec = { ...secs[sectionIdx] }
  const cur = new Set<string>(sec.asset_ids || [])
  cur.add(dragAssetId.value)
  sec.asset_ids = Array.from(cur)
  secs[sectionIdx] = sec
  dragAssetId.value = null
  await saveBlueprintChange({ ...bp, sections: secs })
  notify('已将原书图表绑定至该分镜卡片')
}

async function unbindAssetFromCard(sectionIdx: number, aid: string) {
  const bp = selectedArtifact.value?.blueprint
  if (!bp) return
  const secs = [...(bp.sections || [])]
  const sec = { ...secs[sectionIdx] }
  sec.asset_ids = (sec.asset_ids || []).filter((x: string) => x !== aid)
  secs[sectionIdx] = sec
  await saveBlueprintChange({ ...bp, sections: secs })
}

async function editDraftItem(patch: any) {
  if (!selectedArtifact.value) return
  await apiPost('/api/studio/artifact/draft', {
    artifact_id: selectedArtifact.value.meta.artifact_id,
    base_version: selectedArtifact.value.draft?.version,
    op: 'edit',
    item: patch,
  })
  await reload()
}

async function deleteDraftItem(itemId: string) {
  if (!selectedArtifact.value) return
  await apiPost('/api/studio/artifact/draft', {
    artifact_id: selectedArtifact.value.meta.artifact_id,
    base_version: selectedArtifact.value.draft?.version,
    op: 'delete',
    item_id: itemId,
  })
  await reload()
}

async function submitPractice(payload: { item_id: string; user_answer: string }) {
  if (!selectedArtifact.value) return
  await apiPost('/api/studio/practice', {
    artifact_id: selectedArtifact.value.meta.artifact_id,
    action: 'answer',
    ...payload,
  })
  await reload()
}

async function submitSelfCheck(payload: { item_id: string; is_correct: boolean }) {
  if (!selectedArtifact.value) return
  await apiPost('/api/studio/practice', {
    artifact_id: selectedArtifact.value.meta.artifact_id,
    action: 'self_check',
    ...payload,
  })
  await reload()
}

// ---------------- Review & Top Bar ----------------
async function confirmReviewNow() {
  const res = await apiPost('/api/studio/review/confirm', {
    review_id: state.value?.active_review?.review_id,
  })
  continueBanner.value = res.continue_prompt || "已保存，请回到对话输入'继续'"
  await reload()
}

async function copyContinueText() {
  try {
    await navigator.clipboard.writeText('继续')
    notify("已复制'继续'")
  } catch {
    notify("请在对话窗口输入：继续")
  }
}

async function dismissOnboarding() {
  await apiPost('/api/studio/onboarding-dismiss', {})
  await reload()
}

async function saveSlot(slot: any) {
  await apiPost('/api/studio/slots', {
    slot_id: slot.slot_id,
    mode: slot.mode || 'fallback',
    base_url: slot.base_url || undefined,
    model: slot.model || undefined,
    concurrency: slot.concurrency || 8,
    api_key_input: slotApiKeys.value[slot.slot_id] || undefined,
  })
  slotApiKeys.value[slot.slot_id] = ''
  notify(`已保存槽位 ${slot.slot_id}`)
  await reload()
}

onMounted(async () => {
  const params = new URLSearchParams(window.location.search)
  const st = params.get('stage')
  const aid = params.get('artifact_id')
  if (aid) selectedArtifactId.value = aid
  if (st === 'assets') activeTab.value = 'view1'
  else if (st === 'knowledge_tree') activeTab.value = 'view2'
  else if (st === 'artifact_blueprint' || st === 'artifact_draft' || st === 'interactive_quiz') activeTab.value = 'view3'

  await reload()

  // Live WebSocket updates from daemon
  const wsProto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  try {
    const ws = new WebSocket(`${wsProto}//${window.location.host}/ws`)
    ws.onmessage = async (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'open_review') {
          if (msg.stage === 'assets') activeTab.value = 'view1'
          else if (msg.stage === 'knowledge_tree') activeTab.value = 'view2'
          else activeTab.value = 'view3'
          if (msg.artifact_id) selectedArtifactId.value = msg.artifact_id
          continueBanner.value = ''
        }
        await reload()
      } catch {
        /* ignore */
      }
    }
  } catch {
    /* ws optional */
  }
})
</script>

<template>
  <div class="min-h-screen flex flex-col">
    <!-- Persistent Top Bar -->
    <header class="sticky top-0 z-20 border-b border-slate-200 bg-white/95 px-5 py-3 backdrop-blur">
      <div class="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <span class="text-base font-bold tracking-tight text-slate-900">
            {{ state?.project?.title || 'KnowledgeForge Studio' }}
          </span>
          <span class="rounded-full bg-indigo-100 px-2.5 py-0.5 text-xs font-semibold text-indigo-800">
            {{ state?.project?.stage || 'LOADING' }}
          </span>
          <span class="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
            硬件档位: {{ state?.hardware?.tier }}
          </span>
        </div>

        <!-- Per-Slot Cost Attribution Pills (Iron Law 4: never show ¥0 for host unmetered) -->
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <span
            v-for="(sinfo, sid) in state?.ledger?.slots || {}"
            :key="sid"
            class="rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-slate-700"
          >
            <strong>{{ sid }}:</strong> {{ sinfo.display_text }}
          </span>
          <button
            class="rounded-lg border border-slate-300 px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-100"
            @click="showSlotModal = true"
          >
            ⚙️ 四槽位模型配置
          </button>
          <button
            v-if="state?.active_review?.status === 'OPEN'"
            class="rounded-lg bg-emerald-600 px-3.5 py-1.5 font-semibold text-white shadow-xs hover:bg-emerald-700"
            @click="confirmReviewNow"
          >
            ✓ 确认本次审阅 ({{ state.active_review.stage }})
          </button>
        </div>
      </div>

      <!-- Post-confirm banner -->
      <div
        v-if="continueBanner"
        class="mx-auto mt-2 flex max-w-7xl items-center justify-between rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2 text-sm text-emerald-900"
      >
        <span>{{ continueBanner }}</span>
        <button class="rounded bg-emerald-700 px-3 py-1 text-xs font-medium text-white" @click="copyContinueText">
          一键复制“继续”
        </button>
      </div>

      <!-- 3-Step First-Open Onboarding Bubble -->
      <div
        v-if="state && !state.onboarding_dismissed"
        class="mx-auto mt-2 flex max-w-7xl items-center justify-between rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-2 text-xs text-indigo-900"
      >
        <div>
          <strong>首次上手三步引导：</strong>
          ① 勾选要纳入产出的章节范围 → ② 点击星星调整 1~5 星重要度权重 → ③ 点击右上角“确认本次审阅”后回到对话输入“继续”。
        </div>
        <button class="ml-4 shrink-0 underline" @click="dismissOnboarding">跳过不再提示</button>
      </div>

      <!-- View Switcher Tabs -->
      <nav class="mx-auto mt-3 flex max-w-7xl gap-2 border-t border-slate-100 pt-2 text-sm">
        <button
          class="rounded-lg px-3 py-1.5 font-medium"
          :class="activeTab === 'view1' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'"
          @click="activeTab = 'view1'"
        >
          视图 1 · 资料角色与图表资产墙 ({{ state?.sources?.length || 0 }})
        </button>
        <button
          class="rounded-lg px-3 py-1.5 font-medium"
          :class="activeTab === 'view2' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'"
          @click="activeTab = 'view2'"
        >
          视图 2 · 中心知识树交互画布
        </button>
        <button
          class="rounded-lg px-3 py-1.5 font-medium"
          :class="activeTab === 'view3' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'"
          @click="activeTab = 'view3'"
        >
          视图 3 · 多态产物蓝图与精修台 ({{ state?.artifacts?.length || 0 }})
        </button>
      </nav>
    </header>

    <div v-if="toastMsg" class="fixed right-5 bottom-5 z-50 rounded-lg bg-slate-900 px-4 py-2 text-xs text-white shadow-lg">
      {{ toastMsg }}
    </div>

    <!-- Main Body -->
    <main class="mx-auto w-full max-w-7xl flex-1 p-5">
      <!-- ==================== VIEW 1: Sources & Assets Wall ==================== -->
      <section v-if="activeTab === 'view1'" class="space-y-6">
        <div v-if="remergeNotice" class="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          ⚠️ {{ remergeNotice }}
        </div>

        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <h2 class="mb-3 text-sm font-bold text-slate-800">已摄入资料与角色分配</h2>
          <div class="divide-y divide-slate-100">
            <div v-for="src in state?.sources || []" :key="src.doc_id" class="flex flex-wrap items-center justify-between gap-3 py-2.5 text-sm">
              <div>
                <span class="font-semibold text-slate-900">{{ src.file_name }}</span>
                <span class="ml-2 text-xs text-slate-500">
                  ({{ src.doc_id }} · {{ src.char_count }} 字 · {{ src.chunk_count }} 切片 · {{ src.asset_count }} 图表)
                </span>
              </div>
              <select
                :value="src.role"
                class="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium"
                @change="changeSourceRole(src.doc_id, ($event.target as HTMLSelectElement).value)"
              >
                <option value="primary_backbone">主干大纲源 (primary_backbone)</option>
                <option value="detail_reference">血肉参考源 (detail_reference)</option>
                <option value="style_sample">风格样板源 (style_sample)</option>
              </select>
            </div>
          </div>
        </div>

        <div>
          <h2 class="mb-3 text-sm font-bold text-slate-800">原书裁切图表、公式资产与重绘并排审核墙</h2>
          <div v-if="!sourceAssets.length" class="rounded-xl border border-dashed border-slate-300 p-8 text-center text-sm text-slate-500">
            当前项目暂无裁切出的图表或公式资产。
          </div>
          <div class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
            <div
              v-for="asset in sourceAssets"
              :key="asset.asset_id"
              class="rounded-xl border bg-white p-3 shadow-xs"
              :class="asset.excluded_by_user ? 'border-slate-200 opacity-50' : 'border-slate-200'"
            >
              <div class="mb-2 flex items-center justify-between text-xs text-slate-500">
                <span>{{ asset.asset_id }} · {{ asset.kind }}</span>
                <div class="flex gap-1.5">
                  <button class="rounded border border-slate-200 px-2 py-0.5 hover:bg-slate-50" @click="requestVlmReread(asset.asset_id)">
                    👁 视觉重读
                  </button>
                  <button
                    class="rounded border px-2 py-0.5"
                    :class="asset.excluded_by_user ? 'border-emerald-300 text-emerald-700' : 'border-rose-200 text-rose-600'"
                    @click="toggleExcludeAsset(asset.asset_id, !asset.excluded_by_user)"
                  >
                    {{ asset.excluded_by_user ? '恢复' : '✕ 剔除废图' }}
                  </button>
                </div>
              </div>

              <!-- Side-by-side comparison if redrawn exists -->
              <div class="grid gap-2" :class="redrawnBySource[asset.asset_id]?.length ? 'grid-cols-2' : 'grid-cols-1'">
                <div>
                  <div class="mb-1 text-[11px] font-medium text-slate-500">原书图</div>
                  <img :src="assetImgUrl(asset.file_rel_path)" class="max-h-44 w-full rounded border border-slate-100 object-contain" />
                </div>
                <div v-for="rd in redrawnBySource[asset.asset_id] || []" :key="rd.asset_id" class="border-l border-slate-200 pl-2">
                  <div class="mb-1 flex items-center justify-between text-[11px]">
                    <span class="font-semibold text-indigo-700">重绘图 ({{ rd.redraw?.review }})</span>
                  </div>
                  <img :src="assetImgUrl(rd.file_rel_path)" class="max-h-44 w-full rounded border border-indigo-100 object-contain" />
                  <div class="mt-1.5 flex gap-1.5 text-xs">
                    <button class="flex-1 rounded bg-emerald-600 py-0.5 text-white" @click="reviewRedraw(rd.asset_id, 'approved')">通过</button>
                    <button class="flex-1 rounded bg-rose-600 py-0.5 text-white" @click="reviewRedraw(rd.asset_id, 'rejected')">驳回</button>
                  </div>
                </div>
              </div>

              <div class="mt-2 text-xs font-semibold text-slate-800">{{ asset.caption_text || '（无显式图注）' }}</div>
              <div v-if="asset.context_excerpt" class="mt-1 line-clamp-2 text-xs text-slate-600">{{ asset.context_excerpt }}</div>
              <div v-if="asset.vlm_description" class="mt-1 rounded bg-indigo-50 p-1.5 text-xs text-indigo-900">
                VLM: {{ asset.vlm_description }}
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== VIEW 2: Canonical Knowledge Tree Canvas ==================== -->
      <section v-else-if="activeTab === 'view2'" class="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <!-- Left Tree Column -->
        <div class="lg:col-span-5 rounded-xl border border-slate-200 bg-white p-4">
          <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 class="text-sm font-bold text-slate-800">
              《中心知识树》 (v{{ state?.tree?.version || 0 }})
            </h2>
            <button
              v-if="multiSelectedNodeIds.length > 0"
              class="rounded-lg bg-amber-500 px-2.5 py-1 text-xs font-semibold text-white"
              @click="openPinForNodes(multiSelectedNodeIds)"
            >
              ✨ 多选交给 Agent ({{ multiSelectedNodeIds.length }})
            </button>
          </div>

          <div v-if="!state?.tree?.root_nodes?.length" class="py-8 text-center text-sm text-slate-500">
            尚未生成中心知识树初稿。
          </div>
          <div v-else class="space-y-1">
            <TreeNodeItem
              v-for="rn in state.tree.root_nodes"
              :key="rn.node_id"
              :node="rn"
              :selected-id="selectedNodeId"
              :multi-selected-ids="multiSelectedNodeIds"
              @select="selectNode"
              @toggle-included="patchTree([{ op: 'update_node', node_id: $event.nodeId, fields: { included: $event.included } }])"
              @set-importance="patchTree([{ op: 'update_node', node_id: $event.nodeId, fields: { importance: $event.importance } }])"
              @toggle-multi="toggleMultiNode"
            />
          </div>

          <div v-if="state?.tree" class="mt-4 flex gap-2 border-t border-slate-100 pt-3">
            <input
              v-model="newNodeTitle"
              placeholder="新增子节点标题…"
              class="flex-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
            />
            <button
              class="rounded-lg bg-slate-800 px-3 py-1 text-xs text-white"
              @click="
                newNodeTitle.trim() &&
                  patchTree([{ op: 'add_node', parent_id: selectedNodeId, title: newNodeTitle.trim(), summary: '' }]).then(() => (newNodeTitle = ''))
              "
            >
              + 新增节点
            </button>
          </div>
        </div>

        <!-- Right Node Detail & Atom Cards Wall -->
        <div class="lg:col-span-7 space-y-4">
          <div v-if="selectedNode" class="rounded-xl border border-slate-200 bg-white p-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-1 items-center gap-2">
                <input v-model="renameNodeTitle" class="rounded border border-slate-300 px-2 py-1 text-sm font-bold text-slate-900" />
                <button
                  class="rounded border border-slate-200 px-2 py-1 text-xs hover:bg-slate-50"
                  @click="patchTree([{ op: 'update_node', node_id: selectedNode.node_id, fields: { title: renameNodeTitle } }])"
                >
                  重命名
                </button>
              </div>
              <div class="flex items-center gap-2 text-xs">
                <button
                  class="rounded bg-indigo-50 px-2.5 py-1 font-medium text-indigo-700 hover:bg-indigo-100"
                  @click="openPinForNodes([selectedNode.node_id])"
                >
                  ✨ 交给 Agent
                </button>
                <button
                  class="rounded border border-rose-200 px-2 py-1 text-rose-600 hover:bg-rose-50"
                  @click="patchTree([{ op: 'delete_node', node_id: selectedNode.node_id }]).then(() => (selectedNodeId = null))"
                >
                  删除节点
                </button>
              </div>
            </div>

            <p class="mt-2 text-xs text-slate-600">{{ selectedNode.summary }}</p>

            <!-- User Annotation -->
            <div class="mt-3 flex gap-2">
              <input
                v-model="nodeAnnotationInput"
                placeholder="给该节点贴一条自然语言批注（如：本章重点考计算题）…"
                class="flex-1 rounded border border-slate-300 px-2.5 py-1 text-xs"
              />
              <button
                class="rounded bg-slate-700 px-2.5 py-1 text-xs text-white"
                @click="patchTree([{ op: 'update_node', node_id: selectedNode.node_id, fields: { user_annotation: nodeAnnotationInput } }])"
              >
                保存批注
              </button>
            </div>

            <!-- Yellow Multi-Book Conflict Cards -->
            <div v-if="selectedNode.conflicts?.length" class="mt-4 space-y-2">
              <div
                v-for="cf in selectedNode.conflicts"
                :key="cf.conflict_id"
                class="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950"
              >
                <div class="font-bold">⚡ 多书口径分歧：{{ cf.summary }}</div>
                <div class="mt-1.5 space-y-1">
                  <div v-for="(pos, pIdx) in cf.positions || []" :key="pIdx" class="flex items-center justify-between gap-2">
                    <span><strong>《{{ pos.doc_title }}》：</strong>{{ pos.stance }}</span>
                    <button
                      class="shrink-0 rounded bg-amber-600 px-2 py-0.5 text-[11px] text-white hover:bg-amber-700"
                      @click="patchTree([{ op: 'resolve_conflict', conflict_id: cf.conflict_id, resolution_policy: `统一按《${pos.doc_title}》口径：${pos.stance}` }])"
                    >
                      以此书为准
                    </button>
                  </div>
                </div>
                <div v-if="cf.resolution_policy" class="mt-1.5 font-semibold text-emerald-800">
                  ✓ 已裁决：{{ cf.resolution_policy }}
                </div>
              </div>
            </div>
          </div>

          <!-- 5-Type Knowledge Atom Cards Wall -->
          <div v-if="selectedNode" class="space-y-3">
            <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500">
              直属知识原子卡片 ({{ selectedNode.atom_ids?.length || 0 }})
            </h3>
            <div
              v-for="aid in selectedNode.atom_ids || []"
              :key="aid"
              class="rounded-xl border border-slate-200 bg-white p-3.5 text-sm shadow-xs"
            >
              <template v-if="state.atoms?.[aid]">
                <div class="mb-1.5 flex items-center justify-between text-xs">
                  <span class="rounded bg-indigo-50 px-2 py-0.5 font-semibold text-indigo-700">
                    {{ state.atoms[aid].type }}
                  </span>
                  <div class="flex items-center gap-2">
                    <span v-if="state.atoms[aid].origin !== 'extracted'" class="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                      🔒 {{ state.atoms[aid].origin }}
                    </span>
                    <button
                      class="text-rose-600 hover:underline"
                      @click="patchTree([{ op: 'delete_atom', atom_id: aid }])"
                    >
                      删除
                    </button>
                  </div>
                </div>
                <div class="font-semibold text-slate-900">{{ state.atoms[aid].title }}</div>
                <MarkdownText :text="state.atoms[aid].content" class="mt-1 text-slate-700" />
                <details class="mt-2 text-xs text-slate-500">
                  <summary class="cursor-pointer hover:text-slate-800">展开逐字引文与原文出处</summary>
                  <div v-for="(ref, ri) in state.atoms[aid].source_refs || []" :key="ri" class="mt-1 pl-2">
                    <div class="font-medium">{{ ref.doc_title }}</div>
                    <blockquote v-for="(q, qi) in ref.quotes || []" :key="qi" class="border-l-2 border-slate-300 pl-2 italic">
                      “{{ q.text }}”
                    </blockquote>
                  </div>
                </details>
              </template>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== VIEW 3: Blueprint & Artifact Studio ==================== -->
      <section v-else class="space-y-5">
        <div class="flex flex-wrap items-center gap-2">
          <button
            v-for="art in state?.artifacts || []"
            :key="art.meta.artifact_id"
            class="rounded-lg border px-3 py-1.5 text-xs font-semibold"
            :class="
              selectedArtifactId === art.meta.artifact_id
                ? 'border-indigo-600 bg-indigo-600 text-white'
                : 'border-slate-300 bg-white text-slate-700'
            "
            @click="selectedArtifactId = art.meta.artifact_id"
          >
            {{ art.meta.artifact_id }} · {{ art.meta.kind }} ({{ art.meta.state }})
            <span v-if="art.meta.stale" class="ml-1 text-amber-300">⚠️Stale</span>
          </button>
        </div>

        <div v-if="!selectedArtifact" class="rounded-xl border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">
          当前尚无产物蓝图或草稿。确认《中心知识树》后可让 Agent 生成考题、教案、PPT、视频稿或文案。
        </div>

        <template v-else-if="selectedArtifact.meta.kind === 'exam'">
          <!-- Top Half: Exam Two-Way Specification Quota Sliders -->
          <div v-if="selectedArtifact.blueprint" class="rounded-xl border border-slate-200 bg-white p-4">
            <div class="mb-3 flex items-center justify-between">
              <h2 class="text-sm font-bold text-slate-800">
                《章节 × 题型双向细目配额表》 (总题量: {{ selectedArtifact.blueprint.total_items }})
              </h2>
              <span class="text-xs text-slate-500">拖动滑块实时落盘更新配额</span>
            </div>
            <div class="space-y-2.5">
              <div
                v-for="(cell, cIdx) in selectedArtifact.blueprint.cells || []"
                :key="cIdx"
                class="flex items-center gap-3 text-xs"
              >
                <span class="w-48 truncate font-medium text-slate-800">
                  {{ allNodesMap[cell.node_id]?.title || cell.node_id }}
                </span>
                <span class="w-28 rounded bg-slate-100 px-2 py-0.5 text-center">{{ cell.item_type }}</span>
                <span class="w-16 text-slate-500">{{ cell.difficulty }}</span>
                <input
                  type="range"
                  min="0"
                  max="20"
                  :value="cell.count"
                  class="flex-1 accent-indigo-600"
                  @change="
                    (() => {
                      const cells = selectedArtifact.blueprint.cells.map((c: any, i: number) =>
                        i === cIdx ? { ...c, count: Number(($event.target as HTMLInputElement).value) } : c,
                      )
                      saveBlueprintChange({ ...selectedArtifact.blueprint, cells })
                    })()
                  "
                />
                <span class="w-10 text-right font-bold text-indigo-700">{{ cell.count }} 题</span>
              </div>
            </div>
          </div>

          <!-- Bottom Half: Exam Question Review & Interactive Quiz Cards -->
          <div v-if="selectedArtifact.draft?.items?.length" class="space-y-3">
            <div class="flex items-center justify-between">
              <h3 class="text-sm font-bold text-slate-800">
                题目审校与交互刷题卡片 ({{ selectedArtifact.draft.items.length }} 题)
              </h3>
              <button
                class="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs hover:bg-slate-50"
                @click="apiPost('/api/studio/practice', { artifact_id: selectedArtifact.meta.artifact_id, action: 'reset' }).then(reload)"
              >
                重置刷题记录
              </button>
            </div>
            <QuestionCard
              v-for="(it, idx) in selectedArtifact.draft.items"
              :key="it.item_id"
              :item="it"
              :index="idx"
              :assets-by-id="assetsById"
              :practice-entry="selectedArtifact.practice_session?.answers?.[it.item_id]"
              @answer="submitPractice"
              @self-check="submitSelfCheck"
              @edit-item="editDraftItem"
              @delete-item="deleteDraftItem"
              @pin-regenerate="openPinForItem"
            />
          </div>
        </template>

        <!-- Narrative Mode: Left High-Value Assets Drawer + Right Draggable Storyboard Cards -->
        <div v-else class="grid grid-cols-1 gap-5 lg:grid-cols-12">
          <div class="lg:col-span-4 rounded-xl border border-slate-200 bg-white p-4">
            <h3 class="mb-2 text-xs font-bold uppercase text-slate-500">原书图表抽屉（拖拽至右侧分镜绑定）</h3>
            <div class="space-y-2">
              <div
                v-for="asset in sourceAssets.filter((a: any) => !a.excluded_by_user)"
                :key="asset.asset_id"
                draggable="true"
                class="cursor-grab rounded-lg border border-slate-200 p-2 text-xs hover:border-indigo-400"
                @dragstart="dragAssetId = asset.asset_id"
              >
                <div
                  v-if="asset.kind === 'video' || asset.kind === 'audio'"
                  class="mb-1 flex h-16 items-center justify-center rounded bg-slate-100 font-semibold text-indigo-700"
                >
                  {{ asset.kind === 'video' ? '🎬 视频素材' : '🎧 音频素材' }}
                </div>
                <img v-else :src="assetImgUrl(asset.file_rel_path)" class="mb-1 max-h-24 w-full object-contain" />
                <div class="truncate font-medium">{{ asset.caption_text || asset.asset_id }}</div>
              </div>
            </div>
          </div>

          <div class="lg:col-span-8 space-y-3">
            <div v-if="selectedArtifact.blueprint" class="rounded-xl border border-slate-200 bg-white p-4">
              <h3 class="mb-3 text-sm font-bold text-slate-800">
                分镜 / 章节大纲卡片流（可拖拽调序或拖入左侧图表绑定）
              </h3>
              <div class="space-y-2.5">
                <div
                  v-for="(sec, sIdx) in selectedArtifact.blueprint.sections || []"
                  :key="sec.section_id"
                  draggable="true"
                  class="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm"
                  @dragstart="dragSectionIdx = sIdx"
                  @dragover.prevent
                  @drop.prevent="dragAssetId ? onDropAssetOntoCard(sIdx) : onDropNarrativeCard(sIdx)"
                >
                  <div class="flex items-center justify-between">
                    <span class="font-semibold text-slate-900">
                      {{ sIdx + 1 }}. [{{ sec.role }}] {{ sec.title }}
                    </span>
                    <span class="text-xs font-medium text-indigo-700">
                      预算: {{ sec.budget }} {{ selectedArtifact.blueprint.budget?.unit }}
                    </span>
                  </div>
                  <div v-if="sec.asset_ids?.length" class="mt-2 flex flex-wrap gap-2">
                    <span
                      v-for="aid in sec.asset_ids"
                      :key="aid"
                      class="inline-flex items-center gap-1 rounded bg-indigo-100 px-2 py-0.5 text-xs text-indigo-800"
                    >
                      🖼 {{ aid }}
                      <button class="ml-1 font-bold" @click="unbindAssetFromCard(sIdx, aid)">×</button>
                    </span>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="selectedArtifact.exported_html_files?.length" class="flex flex-wrap items-center gap-2 rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-xs">
              <span class="font-bold text-indigo-900">🎉 已生成富媒体互动课件：</span>
              <a
                v-for="hfile in selectedArtifact.exported_html_files"
                :key="hfile"
                :href="`/api/studio/export-file/${selectedArtifact.meta.artifact_id}/${hfile}`"
                target="_blank"
                rel="noopener"
                class="rounded-lg bg-indigo-600 px-3 py-1.5 font-semibold text-white hover:bg-indigo-700"
              >
                ▶ 放映 {{ hfile }}
              </a>
            </div>

            <div v-if="selectedArtifact.draft?.items?.length" class="space-y-2.5">
              <h3 class="text-sm font-bold text-slate-800">已生成正文草稿条目 ({{ selectedArtifact.draft.items.length }})</h3>
              <div
                v-for="nit in selectedArtifact.draft.items"
                :key="nit.item_id"
                class="rounded-xl border border-slate-200 bg-white p-3.5 text-sm"
              >
                <div class="flex items-center justify-between text-xs text-slate-500">
                  <span>{{ nit.item_id }} · {{ nit.page_type || nit.layout || nit.role }}</span>
                  <button class="text-indigo-700 hover:underline" @click="openPinForItem(nit.item_id)">✨ 交给 Agent 重写</button>
                </div>
                <div v-if="nit.title" class="mt-1 font-bold text-slate-900">{{ nit.title }}</div>
                <MarkdownText :text="nit.narration || nit.text || nit.teacher_activity || (nit.bullets || []).join('\n- ')" class="mt-1 text-slate-700" />
              </div>
            </div>
          </div>
        </div>
      </section>
    </main>

    <!-- 4-Slot Configuration Modal (reads recommendations dynamically, never stores plaintext keys in .kb/) -->
    <div v-if="showSlotModal" class="fixed inset-0 z-40 flex items-center justify-center bg-black/40 p-4">
      <div class="max-h-[85vh] w-full max-w-2xl overflow-y-auto rounded-2xl bg-white p-5 shadow-xl">
        <div class="mb-4 flex items-center justify-between">
          <h2 class="text-base font-bold">四大语义模型槽位配置</h2>
          <button class="text-sm text-slate-500" @click="showSlotModal = false">关闭</button>
        </div>
        <div class="space-y-4">
          <div v-for="slot in state?.slots || []" :key="slot.slot_id" class="rounded-xl border border-slate-200 p-3.5 text-xs">
            <div class="font-bold text-slate-900">{{ slot.ui_title }}</div>
            <div class="mb-2 text-slate-500">{{ slot.description }}</div>
            <div class="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <select v-model="slot.mode" class="rounded border border-slate-300 p-1.5">
                <option value="fallback">默认兜底 ({{ slot.default_fallback || slot.fallback_mode }})</option>
                <option value="openai_compatible">OpenAI 兼容端点</option>
                <option v-if="slot.slot_id !== 'tts_synthesizer'" value="local_ollama">本机 Ollama</option>
                <option v-if="slot.slot_id === 'tts_synthesizer'" value="azure_speech">Azure Speech 语音 API</option>
              </select>
              <input
                v-if="slot.mode === 'azure_speech'"
                v-model="slot.azure_region"
                placeholder="Azure Region (如 eastasia)"
                class="rounded border border-slate-300 p-1.5"
              />
              <input
                v-else
                v-model="slot.base_url"
                placeholder="Base URL (如 http://127.0.0.1:11434)"
                class="rounded border border-slate-300 p-1.5"
              />
              <input
                v-if="slot.slot_id === 'tts_synthesizer'"
                v-model="slot.voice"
                placeholder="音色 (如 zh-CN-XiaoxiaoNeural / alloy)"
                class="rounded border border-slate-300 p-1.5"
              />
              <input v-else v-model="slot.model" placeholder="Model 名称" class="rounded border border-slate-300 p-1.5" />
            </div>
            <div v-if="slot.mode === 'openai_compatible' || slot.mode === 'azure_speech'" class="mt-2 flex gap-2">
              <input
                v-model="slotApiKeys[slot.slot_id]"
                type="password"
                placeholder="录入新 API Key（存入系统钥匙串，不进 .kb/）"
                class="flex-1 rounded border border-slate-300 p-1.5"
              />
              <button class="rounded bg-indigo-600 px-3 py-1.5 font-medium text-white" @click="saveSlot(slot)">保存</button>
            </div>
            <div v-else class="mt-2 flex justify-end">
              <button class="rounded bg-indigo-600 px-3 py-1.5 font-medium text-white" @click="saveSlot(slot)">保存</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Pinned Request Modal -->
    <div v-if="showPinModal" class="fixed inset-0 z-40 flex items-center justify-center bg-black/40 p-4">
      <div class="w-full max-w-md rounded-2xl bg-white p-5 shadow-xl">
        <h3 class="mb-2 text-sm font-bold text-slate-900">✨ 交给 Agent 局部修改 ({{ pinTargetIds.join(', ') }})</h3>
        <textarea
          v-model="pinInstruction"
          rows="3"
          placeholder="输入修改意图，例如：结合第1章与第2章加出 2 道综合故障排查题…"
          class="w-full rounded-lg border border-slate-300 p-2.5 text-sm"
        />
        <div class="mt-3 flex justify-end gap-2 text-xs">
          <button class="rounded border border-slate-300 px-3 py-1.5" @click="showPinModal = false">取消</button>
          <button class="rounded bg-indigo-600 px-3.5 py-1.5 font-semibold text-white" @click="submitPinRequest">提交待办</button>
        </div>
      </div>
    </div>
  </div>
</template>
