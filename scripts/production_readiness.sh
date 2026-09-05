#!/usr/bin/env bash
set -euo pipefail

# Read-only deployment preflight. Run this from the deployment environment
# after loading the production secret manager values into the process.

failures=0

pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1" >&2; failures=$((failures + 1)); }

require_value() {
  local key="$1"
  local value="${!key:-}"
  if [[ -n "$value" ]]; then pass "$key is set"; else fail "$key must be set"; fi
}

require_not_default() {
  local key="$1"
  local banned="$2"
  local value="${!key:-}"
  if [[ -n "$value" && "$value" != "$banned" ]]; then pass "$key is not a development default"; else fail "$key must be changed from its development default"; fi
}

echo "Superstore Health Suite production-readiness preflight"

if [[ "${ENVIRONMENT:-}" == "production" ]]; then pass "ENVIRONMENT=production"; else fail "ENVIRONMENT must be production"; fi
if [[ "${AUTO_CREATE_SCHEMA:-}" == "false" ]]; then pass "AUTO_CREATE_SCHEMA=false"; else fail "AUTO_CREATE_SCHEMA must be false"; fi

if [[ "${DATABASE_URL:-}" == postgresql+asyncpg://* || "${DATABASE_URL:-}" == postgresql://* ]]; then pass "DATABASE_URL uses PostgreSQL"; else fail "DATABASE_URL must use production PostgreSQL"; fi
require_not_default JWT_SECRET "change-this-secret-before-production"
# Both compose defaults must fail the check: the cloud yml uses the first,
# the store-node and historical dev compose files used the second.
require_not_default JWT_SECRET "local-development-only-change-before-production"
require_not_default JWT_SECRET "change-this-compose-secret-before-production"
jwt_secret="${JWT_SECRET:-}"
if [[ ${#jwt_secret} -ge 32 ]]; then pass "JWT_SECRET has at least 32 characters"; else fail "JWT_SECRET must have at least 32 characters"; fi
require_value MFA_ENCRYPTION_KEY
require_value TENANT_SECRET_ENCRYPTION_KEY
require_value REDIS_URL
require_value METRICS_TOKEN

if command -v python >/dev/null 2>&1 && python -c 'import os; from cryptography.fernet import Fernet; Fernet(os.environ["MFA_ENCRYPTION_KEY"].encode()); Fernet(os.environ["TENANT_SECRET_ENCRYPTION_KEY"].encode())' >/dev/null 2>&1; then
  pass "MFA_ENCRYPTION_KEY and TENANT_SECRET_ENCRYPTION_KEY are valid Fernet keys"
else
  fail "MFA_ENCRYPTION_KEY and TENANT_SECRET_ENCRYPTION_KEY must be valid Fernet keys"
fi

if [[ -n "${ALLOWED_HOSTS:-}" && "${ALLOWED_HOSTS}" != "*" ]]; then pass "ALLOWED_HOSTS is restricted"; else fail "ALLOWED_HOSTS must not be *"; fi
if [[ "${CORS_ORIGINS:-}" == *https://* ]]; then pass "CORS_ORIGINS contains HTTPS origins"; else fail "CORS_ORIGINS must contain explicit HTTPS origins"; fi

if command -v alembic >/dev/null 2>&1; then
  if alembic current >/dev/null 2>&1; then pass "Alembic can reach the configured database"; else fail "Alembic cannot read the configured migration state"; fi
else
  fail "alembic is not available; run this from the API environment"
fi

api_base="${API_BASE_URL:-}"
if [[ -n "$api_base" ]]; then
  if curl --fail --silent --show-error --max-time 10 "$api_base/health/live" >/dev/null; then pass "liveness endpoint responds"; else fail "liveness endpoint does not respond"; fi
  if curl --fail --silent --show-error --max-time 10 "$api_base/health/ready" >/dev/null; then pass "readiness endpoint responds"; else fail "readiness endpoint does not respond"; fi
  if curl --fail --silent --show-error --max-time 10 -H "X-Metrics-Token: ${METRICS_TOKEN:-}" "$api_base/metrics" >/dev/null; then pass "authenticated metrics endpoint responds"; else fail "authenticated metrics endpoint does not respond"; fi
else
  printf 'WARN  API_BASE_URL is unset; HTTP health and metrics checks were skipped\n'
fi

if (( failures )); then
  printf '\nProduction preflight failed with %d issue(s). Do not launch until they are resolved.\n' "$failures" >&2
  exit 1
fi

printf '\nProduction preflight passed. Complete the human sign-offs in docs/CLINICAL_GO_LIVE_RUNBOOK.md.\n'
