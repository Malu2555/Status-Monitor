// Monitor endpoints: private CRUD + stats, and the free public feed.

import { apiFetch } from './client'

export const listMonitors = () => apiFetch('/monitors')

export const getMonitor = (id) => apiFetch(`/monitors/${id}`)

export const getOverview = () => apiFetch('/monitors/overview')

export const createMonitor = (payload) => apiFetch('/monitors', { method: 'POST', body: payload })

export const updateMonitor = (id, payload) => apiFetch(`/monitors/${id}`, { method: 'PATCH', body: payload })

export const deleteMonitor = (id) => apiFetch(`/monitors/${id}`, { method: 'DELETE' })

export const monitorStats = (id, hours = 24) => apiFetch(`/monitors/${id}/stats?hours=${hours}`)

export const uptimeBuckets = (id, hours = 24, bucketHours = 1) =>
  apiFetch(`/monitors/${id}/uptime-buckets?hours=${hours}&bucket_hours=${bucketHours}`)

export const monitorRegions = (id, hours = 24) => apiFetch(`/monitors/${id}/regions?hours=${hours}`)

export const monitorSsl = (id) => apiFetch(`/monitors/${id}/ssl`)

export const listIncidents = (id, limit = 20, offset = 0) =>
  apiFetch(`/monitors/${id}/incidents?limit=${limit}&offset=${offset}`)

// Public, unauthenticated
//
// The public feed used to be a bare array; newer backends return
// { overall, monitors, active_incidents, past_incidents, maintenance }.
// Frontend and backend deploy independently (Vercel vs Render), so normalize
// both shapes — a brief version skew must never blank the public pages.
function normalizeFeed(payload) {
  if (Array.isArray(payload)) {
    return {
      overall: 'unknown',
      monitors: payload,
      active_incidents: [],
      past_incidents: [],
      maintenance: [],
    }
  }
  return {
    ...payload,
    overall: payload?.overall || 'unknown',
    monitors: Array.isArray(payload?.monitors) ? payload.monitors : [],
    active_incidents: Array.isArray(payload?.active_incidents) ? payload.active_incidents : [],
    past_incidents: Array.isArray(payload?.past_incidents) ? payload.past_incidents : [],
    maintenance: Array.isArray(payload?.maintenance) ? payload.maintenance : [],
  }
}

export const publicMonitors = async () => normalizeFeed(await apiFetch('/public/monitors', { auth: false }))

export const publicMonitorDetail = (id) => apiFetch(`/public/monitors/${id}`, { auth: false })

export const publicStatusPage = async (slug) => {
  const payload = await apiFetch(`/public/statuspages/${slug}`, { auth: false })
  return { slug, title: '', description: '', theme_color: '', ...normalizeFeed(payload) }
}

export const monitorDomain = (id) => apiFetch(`/monitors/${id}/domain`)

export const monitorCrawl = (id) => apiFetch(`/monitors/${id}/crawl`)

export const runCrawl = (id) => apiFetch(`/monitors/${id}/crawl/run`, { method: 'POST' })
