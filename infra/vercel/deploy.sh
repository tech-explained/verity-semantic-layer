#!/bin/bash
# Deploy the hosted trial. Read docs/hosted-trial.md FIRST — protection,
# private Blob store, database and env vars are owner steps that must exist
# before the first deploy (protection before, or there is a public window).
# This script creates no accounts, accepts no terms, and sets no secrets.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
STAGE="$REPO/.vercel-stage"

command -v vercel >/dev/null || { echo "vercel CLI not installed (need >= 62.1 for Services)"; exit 1; }
echo "CLI: $(vercel --version)   (Services wants >= 62.1; config syntax churned in 2026 — verify)"
vercel whoami || { echo "not authenticated: vercel login, or VERCEL_TOKEN from the dashboard (see docs)"; exit 1; }

python3 "$REPO/infra/vercel/prepare.py"
cd "$STAGE"
if [ ! -d .vercel ]; then
  echo "Stage is not linked to a project yet. Link/create it (Root Directory = this stage,"
  echo "Framework Preset = Services), set protection + env per docs/hosted-trial.md, then re-run:"
  echo "  cd $STAGE && vercel link"
  exit 1
fi
# Framework preset must be Services or vercel.json's services block is ignored.
echo "Confirming framework preset (verify flag names against your CLI if this errors)…"
vercel project update --framework services || \
  echo "WARNING: could not set framework=services via CLI — set it in the dashboard before trusting this deploy"
vercel deploy --prod "$@"
echo
echo "Now smoke-test as the owner (SSO will block curl — that is the point):"
echo "  1. Open the production URL in a private window: you must hit Vercel login."
echo "  2. Signed in: /api/backend/health -> trial:true, trial_database_configured:true, state_sync:blob"
echo "  3. Connect verity-trial://pagila, certify one metric, ask, reload, ask again."
