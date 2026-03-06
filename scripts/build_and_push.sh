#!/usr/bin/env bash
set -euo pipefail

PROJECT="${PROJECT:-tlj-weightlifting-tracker}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-btwb}"
IMAGE="${IMAGE:-btwb-workout-scrape}"
TAG="${TAG:-$(git rev-parse --short HEAD)}"

FULL_IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/${REPO}/${IMAGE}:${TAG}"

gcloud services enable artifactregistry.googleapis.com --project "$PROJECT" >/dev/null

if ! gcloud artifacts repositories describe "$REPO" --location "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="BTWB workout scrape images" \
    --project "$PROJECT" >/dev/null
fi

gcloud auth configure-docker "${REGION}-docker.pkg.dev" --project "$PROJECT" --quiet >/dev/null

docker build -t "$FULL_IMAGE" .
docker push "$FULL_IMAGE"

echo "$FULL_IMAGE"
