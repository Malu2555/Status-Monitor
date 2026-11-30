<script setup>
// One bar per uptime bucket: green healthy / amber partial / red down, and a
// hollow bar when no checks were made in that interval (paused monitor, app
// downtime, or before the monitor existed) — so "offline" and "no data" can
// never be confused.
defineProps({
  buckets: { type: Array, default: () => [] },
  legend: { type: Boolean, default: false },
})

function tone(b) {
  if (!b.samples) return 'empty'
  if (b.up_ratio >= 0.9) return 'up'
  if (b.up_ratio >= 0.5) return 'warn'
  return 'down'
}

function tip(b) {
  if (!b.samples) return 'No checks were made in this interval'
  return `${b.samples} check(s) · ${Math.round(b.up_ratio * 100)}% up`
}
</script>

<template>
  <div>
    <div class="uptime-bars">
      <span
        v-for="(b, i) in buckets"
        :key="i"
        class="uptime-bars__bar"
        :class="`is-${tone(b)}`"
        :title="tip(b)"
      ></span>
    </div>
    <p v-if="legend" class="uptime-bars__legend" aria-hidden="true">
      <span><i class="is-up"></i>Up</span>
      <span><i class="is-warn"></i>Partial</span>
      <span><i class="is-down"></i>Down</span>
      <span><i class="is-empty"></i>No checks</span>
    </p>
  </div>
</template>
