<script setup>
// Public page: free status feed for everyone, auto-refreshes every 60s.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import * as monitorsApi from '../api/monitors'
import IncidentList from '../components/IncidentList.vue'
import StatusBadge from '../components/StatusBadge.vue'
import StatusBanner from '../components/StatusBanner.vue'
import UptimeBars from '../components/UptimeBars.vue'
import { formatDateTime, formatMs, formatUptime, kindLabel, timeAgo } from '../utils/format'
import { logger } from '../utils/logger'
import { padDailySeries } from '../utils/series'

const feed = ref(null)
const loading = ref(true)
const error = ref('')
const lastUpdated = ref(null)
const monitors = computed(() => feed.value?.monitors || [])
const maintenance = computed(() => feed.value?.maintenance || [])
const activeIncidents = computed(() => feed.value?.active_incidents || [])
const pastIncidents = computed(() => feed.value?.past_incidents || [])
let timer = null

async function load() {
  try {
    feed.value = await monitorsApi.publicMonitors()
    lastUpdated.value = new Date()
    error.value = ''
  } catch (e) {
    error.value = e.message
    logger.error('public feed load failed', e.message)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  load()
  timer = setInterval(load, 60000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div class="container">
    <div class="text-center">
      <h1 class="text-3xl font-extrabold tracking-tight">System Status</h1>
      <p class="text-muted mt-2">Live availability for every monitored site — free, no account needed.</p>
      <p v-if="lastUpdated" class="text-xs text-muted mt-1">
        Last refreshed {{ timeAgo(lastUpdated.toISOString()) }} · auto-updates every 60s
      </p>
    </div>

    <div v-if="error" class="error-box mt-6">{{ error }}</div>

    <div v-if="loading" class="empty-state mt-6">Loading status…</div>

    <template v-else-if="feed">
      <StatusBanner :overall="feed.overall" :maintenance="maintenance" />

      <div v-if="maintenance.length" class="card mt-4 text-sm">
        <p class="font-medium">Scheduled maintenance in progress</p>
        <ul class="text-muted mt-2">
          <li v-for="window in maintenance" :key="window.id">
            {{ window.monitor_name }} — until {{ formatDateTime(window.ends_at) }}
            <span v-if="window.note">· {{ window.note }}</span>
          </li>
        </ul>
      </div>

      <IncidentList title="Current incidents" :incidents="activeIncidents" empty-text="No active incidents." />

      <div v-if="monitors.length === 0" class="empty-state mt-6">
        <p class="font-medium">No monitored sites yet</p>
        <p class="text-sm mt-1">Add your own site for free and it will appear here.</p>
      </div>

      <div v-else class="monitor-grid mt-6">
        <article v-for="m in monitors" :key="m.id" class="card">
          <div class="flex justify-between items-start gap-2">
            <div class="flex-1 min-w-0 truncate">
              <h3 class="font-semibold truncate">{{ m.name }}</h3>
              <p class="text-xs text-muted">{{ kindLabel(m.kind) }}</p>
              <a :href="m.url" target="_blank" rel="noopener" class="text-xs text-muted truncate monitor-url">{{ m.url }}</a>
            </div>
            <StatusBadge :status="m.last_status" />
          </div>
          <div v-if="m.uptime_30d_series && m.uptime_30d_series.length" class="mt-3">
            <UptimeBars :buckets="padDailySeries(m.uptime_30d_series)" legend />
            <p class="text-xs text-muted mt-1">Uptime over the last 30 days, one bar per day</p>
          </div>
          <div class="flex justify-start text-xs text-muted mt-3 flex-wrap gap-2">
            <span v-if="['http', 'keyword'].includes(m.kind)">
              Response <strong>{{ formatMs(m.last_response_ms) }}</strong>
            </span>
            <span>Checked <strong>{{ timeAgo(m.last_checked_at) }}</strong></span>
            <span>24h <strong>{{ formatUptime(m.uptime_24h) }}</strong></span>
            <span>7d <strong>{{ formatUptime(m.uptime_7d) }}</strong></span>
            <span>30d <strong>{{ formatUptime(m.uptime_30d) }}</strong></span>
          </div>
        </article>
      </div>

      <IncidentList
        v-if="pastIncidents.length"
        title="Past incidents"
        :incidents="pastIncidents"
        resolved
      />
    </template>

    <div class="text-center mt-8">
      <router-link :to="{ name: 'register' }" class="btn btn-primary btn-lg">Monitor your own site — free</router-link>
    </div>
  </div>
</template>
