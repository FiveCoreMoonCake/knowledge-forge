<script setup lang="ts">
/**
 * Adapted from Exameow QuestionCard.vue (Apache-2.0, spec 2.2 & 6.4):
 * Refactored to hold zero localStorage state — all answers, edits, and Pin regenerate
 * requests are dispatched as edit intents to the KnowledgeForge daemon.
 */
import { computed, ref } from 'vue'
import MarkdownText from './MarkdownText.vue'
import { assetImgUrl } from '@/api'

const props = defineProps<{
  item: any
  index: number
  assetsById: Record<string, any>
  practiceEntry?: { user_answer: string; is_correct: boolean | null; submitted: boolean }
}>()

const emit = defineEmits<{
  (e: 'answer', payload: { item_id: string; user_answer: string }): void
  (e: 'selfCheck', payload: { item_id: string; is_correct: boolean }): void
  (e: 'editItem', payload: any): void
  (e: 'deleteItem', itemId: string): void
  (e: 'pinRegenerate', itemId: string): void
}>()

const editing = ref(false)
const showSource = ref(false)
const draftStem = ref(props.item.stem || '')
const draftAnswer = ref(props.item.answer || '')
const draftExplanation = ref(props.item.explanation || '')
const multiSelected = ref<string[]>([])
const textInput = ref('')

const typeLabelMap: Record<string, string> = {
  single_choice: '单选题',
  multiple_choice: '多选题',
  true_false: '判断题',
  fill_blank: '填空题',
  short_answer: '简答题',
}

const submitted = computed(() => Boolean(props.practiceEntry?.submitted))

