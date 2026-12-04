<script setup lang="ts">
import { computed } from 'vue'
import { renderInlineMarkdown, renderMarkdown } from '@/utils/markdown'

const props = defineProps<{
  text: string
  inline?: boolean
}>()

const html = computed(() =>
  props.inline ? renderInlineMarkdown(props.text || '') : renderMarkdown(props.text || ''),
)
</script>

<template>
  <component :is="inline ? 'span' : 'div'" class="markdown-body" v-html="html" />
</template>
