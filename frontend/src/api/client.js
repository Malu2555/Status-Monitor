// Fetch wrapper with the JWT security model:
//  - access token: in-memory only, sent via Authorization header
//  - refresh token: httpOnly SameSite=Strict cookie (path=/api/auth), never readable by JS
//  - on 401 → one silent refresh (cookie + CSRF header) → retry the original request
//  - on refresh failure → session is cleared (via onUnauthorized hook)

import { logger } from '../utils/logger'

let accessToken = null
let onUnauthorized = null
let refreshPromise = null

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail)
    this.status = status
  }
}

export function setAccessToken(token) {
  accessToken = token
}

export function getAccessToken() {
  return accessToken
}

export function setOnUnauthorized(fn) {
  onUnauthorized = fn
}

export function getCsrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)sm_csrf=([^;]+)/)
  return match ? decodeURIComponent(match[1]) : ''
}

// POST /api/auth/refresh once; concurrent callers in this tab share a single
// request. The backend burns the presented refresh token on every refresh, so
// two tabs refreshing at the same moment race: the winner rotates the cookie,
// while the loser sees 401 (token just revoked) or 403 (its CSRF header no
// longer matches the swapped cookie). Neither means the session is dead — the
// browser already holds the winner's fresh cookie — so re-read the cookies and
// try once more before ending anything.
function refreshRequest() {
  if (!refreshPromise) {
    logger.debug('refreshing access token via httpOnly cookie')
    refreshPromise = fetch('/api/auth/refresh', {
      method: 'POST',
      headers: { 'X-CSRF-Token': getCsrfToken() },
      credentials: 'same-origin',
    })
      .then(async (res) => {
        if (!res.ok) throw new ApiError(res.status, 'Session expired')
        const data = await res.json()
        accessToken = data.access
        return data.access
      })
      .finally(() => {
        refreshPromise = null
      })
  }
  return refreshPromise
}

// How long a tab waits for another tab's refresh to finish before going it
// alone, and how long it waits for the rotated CSRF cookie to become visible.
const ROTATION_LOCK_WAIT_MS = 5000
const ROTATION_RACE_WAIT_MS = 2000
const ROTATION_RACE_POLL_MS = 100

const REFRESH_LOCK_KEY = 'sm_refresh_lock'
const REFRESH_LOCK_TTL_MS = 10000

// Best-effort cross-tab mutex: the refresh token is single-use, so only one tab
// may refresh at a time. Returns the token we hold, 'unlocked' when storage is
// unavailable, or null while another tab holds the lock.
function tryAcquireRefreshLock() {
  try {
    const now = Date.now()
    const current = localStorage.getItem(REFRESH_LOCK_KEY)
    if (current && now - Number(current) < REFRESH_LOCK_TTL_MS) return null
    const token = `${now}:${Math.random().toString(36).slice(2)}`
    localStorage.setItem(REFRESH_LOCK_KEY, token)
    // Read back: a tab that wrote at the same instant may have replaced ours.
    return localStorage.getItem(REFRESH_LOCK_KEY) === token ? token : null
  } catch {
    return 'unlocked' // private mode / storage disabled — proceed without a lock
  }
}

function releaseRefreshLock(token) {
  if (token === 'unlocked') return
  try {
    if (localStorage.getItem(REFRESH_LOCK_KEY) === token) localStorage.removeItem(REFRESH_LOCK_KEY)
  } catch {
    /* storage unavailable — nothing to release */
  }
}

function isRotationRace(error) {
  return error instanceof ApiError && (error.status === 401 || error.status === 403)
}

// The CSRF cookie is re-issued on every refresh, so a changed value means the
// winning tab's Set-Cookie has landed and the retry will send the fresh pair.
async function waitForRotatedCsrf(previous) {
  const deadline = Date.now() + ROTATION_RACE_WAIT_MS
  while (Date.now() < deadline) {
    const current = getCsrfToken()
    if (current && current !== previous) return true
    await new Promise((resolve) => setTimeout(resolve, ROTATION_RACE_POLL_MS))
  }
  return false
}

