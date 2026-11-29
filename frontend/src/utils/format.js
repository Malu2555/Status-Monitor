// Time/format helpers for display.

export function timeAgo(iso) {
  // "3m ago" style relative time; 'never' when nothing was recorded yet.
  if (!iso) return 'never'
  const seconds = Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  if (seconds < 0) return 'just now'
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  return `${days}d ago`
}

export function formatMs(ms) {
  // Response latency; — when unknown.
  return ms == null ? '—' : `${ms} ms`
}

export function formatUptime(value) {
  // Uptime percentage; — when no data yet.
  return value == null ? '—' : `${value}%`
}

export function formatDateTime(iso) {
  // Local date + time, e.g. "28 Nov, 22:00"; — when unknown.
  if (!iso) return '—'
  return new Date(iso).toLocaleString(undefined, {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function formatSpan(seconds) {
  // Compact duration: "45s", "12m", "2h 5m", "3d 4h".
  const total = Math.max(0, Math.round(seconds))
  if (total < 60) return `${total}s`
  const minutes = Math.floor(total / 60)
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ${minutes % 60}m`
  const days = Math.floor(hours / 24)
  return `${days}d ${hours % 24}h`
}

export function incidentDuration(incident) {
  // Seconds from the incident start to its resolution (or to now if ongoing).
  const start = new Date(incident.started_at).getTime()
  const end = incident.ended_at ? new Date(incident.ended_at).getTime() : Date.now()
  if (Number.isNaN(start)) return ''
  return formatSpan((end - start) / 1000)
}

export function statusLabel(status) {
  // Human name for the API's status value.
  return { up: 'Operational', down: 'Down', unknown: 'Pending' }[status] ?? 'Unknown'
}

export function kindLabel(kind) {
  // Human name for a monitor type.
  return (
    {
      http: 'HTTP',
      heartbeat: 'Heartbeat',
      keyword: 'Keyword',
      domain: 'Domain expiry',
      broken_links: 'Broken links',
    }[kind] ?? kind ?? 'HTTP'
  )
}