function toggleMulti(key: string) {
  if (submitted.value) return
  const s = new Set(multiSelected.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  multiSelected.value = Array.from(s).sort()
}

function saveEdit() {
  emit('editItem', {
    item_id: props.item.item_id,
    stem: draftStem.value,
    answer: draftAnswer.value,
    explanation: draftExplanation.value,
  })
  editing.value = false
}
</script>

<template>
  <div class="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
    <div class="mb-2 flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2 text-xs">
        <span class="rounded-md bg-indigo-50 px-2 py-0.5 font-semibold text-indigo-700">
          #{{ index + 1 }} {{ typeLabelMap[item.type] || item.type }}
        </span>
        <span class="rounded-md bg-slate-100 px-2 py-0.5 text-slate-600">{{ item.difficulty }}</span>
        <span v-if="item.is_cross_chapter" class="rounded-md bg-amber-100 px-2 py-0.5 text-amber-800">跨章综合</span>
        <span v-if="item.origin === 'user_edited'" class="rounded-md bg-emerald-50 px-2 py-0.5 text-emerald-700">已手改</span>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <button class="rounded border border-slate-200 px-2 py-1 hover:bg-slate-50" @click="showSource = !showSource">
          {{ showSource ? '收起出处' : '原文溯源' }}
        </button>
        <button class="rounded border border-slate-200 px-2 py-1 hover:bg-slate-50" @click="editing = !editing">
          {{ editing ? '取消编辑' : '编辑题目' }}
        </button>
        <button class="rounded border border-indigo-200 bg-indigo-50 px-2 py-1 text-indigo-700 hover:bg-indigo-100" @click="emit('pinRegenerate', item.item_id)">
          ✨ 换角度重出
        </button>
        <button class="rounded border border-rose-200 px-2 py-1 text-rose-600 hover:bg-rose-50" @click="emit('deleteItem', item.item_id)">
          删除
        </button>
      </div>
    </div>

    <div v-if="editing" class="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
      <label class="block text-xs font-medium text-slate-600">题干</label>
      <textarea v-model="draftStem" rows="2" class="w-full rounded border border-slate-300 bg-white p-2" />
      <div class="grid grid-cols-2 gap-2">
        <div>
          <label class="block text-xs font-medium text-slate-600">标准答案</label>
          <input v-model="draftAnswer" class="w-full rounded border border-slate-300 bg-white p-1.5" />
        </div>
        <div>
          <label class="block text-xs font-medium text-slate-600">解析</label>
          <input v-model="draftExplanation" class="w-full rounded border border-slate-300 bg-white p-1.5" />
        </div>
      </div>
      <button class="rounded bg-indigo-600 px-3 py-1 text-xs font-medium text-white" @click="saveEdit">保存修改</button>
    </div>

    <template v-else>
      <MarkdownText :text="item.stem" class="mb-3 text-sm font-medium text-slate-900" />

      <div v-if="item.asset_ids?.length" class="mb-3 flex flex-wrap gap-3">
        <img
          v-for="aid in item.asset_ids"
          :key="aid"
          :src="assetsById[aid] ? assetImgUrl(assetsById[aid].file_rel_path) : ''"
          class="max-h-44 rounded border border-slate-200 object-contain"
        />
      </div>

      <!-- Single / Multiple choice -->
      <div v-if="item.type === 'single_choice'" class="space-y-1.5">
        <button
          v-for="opt in item.options || []"
          :key="opt.key"
          class="flex w-full items-center gap-2 rounded-lg border px-3 py-2 text-left text-sm transition"
          :class="
            submitted
              ? opt.key === item.answer
                ? 'border-emerald-500 bg-emerald-50'
                : practiceEntry?.user_answer === opt.key
                  ? 'border-rose-400 bg-rose-50'
                  : 'border-slate-200'
              : 'border-slate-200 hover:border-indigo-400'
          "
          @click="!submitted && emit('answer', { item_id: item.item_id, user_answer: opt.key })"
        >
          <span class="font-semibold">{{ opt.key }}.</span>
          <MarkdownText :text="opt.text" inline />
        </button>
      </div>

      <div v-else-if="item.type === 'multiple_choice'" class="space-y-1.5">
        <button
          v-for="opt in item.options || []"
          :key="opt.key"
          class="flex w-full items-center gap-2 rounded-lg border px-3 py-2 text-left text-sm"
          :class="multiSelected.includes(opt.key) ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'"
          @click="toggleMulti(opt.key)"
        >
          <span class="font-semibold">{{ opt.key }}.</span>
          <MarkdownText :text="opt.text" inline />
        </button>
        <button
          v-if="!submitted && multiSelected.length > 0"
          class="mt-1 rounded bg-indigo-600 px-3 py-1 text-xs text-white"
          @click="emit('answer', { item_id: item.item_id, user_answer: multiSelected.join('') })"
        >
          提交多选答案 ({{ multiSelected.join('') }})
        </button>
      </div>

      <div v-else-if="item.type === 'true_false'" class="flex gap-3">
        <button
          v-for="[lbl, val] in [['A. 对 (True)', 'A'], ['B. 错 (False)', 'B']]"
          :key="val"
          class="rounded-lg border border-slate-200 px-4 py-1.5 text-sm hover:border-indigo-400"
          @click="!submitted && emit('answer', { item_id: item.item_id, user_answer: val })"
        >
          {{ lbl }}
        </button>
      </div>

      <div v-else class="flex items-center gap-2">
        <input
          v-model="textInput"
          :disabled="submitted"
          placeholder="输入作答内容…"
          class="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        />
        <button
          v-if="!submitted && item.type === 'fill_blank'"
          class="rounded bg-indigo-600 px-3 py-1.5 text-xs text-white"
          @click="emit('answer', { item_id: item.item_id, user_answer: textInput })"
        >
          判分
        </button>
        <template v-else-if="!submitted && item.type === 'short_answer'">
          <button class="rounded bg-emerald-600 px-2.5 py-1.5 text-xs text-white" @click="emit('selfCheck', { item_id: item.item_id, is_correct: true })">自评答对</button>
          <button class="rounded bg-rose-600 px-2.5 py-1.5 text-xs text-white" @click="emit('selfCheck', { item_id: item.item_id, is_correct: false })">自评需复习</button>
        </template>
      </div>

      <div v-if="submitted" class="mt-3 rounded-lg bg-slate-50 p-3 text-xs text-slate-700">
        <div class="font-semibold" :class="practiceEntry?.is_correct ? 'text-emerald-700' : 'text-rose-700'">
          {{ practiceEntry?.is_correct ? '✓ 回答正确' : '✗ 回答有误' }} · 标准答案：{{ item.answer }}
        </div>
        <MarkdownText v-if="item.explanation" :text="item.explanation" class="mt-1" />
      </div>

      <div v-if="showSource" class="mt-3 rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-xs text-slate-700">
        <div class="mb-1 font-semibold text-amber-900">绑定的原文逐字引文（溯源）：</div>
        <div v-for="(ref, rIdx) in item.source_refs || []" :key="rIdx" class="space-y-1">
          <div class="font-medium">{{ ref.doc_title }} ({{ (ref.chunk_ids || []).join(', ') }})</div>
          <blockquote v-for="(q, qIdx) in ref.quotes || []" :key="qIdx" class="border-l-2 border-amber-400 pl-2 italic">
            “{{ q.text }}”
          </blockquote>
        </div>
      </div>
    </template>
  </div>
</template>
