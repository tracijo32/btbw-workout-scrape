#!/usr/bin/env bash
set -euo pipefail

# Schedules the Withings + BTWB jobs to run together at 4am America/Chicago.
#
# This creates/updates Cloud Scheduler jobs in us-central1:
# - withings-export-daily   (existing) -> updated schedule/timezone
# - btwb-workout-scrape-daily          -> invokes Cloud Run Job via Run API
#
# Usage:
#   ./scripts/schedule_jobs.sh
#
# Optional overrides:
#   PROJECT=... REGION=... RUN_JOB=... WITHINGS_SCHED_JOB=... BTWB_SCHED_JOB=... SCHED_SA=...

PROJECT="${PROJECT:-tlj-weightlifting-tracker}"
REGION="${REGION:-us-central1}"
RUN_JOB="${RUN_JOB:-btwb-workout-scrape}"

WITHINGS_SCHED_JOB="${WITHINGS_SCHED_JOB:-withings-export-daily}"
BTWB_SCHED_JOB="${BTWB_SCHED_JOB:-btwb-workout-scrape-daily}"

SCHED_SA="${SCHED_SA:-btwb-job-scheduler@${PROJECT}.iam.gserviceaccount.com}"

SCHEDULE="${SCHEDULE:-0 4 * * *}"
TZ="${TZ:-America/Chicago}"

gcloud services enable cloudscheduler.googleapis.com run.googleapis.com --project "$PROJECT" >/dev/null

# Create scheduler invoker service account if missing.
if ! gcloud iam service-accounts describe "$SCHED_SA" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create btwb-job-scheduler \
    --project "$PROJECT" \
    --display-name "BTWB job scheduler" >/dev/null
fi

# Allow scheduler SA to invoke the Cloud Run Job.
gcloud run jobs add-iam-policy-binding "$RUN_JOB" \
  --region "$REGION" \
  --project "$PROJECT" \
  --member "serviceAccount:$SCHED_SA" \
  --role "roles/run.invoker" >/dev/null

# Update Withings scheduler job to the requested schedule/timezone.
gcloud scheduler jobs update http "$WITHINGS_SCHED_JOB" \
  --project "$PROJECT" \
  --location "$REGION" \
  --schedule "$SCHEDULE" \
  --time-zone "$TZ" >/dev/null

# Create or update the BTWB scheduler job to invoke the Cloud Run Job.
URI="https://run.googleapis.com/v2/projects/${PROJECT}/locations/${REGION}/jobs/${RUN_JOB}:run"
if gcloud scheduler jobs describe "$BTWB_SCHED_JOB" --project "$PROJECT" --location "$REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "$BTWB_SCHED_JOB" \
    --project "$PROJECT" \
    --location "$REGION" \
    --schedule "$SCHEDULE" \
    --time-zone "$TZ" \
    --uri "$URI" \
    --http-method POST \
    --oauth-service-account-email "$SCHED_SA" \
    --oauth-token-scope "https://www.googleapis.com/auth/cloud-platform" \
    --message-body '{}' >/dev/null
else
  gcloud scheduler jobs create http "$BTWB_SCHED_JOB" \
    --project "$PROJECT" \
    --location "$REGION" \
    --schedule "$SCHEDULE" \
    --time-zone "$TZ" \
    --uri "$URI" \
    --http-method POST \
    --oauth-service-account-email "$SCHED_SA" \
    --oauth-token-scope "https://www.googleapis.com/auth/cloud-platform" \
    --message-body '{}'
fi

gcloud scheduler jobs list --project "$PROJECT" --location "$REGION" \
  --format="table(name,schedule,timeZone,state,target.httpTarget.uri)"
