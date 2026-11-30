<script setup>
// Plan usage bar + Polar checkout (upgrade) and portal (manage) buttons.
import { computed, ref } from 'vue'
import * as authApi from '../api/auth'
import * as billingApi from '../api/billing'
import { COMING_SOON_LABEL, planById } from '../utils/plans'

const props = defineProps({
  summary: { type: Object, required: true },
})

const busy = ref('')
const error = ref('')
const verifyNotice = ref('')

const needsVerification = computed(() => props.summary?.email_verified === false)

async function resendVerification() {
  busy.value = 'verify'
  error.value = ''
  verifyNotice.value = ''
  try {
    const data = await authApi.resendVerification()
    verifyNotice.value = data.detail
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

// Prices and availability come from the shared plan catalogue so the dashboard
// buttons can never drift from the landing page (or from Polar's state).
const proPlan = planById('pro')
const businessPlan = planById('business')

const proLabel = computed(() => {
  if (proPlan.comingSoon) return `${proPlan.name} — ${COMING_SOON_LABEL.toLowerCase()}`
  if (busy.value === 'pro') return 'Redirecting…'
  return `Upgrade to ${proPlan.name} — ${proPlan.price}/mo`
})

const businessLabel = computed(() => {
  if (businessPlan.comingSoon) return `${businessPlan.name} — ${COMING_SOON_LABEL.toLowerCase()}`
  if (busy.value === 'business') return 'Redirecting…'
  return `Upgrade to ${businessPlan.name} — ${businessPlan.price}/mo`
})

const usagePercent = computed(() => {
  const { monitors_used = 0, monitors_limit = 1 } = props.summary
  return Math.min(100, Math.round((monitors_used / monitors_limit) * 100))
})

async function upgrade(plan) {
  busy.value = plan
  error.value = ''
  try {
    const { url } = await billingApi.checkout(plan)
    window.location.href = url
  } catch (e) {
    error.value = e.message
    busy.value = ''
  }
}

async function manage() {
  busy.value = 'portal'
  error.value = ''
  try {
    const { url } = await billingApi.portal()
    window.location.href = url
  } catch (e) {
    error.value = e.message
    busy.value = ''
  }
}
</script>

<template>
  <div class="card bg-primary-soft">
    <div class="flex justify-between items-center flex-wrap gap-3">
      <div>
        <p class="text-xs font-semibold text-primary">{{ summary.plan_label || summary.label }} plan</p>
        <p class="text-sm text-muted mt-1">
          {{ summary.monitors_used }} of {{ summary.monitors_limit }} monitors in use
        </p>
        <div class="uptime-bar mt-2" style="width: 260px; max-width: 100%">
          <span :style="{ width: usagePercent + '%' }"></span>
        </div>
      </div>
      <div class="flex gap-2 flex-wrap">
        <button v-if="summary.plan !== 'pro' && summary.plan !== 'business'" class="btn btn-primary btn-sm" :disabled="proPlan.comingSoon || busy === 'pro'" @click="upgrade('pro')">
          {{ proLabel }}
        </button>
        <button v-if="summary.plan !== 'pro' && summary.plan !== 'business'" class="btn btn-ghost btn-sm" :disabled="businessPlan.comingSoon || busy === 'business'" @click="upgrade('business')">
          {{ businessLabel }}
        </button>
        <button v-if="summary.plan !== 'free'" class="btn btn-ghost btn-sm" :disabled="busy === 'portal'" @click="manage">
          Manage subscription
        </button>
      </div>
    </div>

    <div v-if="needsVerification" class="mt-3 text-sm">
      <p><strong>Verify your email address first.</strong> Upgrades need a confirmed address.</p>
      <button class="btn btn-primary btn-sm mt-2" :disabled="busy === 'verify'" @click="resendVerification">
        {{ busy === 'verify' ? 'Sending…' : 'Resend verification email' }}
      </button>
    </div>
    <p v-if="verifyNotice" class="text-sm text-muted mt-2">{{ verifyNotice }}</p>
    <div v-if="error" class="error-box mt-3">{{ error }}</div>
  </div>
</template>
