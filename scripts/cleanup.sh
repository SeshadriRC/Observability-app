#!/usr/bin/env bash
set -euo pipefail

log() {
  printf '[INFO] %s\n' "$*"
}

NAMESPACE="${NAMESPACE:-observability-app}"
AWS_REGION="${AWS_REGION:-ap-south-1}"
ECR_REPO="${ECR_REPO:-observability-k8s-app}"
DELETE_AWS_RESOURCES="${DELETE_AWS_RESOURCES:-false}"

log "Deleting Kubernetes namespace '${NAMESPACE}'..."
kubectl delete namespace "${NAMESPACE}" --ignore-not-found=true

if [[ "${DELETE_AWS_RESOURCES}" == "true" ]]; then
  if command -v aws >/dev/null 2>&1; then
    log "Deleting ECR repository '${ECR_REPO}' in '${AWS_REGION}'..."
    aws ecr delete-repository --repository-name "${ECR_REPO}" --region "${AWS_REGION}" --force || true
  fi
else
  log "Preserved ECR repository (set DELETE_AWS_RESOURCES=true to delete it)."
fi
