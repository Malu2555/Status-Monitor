# ADR 0006 — Production is live-first: no sandbox flag

- **Status:** accepted
- **Date:** 2026-11-30
- **Supersedes:** the sandbox-selection half of ADR 0005 (webhook-first state and
  idempotency are unchanged)

## Context

ADR 0005 introduced `POLAR_USE_SANDBOX` plus env-specific tokens/product ids.
The production Render blueprint still carried `POLAR_USE_SANDBOX=True` while the
service was being configured with a live token and live product ids. The result
was an environment mismatch that surfaced as an opaque
`Internal Server Error: /api/billing/checkout`, then as a bare Polar `404` on
`/checkout-sessions` — the token was accepted, but the products the request
named did not exist in the environment the token belonged to.

Two settings encoded one fact (which host to call), so they could disagree.

## Decision

- **The base URL is the only knob.** `POLAR_API_BASE_URL` defaults to the live
  API (`https://api.polar.sh/v1`); it exists for a proxy or for local dev
  against the sandbox. `POLAR_USE_SANDBOX` is removed.
- **Production refuses the sandbox.** When `DEBUG=False` and the resolved base
  points at `sandbox-api.polar.sh`, checkout and portal fail closed with 503 and
  a message naming the fix; the startup log records an error.
- Local dev against the sandbox is `POLAR_API_BASE_URL=https://sandbox-api.polar.sh/v1`
  with sandbox token/ids — explicit, never a flag that can be left behind.
- `manage.py polar_check` reports the host, its source (`default` /
  `POLAR_API_BASE_URL`), the token verdict and each product lookup, and flags a
  sandbox base on a production deployment in red.

## Consequences

- One value decides the environment, so "sandbox rows in the live database"
  becomes a configuration error that cannot be reached by omission — the default
  is correct for production.
- A dev who relied on `POLAR_USE_SANDBOX=True` must switch to the explicit base
  URL (documented in README/DEPLOYMENT/render.env.example).
- Deployments can no longer create sandbox checkouts that look successful but
  never pay or grant a plan.
