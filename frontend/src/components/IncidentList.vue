<script setup>
// Active or resolved incidents, shared by both public status surfaces.
import { incidentDuration, timeAgo } from '../utils/format'

defineProps({
  title: { type: String, default: 'Current incidents' },
  incidents: { type: Array, default: () => [] },
  resolved: { type: Boolean, default: false },
  emptyText: { type: String, default: '' },
})
</script>

<template>
  <section v-if="incidents.length || emptyText" class="incident-section">
    <h2 class="text-lg font-semibold">{{ title }}</h2>
    <p v-if="!incidents.length" class="text-sm text-muted mt-2">{{ emptyText }}</p>
    <div v-else class="incident-list mt-3">
      <article
        v-for="incident in incidents"
        :key="`${incident.monitor_id}-${incident.started_at}`"
        class="card incident-card"
        :class="{ 'is-resolved': resolved }"
      >
        <div class="flex justify-between items-start gap-2 flex-wrap">
          <h3 class="font-semibold">{{ incident.monitor_name }}</h3>
          <span class="text-xs text-muted">
            <template v-if="resolved">Resolved {{ timeAgo(incident.ended_at) }}</template>
            <template v-else>Down since {{ timeAgo(incident.started_at) }}</template>
          </span>
        </div>
        <p class="text-xs text-muted mt-1">
          <template v-if="resolved">Lasted {{ incidentDuration(incident) }}</template>
          <template v-else>Ongoing for {{ incidentDuration(incident) }}</template>
          <template v-if="incident.checks_down > 1">
            · {{ incident.checks_down }} failed checks
          </template>
        </p>
        <p v-if="incident.postmortem" class="text-sm mt-2 incident-card__postmortem">
          {{ incident.postmortem }}
        </p>
      </article>
    </div>
  </section>
</template>
