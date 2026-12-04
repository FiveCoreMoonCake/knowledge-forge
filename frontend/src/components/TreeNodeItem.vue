<script setup lang="ts">
defineProps<{
  node: any
  selectedId: string | null
  multiSelectedIds: string[]
}>()

const emit = defineEmits<{
  (e: 'select', nodeId: string): void
  (e: 'toggleIncluded', payload: { nodeId: string; included: boolean }): void
  (e: 'setImportance', payload: { nodeId: string; importance: number }): void
  (e: 'toggleMulti', nodeId: string): void
}>()
</script>

<template>
  <div class="pl-2">
    <div
      class="flex items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-sm transition cursor-pointer"
      :class="selectedId === node.node_id ? 'bg-indigo-50 ring-1 ring-indigo-300' : 'hover:bg-slate-100'"
      @click="emit('select', node.node_id)"
    >
      <div class="flex min-w-0 items-center gap-1.5">
        <input
          type="checkbox"
          :checked="node.included !== false"
          title="纳入生成范围"
          @click.stop
          @change="emit('toggleIncluded', { nodeId: node.node_id, included: ($event.target as HTMLInputElement).checked })"
        />
        <input
          type="checkbox"
          :checked="multiSelectedIds.includes(node.node_id)"
          title="多选节点交给 Agent"
          class="accent-amber-600"
          @click.stop
          @change="emit('toggleMulti', node.node_id)"
        />
        <span class="truncate font-medium" :class="node.included === false ? 'line-through text-slate-400' : 'text-slate-800'">
          {{ node.title }}
        </span>
        <span v-if="node.cross_source_count > 1" class="shrink-0 rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800">
          {{ node.cross_source_count }} 本书共现
        </span>
        <span v-if="node.conflicts?.length" class="shrink-0 rounded bg-amber-200 px-1.5 py-0.5 text-[11px] font-semibold text-amber-900">
          ⚡ 冲突 {{ node.conflicts.length }}
        </span>
        <span v-if="node.user_locked_fields?.length" class="shrink-0 rounded bg-slate-200 px-1 py-0.5 text-[10px] text-slate-600" :title="'已锁定: ' + node.user_locked_fields.join(', ')">
          🔒 已锁定
        </span>
      </div>

      <div class="flex shrink-0 items-center gap-0.5 text-xs" @click.stop>
        <button
          v-for="s in 5"
          :key="s"
          class="leading-none"
          :class="s <= (node.importance || 3) ? 'text-amber-400' : 'text-slate-300'"
          @click="emit('setImportance', { nodeId: node.node_id, importance: s })"
        >
          ★
        </button>
      </div>
    </div>

    <div v-if="node.children?.length" class="ml-3 border-l border-slate-200">
      <TreeNodeItem
        v-for="ch in node.children"
        :key="ch.node_id"
        :node="ch"
        :selected-id="selectedId"
        :multi-selected-ids="multiSelectedIds"
        @select="emit('select', $event)"
        @toggle-included="emit('toggleIncluded', $event)"
        @set-importance="emit('setImportance', $event)"
        @toggle-multi="emit('toggleMulti', $event)"
      />
    </div>
  </div>
</template>
