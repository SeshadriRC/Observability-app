#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "${TMP_DIR}"
}
trap cleanup EXIT INT TERM

log() {
  printf '[INFO] %s\n' "$*"
}

warn() {
  printf '[WARN] %s\n' "$*" >&2
}

die() {
  printf '[ERROR] %s\n' "$*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

for cmd in docker kubectl; do
  require_cmd "$cmd"
done

NAMESPACE="${NAMESPACE:-observability-app}"
IMAGE_NAME="${IMAGE_NAME:-observability-k8s-app}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"
IMAGE_URI="${IMAGE_NAME}:${IMAGE_TAG}"
APPLY_MONITORING="${APPLY_MONITORING:-auto}"

log "[1/4] Verifying Kubernetes cluster connectivity..."
kubectl cluster-info >/dev/null || die "Unable to reach Kubernetes cluster"
CONTEXT="$(kubectl config current-context 2>/dev/null || true)"
log "Using context: ${CONTEXT:-unknown}"

log "[2/4] Building container image '${IMAGE_URI}'..."
docker build -t "${IMAGE_URI}" "${ROOT_DIR}"

if [[ "${CONTEXT}" == kind-* ]] && command -v kind >/dev/null 2>&1; then
  KIND_CLUSTER="${CONTEXT#kind-}"
  log "Detected Kind cluster '${KIND_CLUSTER}'; loading image..."
  kind load docker-image "${IMAGE_URI}" --name "${KIND_CLUSTER}"
elif [[ "${CONTEXT}" == "minikube" ]] && command -v minikube >/dev/null 2>&1; then
  log "Detected Minikube; loading image..."
  minikube image load "${IMAGE_URI}"
fi

log "[3/4] Applying Namespace, ServiceAccount, ConfigMap, Deployment, and Service..."
kubectl apply -f "${ROOT_DIR}/k8s/namespace.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/serviceaccount.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/configmap.yaml"

sed "s|image: observability-k8s-app:1.0.0|image: ${IMAGE_URI}|" \
  "${ROOT_DIR}/k8s/deployment.yaml" > "${TMP_DIR}/deployment.yaml"
kubectl apply -f "${TMP_DIR}/deployment.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/service.yaml"

if [[ "${APPLY_MONITORING}" == "true" ]] || {
  [[ "${APPLY_MONITORING}" == "auto" ]] &&
    kubectl get crd servicemonitors.monitoring.coreos.com >/dev/null 2>&1
}; then
  log "Prometheus Operator CRDs detected; applying ServiceMonitor and PrometheusRule..."
  kubectl apply -f "${ROOT_DIR}/k8s/servicemonitor.yaml"
  kubectl apply -f "${ROOT_DIR}/k8s/prometheusrule.yaml"
else
  warn "Prometheus Operator CRDs not found; skipped ServiceMonitor/PrometheusRule (set APPLY_MONITORING=true to force)."
fi

log "[4/4] Waiting for rollout in namespace '${NAMESPACE}'..."
kubectl -n "${NAMESPACE}" rollout status deployment/observability-app --timeout=180s
kubectl -n "${NAMESPACE}" get pods,svc -o wide

echo ""
log "Local deployment ready! Access via port-forward:"
echo "  kubectl -n ${NAMESPACE} port-forward svc/observability-app 8080:80"
echo "  Open UI:      http://localhost:8080"
echo "  Metrics:      http://localhost:8080/metrics"
