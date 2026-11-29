// Pads a sparse list of daily uptime buckets into a contiguous strip so days
// without checks render as neutral bars instead of collapsing the timeline.
export function padDailySeries(series, days = 30) {
  const byDay = new Map((series || []).map((bucket) => [String(bucket.bucket).slice(0, 10), bucket]))
  const out = []
  const today = new Date()
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    const day = new Date(today.getFullYear(), today.getMonth(), today.getDate() - offset)
    const key = [
      day.getFullYear(),
      String(day.getMonth() + 1).padStart(2, '0'),
      String(day.getDate()).padStart(2, '0'),
    ].join('-')
    out.push(byDay.get(key) || { bucket: key, up_ratio: 0, samples: 0 })
  }
  return out
}
