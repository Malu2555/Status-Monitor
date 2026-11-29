<script setup>
// Page-level health banner: green / amber / red, plus a maintenance chip.
import { computed } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  overall: { type: String, default: 'unknown' }, // up | degraded | down | unknown
  maintenance: { type: Array, default: () => [] },
})

const TONES = {
  up: { label: 'All systems operational', icon: 'check-circle' },
  degraded: { label: 'Degraded performance', icon: 'refresh' },
  down: { label: 'Major outage', icon: 'bell' },
  unknown: { label: 'Awaiting status data', icon: 'refresh' },
}

const tone = computed(() => (TONES[props.overall] ? props.overall : 'unknown'))
const label = computed(() => TONES[tone.value].label)
const icon = computed(() => TONES[tone.value].icon)
</script>

<template>
  <div class="status-summary" :class="'is-' + tone" role="status">
    <span class="status-summary-icon"><AppIcon :name="icon" :size="20" /></span>
    <span>{{ label }}</span>
    <span v-if="maintenance.length" class="status-summary-meta">
      <span class="maintenance-chip">Under maintenance</span>
    </span>
  </div>
</template>
