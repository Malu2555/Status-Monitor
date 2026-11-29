import { defineStore } from 'pinia'
import * as authApi from '../api/auth'
import * as billingApi from '../api/billing'
import { getAccessToken, setAccessToken, setOnUnauthorized } from '../api/client'
import { logger } from '../utils/logger'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: null, // { id, username, email, plan, plan_label, monitors_used, monitors_limit, subscription_status }
    accessToken: null, // kept ONLY in memory — never localStorage
    ready: false,
    sessionDead: false, // true only when auth was genuinely rejected (401/403)
  }),

  getters: {
    isAuthenticated: (state) => Boolean(state.accessToken),
  },

  actions: {
    setSession(data) {
      this.accessToken = data.access
      setAccessToken(data.access)
      this.user = data.user
      this.ready = true
      this.sessionDead = false
    },

    clear() {
      this.accessToken = null
      this.user = null
      setAccessToken(null)
      this.sessionDead = true
    },

    markReady() {
      // The session question is answered without a round-trip: there is no
      // session cookie, so this tab is anonymous. Keeps the navbar from
      // flashing the wrong state on public routes.
      this.ready = true
    },

    async bootstrap() {
      // Called once at app start (also on public routes when a session cookie
      // is present): /me will 401 without a token, which triggers the client's
      // silent refresh (refresh cookie) — or we end up logged out. That refresh
      // already retries once across tabs, so a rejection here is genuine.
      setOnUnauthorized(() => this.clear())
      try {
        const data = await authApi.me()
        this.user = data
        // me() may have silently refreshed; adopt the in-memory token so
        // `isAuthenticated` stays true after a hard reload.
        this.accessToken = getAccessToken() || null
        this.sessionDead = false
        logger.info('session restored for', data.username)
      } catch (error) {
        // Only tear down the session on a genuine auth rejection (401/403),
        // after the client's single rotation-race retry has already failed.
        // Transient failures (5xx, network) must not log the user out.
        if (error.status === 401 || error.status === 403) {
          this.clear()
        } else {
          logger.warn('session bootstrap failed', error.message)
        }
      } finally {
        this.ready = true
      }
    },

    async login(username, password) {
      logger.info('logging in', username)
      this.setSession(await authApi.login({ username, password }))
    },

    async register(payload) {
      logger.info('registering', payload.username)
      this.setSession(await authApi.register(payload))
    },

    async logout() {
      try {
        await authApi.logout()
      } finally {
        logger.info('logged out')
        this.clear()
      }
    },

    async refreshBilling() {
      if (!this.accessToken || !this.user) return
      this.user = { ...this.user, ...(await billingApi.summary()) }
    },
  },
})
