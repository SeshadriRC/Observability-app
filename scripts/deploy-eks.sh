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

for cmd in aws kubectl docker; do
  require_cmd "$cmd"
done

AWS_REGION="${AWS_REGION:-ap-south-1}"
EKS_CLUSTER_NAME="${EKS_CLUSTER_NAME:-my-eks-cluster}"
NAMESPACE="${NAMESPACE:-observability-app}"
ECR_REPO="${ECR_REPO:-observability-k8s-app}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"
DOCKER_PLATFORM="${DOCKER_PLATFORM:-linux/amd64}"
APPLY_MONITORING="${APPLY_MONITORING:-auto}"

AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
ECR_URI="${ECR_REGISTRY}/${ECR_REPO}:${IMAGE_TAG}"

log "Account: ${AWS_ACCOUNT_ID} | Region: ${AWS_REGION} | Cluster: ${EKS_CLUSTER_NAME}"
log "Image: ${ECR_URI}"

log "[1/4] Updating kubeconfig for EKS cluster '${EKS_CLUSTER_NAME}'..."
aws eks update-kubeconfig --region "${AWS_REGION}" --name "${EKS_CLUSTER_NAME}" >/dev/null
kubectl get nodes >/dev/null || die "Unable to reach EKS cluster '${EKS_CLUSTER_NAME}'"

log "[2/4] Building and pushing container image to Amazon ECR..."
if ! aws ecr describe-repositories --repository-names "${ECR_REPO}" --region "${AWS_REGION}" >/dev/null 2>&1; then
  aws ecr create-repository --repository-name "${ECR_REPO}" --region "${AWS_REGION}" >/dev/null
fi

aws ecr get-login-password --region "${AWS_REGION}" \
  | docker login --username AWS --password-stdin "${ECR_REGISTRY}" >/dev/null

docker build --platform "${DOCKER_PLATFORM}" -t "${ECR_URI}" "${ROOT_DIR}"
docker push "${ECR_URI}"

log "[3/4] Applying Kubernetes manifests..."
kubectl apply -f "${ROOT_DIR}/k8s/namespace.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/serviceaccount.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/configmap.yaml"

sed "s|image: observability-k8s-app:1.0.0|image: ${ECR_URI}|" \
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
  warn "Prometheus Operator CRDs not found; skipped ServiceMonitor/PrometheusRule."
fi

log "[4/4] Waiting for rollout..."
kubectl -n "${NAMESPACE}" rollout status deployment/observability-app --timeout=180s
kubectl -n "${NAMESPACE}" get pods,svc -o wide

LB_HOST="$(kubectl -n "${NAMESPACE}" get svc observability-app -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
LB_IP="$(kubectl -n "${NAMESPACE}" get svc observability-app -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null || true)"
ENDPOINT="${LB_HOST:-${LB_IP}}"

echo ""
if [[ -n "${ENDPOINT}" ]]; then
  log "Application LoadBalancer endpoint: http://${ENDPOINT}"
  echo "  curl -s http://${ENDPOINT}/healthz"
  echo "  curl -s http://${ENDPOINT}/metrics | head -n 30"
else
  log "LoadBalancer external address is still provisioning. Check with:"
  echo "  kubectl -n ${NAMESPACE} get svc observability-app -w"
  echo "Or test immediately via port-forward:"
  echo "  kubectl -n ${NAMESPACE} port-forward svc/observability-app 8080:80"
  echo "  curl -s http://localhost:8080/metrics"
fi