// One silent refresh, serialized across tabs, retried once after a lost race.
async function refreshAccessToken() {
  const deadline = Date.now() + ROTATION_LOCK_WAIT_MS
  let lock = tryAcquireRefreshLock()
  while (!lock && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, ROTATION_RACE_POLL_MS * 2))
    lock = tryAcquireRefreshLock()
  }
  if (!lock) lock = 'unlocked' // lock stuck past its TTL — refresh anyway
  const csrfBefore = getCsrfToken()
  try {
    return await refreshRequest()
  } catch (error) {
    // Only a rejection while a session existed can be a rotation race; without
    // a CSRF cookie there is nothing to recover and no reason to delay.
    if (!isRotationRace(error) || !csrfBefore) throw error
    logger.warn('refresh rejected — waiting for a rotated cookie, retrying once')
    await waitForRotatedCsrf(csrfBefore)
    return refreshRequest()
  } finally {
    releaseRefreshLock(lock)
  }
}

// Turn any error body into readable text. Django Ninja returns a list of
// { loc, msg, ... } validation errors for 422; other routes return a plain
// `detail: "..."` string. Arrays/objects must be flattened here — passing them
// straight into `new Error(...)` prints the useless "[object Object]".
function describeErrorDetail(data, fallback) {
  if (!data || typeof data !== 'object') return fallback
  if (Array.isArray(data.detail)) {
    const lines = data.detail.map((err) => {
      const field = Array.isArray(err?.loc)
        ? err.loc.filter((segment) => segment !== 'body').join('.')
        : ''
      let message = ''
      if (err && typeof err.msg === 'string') {
        message = err.msg
      } else if (err != null) {
        try {
          message = JSON.stringify(err)
        } catch {
          message = String(err)
        }
      }
      if (field && message) return `${field}: ${message}`
      return message || field || 'Validation error'
    })
    const joined = lines.filter(Boolean).join('; ')
    if (joined) return joined
  }
  if (typeof data.detail === 'string' && data.detail) return data.detail
  if (data.detail) {
    try {
      return JSON.stringify(data.detail)
    } catch {
      /* fall through */
    }
  }
  if (typeof data.message === 'string' && data.message) return data.message
  return fallback
}

export async function apiFetch(path, { method = 'GET', body, auth = true } = {}) {
  const headers = { 'Content-Type': 'application/json' }
  if (accessToken && auth) headers.Authorization = `Bearer ${accessToken}`

  const doFetch = () =>
    fetch(`/api${path}`, {
      method,
      headers,
      credentials: 'same-origin',
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    })

  let res = await doFetch()

  // Expired access token? Refresh once, then retry the original request.
  if (res.status === 401 && auth && path !== '/auth/refresh') {
    try {
      await refreshAccessToken()
      headers.Authorization = `Bearer ${accessToken}`
      res = await doFetch()
    } catch (error) {
      // The refresh helper already retried once after a rotation race, so a
      // 401 here means the session is genuinely gone. Transient 5xx/network
      // failures must not log the user out.
      if (error instanceof ApiError && error.status === 401) {
        accessToken = null
        logger.warn('session refresh rejected — ending session')
        if (onUnauthorized) onUnauthorized()
      }
      throw error instanceof ApiError ? error : new ApiError(401, 'Session expired')
    }
  }

  if (!res.ok) {
    logger.debug('api error', path, res.status)
    let detail = res.statusText
    try {
      const data = await res.json()
      detail = describeErrorDetail(data, detail)
    } catch {
      /* non-JSON body — keep statusText */
    }
    // Human-friendly text for the two most common infra statuses.
    const friendly = {
      429: 'Too many requests — please wait a moment.',
      503: 'Service temporarily unavailable.',
    }[res.status]
    throw new ApiError(res.status, friendly ?? (detail || `HTTP ${res.status}`))
  }

  if (res.status === 204) return null
  const text = await res.text()
  return text ? JSON.parse(text) : null
}
