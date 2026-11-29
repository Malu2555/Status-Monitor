<script setup>
// One row in the monitors list: status dot + name/url, latency, status, checked.
// Clicking anywhere (row or URL text) opens the monitor's detail page; the
// small globe control is the explicit way to open the monitored site itself.
import { computed } from 'vue'
import { formatMs, kindLabel, timeAgo } from '../utils/format'
import AppIcon from './AppIcon.vue'
import StatusBadge from './StatusBadge.vue'

const props = defineProps({
  monitor: { type: Object, required: true },
})

defineEmits(['select', 'edit', 'delete'])

const isHttp = computed(() => ['http', 'keyword'].includes(props.monitor.kind))
const isHeartbeat = computed(() => props.monitor.kind === 'heartbeat')
const dotClass = computed(() => `dot-${props.monitor.last_status || 'unknown'}`)

const responseText = computed(() => {
  if (isHttp.value) return formatMs(props.monitor.last_response_ms)
  if (isHeartbeat.value) return timeAgo(props.monitor.last_ping_at)
  return kindLabel(props.monitor.kind)
})
</script>

<template>
  <div
    class="monitor-row"
    role="button"
    tabindex="0"
    @click="$emit('select', monitor)"
    @keydown.enter="$emit('select', monitor)"
  >
    <div class="monitor-row__main">
      <span class="status-dot" :class="dotClass"></span>
      <div>
        <span class="monitor-row__name">{{ monitor.name }}</span>
        <span class="monitor-row__kind">· {{ kindLabel(monitor.kind) }}</span>
        <span v-if="monitor.url" class="monitor-row__url-row">
          <button
            type="button"
            class="monitor-row__url truncate"
            title="Open monitor details"
            @click.stop="$emit('select', monitor)"
          >
            {{ monitor.url }}
          </button>
          <a
            :href="monitor.url"
            target="_blank"
            rel="noopener"
            class="monitor-row__visit"
            title="Open the monitored site in a new tab"
            aria-label="Open the monitored site in a new tab"
            @click.stop
          >
            <AppIcon name="globe" :size="12" />
          </a>
        </span>
      </div>
    </div>
    <div class="monitor-row__perf text-sm text-muted">{{ responseText }}</div>
    <div class="monitor-row__status"><StatusBadge :status="monitor.last_status" /></div>
    <div class="monitor-row__checked text-xs text-muted">{{ timeAgo(monitor.last_checked_at) }}</div>
    <div class="monitor-row__actions">
      <button class="btn btn-ghost btn-sm" @click.stop="$emit('edit', monitor)">Edit</button>
      <button class="btn btn-danger btn-sm" @click.stop="$emit('delete', monitor)">Delete</button>
    </div>
  </div>
</template>
