#!/usr/bin/env bash
set -euo pipefail

# Upload BTWB_LOGIN/BTWB_PASSWORD from local .env into Secret Manager.
#
# This reads your local .env file and adds NEW secret versions:
# - btwb-login
# - btwb-password
#
# Usage:
#   ./scripts/upload_secrets_from_env.sh
#
# Optional:
#   PROJECT=tlj-weightlifting-tracker ./scripts/upload_secrets_from_env.sh

PROJECT="${PROJECT:-tlj-weightlifting-tracker}"

if [[ ! -f ".env" ]]; then
  echo "ERROR: .env not found in current directory." >&2
  exit 2
fi

# Export vars from .env into the current shell (do not echo values).
set -a
source .env
set +a

if [[ -z "${BTWB_LOGIN:-}" || -z "${BTWB_PASSWORD:-}" ]]; then
  echo "ERROR: BTWB_LOGIN/BTWB_PASSWORD not set after sourcing .env" >&2
  exit 2
fi

gcloud services enable secretmanager.googleapis.com --project "$PROJECT" >/dev/null

for NAME in btwb-login btwb-password; do
  if ! gcloud secrets describe "$NAME" --project "$PROJECT" >/dev/null 2>&1; then
    gcloud secrets create "$NAME" --project "$PROJECT" --replication-policy="automatic" >/dev/null
    echo "created secret: $NAME"
  fi
done

printf %s "$BTWB_LOGIN" | gcloud secrets versions add btwb-login --project "$PROJECT" --data-file=- >/dev/null
echo "added new version: btwb-login"

printf %s "$BTWB_PASSWORD" | gcloud secrets versions add btwb-password --project "$PROJECT" --data-file=- >/dev/null
echo "added new version: btwb-password"

echo "done"
