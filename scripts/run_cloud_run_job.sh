#!/usr/bin/env bash
set -euo pipefail

# Runs the scraper as a Cloud Run Job, injecting BTWB creds from Secret Manager.
#
# Required:
# - Secrets exist: btwb-login, btwb-password (with versions)
# - Bucket exists and is writable by the job service account
#
# Usage:
#   IMAGE="us-central1-docker.pkg.dev/tlj-weightlifting-tracker/btwb/btwb-workout-scrape:TAG" ./scripts/run_cloud_run_job.sh
#
# Override defaults via env vars:
#   PROJECT, REGION, JOB, SA, OUTDIR, LOOKBACK_DAYS

PROJECT="${PROJECT:-tlj-weightlifting-tracker}"
REGION="${REGION:-us-central1}"
JOB="${JOB:-btwb-workout-scrape}"
SA="${SA:-btwb-scrape-runner@${PROJECT}.iam.gserviceaccount.com}"

OUTDIR="${OUTDIR:-gs://btwb-workouts}"
LOOKBACK_DAYS="${LOOKBACK_DAYS:-7}"
SMOKE_TEST="${SMOKE_TEST:-0}"
ENV_VARS="${ENV_VARS:-}"
CALENDAR_DST_GCS="${CALENDAR_DST_GCS:-gs://box.crossvalidatedfitness.com/data/calendar-events.json}"

if [[ -z "${IMAGE:-}" ]]; then
  echo "ERROR: Set IMAGE to an Artifact Registry image URL (including tag)." >&2
  exit 2
fi

gcloud services enable run.googleapis.com secretmanager.googleapis.com --project "$PROJECT" >/dev/null

# Create service account if missing.
if ! gcloud iam service-accounts describe "$SA" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create "btwb-scrape-runner" \
    --project "$PROJECT" \
    --display-name "BTWB workout scrape runner" >/dev/null
fi

# IAM/SA creation can be eventually consistent; wait briefly until resolvable.
for _ in $(seq 1 10); do
  if gcloud iam service-accounts describe "$SA" --project "$PROJECT" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
gcloud iam service-accounts describe "$SA" --project "$PROJECT" >/dev/null

# Allow the job identity to read the BTWB secrets.
for SECRET in btwb-login btwb-password; do
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --project "$PROJECT" \
    --member "serviceAccount:$SA" \
    --role "roles/secretmanager.secretAccessor" >/dev/null
done

# Allow writing to the output bucket (simple default). If you prefer tighter perms, swap the role.
gcloud storage buckets add-iam-policy-binding gs://btwb-workouts \
  --project "$PROJECT" \
  --member "serviceAccount:$SA" \
  --role "roles/storage.objectAdmin" >/dev/null

# Allow writing the public calendar events object.
CALENDAR_DST_BUCKET="${CALENDAR_DST_GCS#gs://}"
CALENDAR_DST_BUCKET="${CALENDAR_DST_BUCKET%%/*}"
if [[ -n "$CALENDAR_DST_BUCKET" ]]; then
  gcloud storage buckets add-iam-policy-binding "gs://${CALENDAR_DST_BUCKET}" \
    --project "$PROJECT" \
    --member "serviceAccount:$SA" \
    --role "roles/storage.objectAdmin" >/dev/null
fi

# Create or update the job. Container ENTRYPOINT runs script.py; args append.
if [[ "$SMOKE_TEST" == "1" ]]; then
  ARGS="--smoke-test,--outdir=${OUTDIR}"
else
  ARGS="--lookback-days=${LOOKBACK_DAYS},--outdir=${OUTDIR}"
fi

if gcloud run jobs describe "$JOB" --region "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud run jobs update "$JOB" \
    --region "$REGION" \
    --project "$PROJECT" \
    --image "$IMAGE" \
    --service-account "$SA" \
    --set-secrets "BTWB_LOGIN=btwb-login:latest,BTWB_PASSWORD=btwb-password:latest" \
    --set-env-vars "CALENDAR_DST_GCS=${CALENDAR_DST_GCS}${ENV_VARS:+,$ENV_VARS}" \
    --args="$ARGS" \
    --cpu 2 \
    --memory 2Gi \
    --max-retries 0 \
    --task-timeout 60m \
    --quiet >/dev/null
else
  gcloud run jobs create "$JOB" \
    --region "$REGION" \
    --project "$PROJECT" \
    --image "$IMAGE" \
    --service-account "$SA" \
    --set-secrets "BTWB_LOGIN=btwb-login:latest,BTWB_PASSWORD=btwb-password:latest" \
    --set-env-vars "CALENDAR_DST_GCS=${CALENDAR_DST_GCS}${ENV_VARS:+,$ENV_VARS}" \
    --args="$ARGS" \
    --cpu 2 \
    --memory 2Gi \
    --max-retries 0 \
    --task-timeout 60m \
    --quiet >/dev/null
fi

gcloud run jobs execute "$JOB" --region "$REGION" --project "$PROJECT" --wait
