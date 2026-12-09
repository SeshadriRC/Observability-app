# Observability Practice App (OpenTelemetry + Prometheus + Grafana)

A lightweight **FastAPI + OpenTelemetry** application built for hands-on **application metrics instrumentation**, **Prometheus scraping / OTLP export**, **Grafana dashboards**, and **Kubernetes (`kube-prometheus-stack` / Amazon EKS)** observability labs.

## Repository Structure

- `app/main.py` — FastAPI REST API + OpenTelemetry HTTP middleware (`/healthz`, `/readyz`, `/metrics`, `/api/observability/status`, `/api/catalog`, `/api/orders`, `/api/simulate/load`, `/api/simulate/latency`, `/api/simulate/error`, `/api/chaos`)
- `app/telemetry.py` — OpenTelemetry `MeterProvider` setup with `PrometheusMetricReader`, optional `OTLPMetricExporter` (HTTP), and explicit histogram bucket `View`s
- `app/static/index.html` — Dark-mode Web UI to place orders, burst load, inject latency/5xx chaos, and preview `/metrics`
- `app/test_main.py` — Pytest unit tests verifying endpoints and OpenTelemetry Prometheus exposition output
- `Dockerfile` — Non-root (`10001:10001`) `python:3.12-slim` image listening on port `8000`
- `docker-compose.yml` — All-in-one local stack: `observability-app` + `otel-collector` + `prometheus` + `grafana`
- `observability/` — Prometheus config, OpenTelemetry Collector config, and auto-provisioned Grafana datasource & dashboard JSON
- `k8s/namespace.yaml` — `observability-app` Namespace
- `k8s/serviceaccount.yaml` — `observability-app-sa` ServiceAccount
- `k8s/configmap.yaml` — OpenTelemetry resource & OTLP configuration (`OTEL_SERVICE_NAME`, `DEPLOYMENT_ENVIRONMENT`, `OTEL_EXPORTER_OTLP_ENDPOINT`)
- `k8s/deployment.yaml` — 2-replica hardened Deployment with `prometheus.io/scrape` annotations
- `k8s/service.yaml` — `LoadBalancer` Service (`80 -> 8000`, named port `http`)
- `k8s/servicemonitor.yaml` — `monitoring.coreos.com/v1` `ServiceMonitor` for `kube-prometheus-stack`
- `k8s/prometheusrule.yaml` — `monitoring.coreos.com/v1` `PrometheusRule` alerts (`5xx` error rate, `P95` latency, degraded readiness)
- `scripts/deploy-local.sh` — Build, load into Kind/Minikube, and deploy Kubernetes manifests
- `scripts/deploy-eks.sh` — Build, push to Amazon ECR, and deploy to Amazon EKS
- `scripts/generate-traffic.sh` — Continuous synthetic traffic + periodic latency/error generator
- `scripts/cleanup.sh` — Clean teardown of Kubernetes resources (and optional ECR repo)

---

## Instrumented OpenTelemetry Metrics

| Metric Name | OTel Instrument | Labels | Purpose |
| --- | --- | --- | --- |
| `http_server_requests_total` | `Counter` | `method`, `route`, `status_code`, `status_class` | RED Rate & Error ratio |
| `http_server_request_duration_seconds` | `Histogram` | `method`, `route`, `status_code` | RED P50/P95/P99 latency (`0.005s..10s` buckets) |
| `http_server_active_requests` | `UpDownCounter` | `method`, `route` | In-flight HTTP concurrency |
| `orders_processed_total` | `Counter` | `item`, `status`, `payment_method` | Business throughput & failures |
| `order_amount_usd` | `Histogram` | `item`, `payment_method` | Order value distribution |
| `payment_gateway_duration_seconds` | `Histogram` | `provider`, `outcome` | Downstream dependency latency |
| `orders_queue_depth` | `UpDownCounter` | `item` | Active order processing backlog |
| `cache_operations_total` | `Counter` | `operation`, `result` | Catalog cache hit/miss ratio |
| `chaos_error_rate_ratio` | `ObservableGauge` | `service` | Current injected chaos error rate |
| `chaos_base_latency_seconds` | `ObservableGauge` | `service` | Current injected artificial latency |
| `app_readiness_state` | `ObservableGauge` | `service` | Readiness state (`1` = ready, `0` = degraded) |
| `target_info` | Resource metadata | `service_name`, `service_version`, `deployment_environment`, `telemetry_sdk_*` | OpenTelemetry resource attributes |

---

## Quick Start 1: Run Unit Tests Locally

```bash
docker build -t observability-k8s-app:1.0.0 .
docker run --rm -v "$PWD/app":/app -w /app observability-k8s-app:1.0.0 pytest -v
```

---

## Quick Start 2: Local Full Stack (Docker Compose)

Spin up the app, OpenTelemetry Collector, Prometheus, and Grafana in one command:

```bash
docker compose up -d --build
```

Open the endpoints:
- **App Web UI:** `http://localhost:8000`
- **Raw Prometheus Metrics:** `http://localhost:8000/metrics`
- **OTel Collector Prometheus Exporter:** `http://localhost:8889/metrics`
- **Prometheus UI:** `http://localhost:9090`
- **Grafana UI:** `http://localhost:3000` (login: `admin` / `admin`, dashboard **Observability App — OpenTelemetry + Prometheus** is pre-provisioned)

Generate live traffic to populate Grafana graphs:

```bash
APP_URL="http://localhost:8000" ./scripts/generate-traffic.sh
```

Tear down Docker Compose stack when finished:

```bash
docker compose down -v
```

---

## Quick Start 3: Kubernetes & `kube-prometheus-stack` (Kind / Minikube / EKS)

### A. Install `kube-prometheus-stack` (if not already installed)

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace
```

> **Note on `ServiceMonitor` labels:** `k8s/servicemonitor.yaml` and `k8s/prometheusrule.yaml` use `release: monitoring`. If your Helm release has a different name, update `metadata.labels.release` to match `kubectl get prometheus -A -o yaml | grep -A5 serviceMonitorSelector`.

### B. Deploy to Local Kubernetes (Kind / Minikube)

```bash
./scripts/deploy-local.sh
kubectl -n observability-app port-forward svc/observability-app 8080:80
```

### C. Deploy to Amazon EKS

```bash
export AWS_REGION="ap-south-1"
export EKS_CLUSTER_NAME="my-eks-cluster"
./scripts/deploy-eks.sh
```

### D. Import Dashboard into Cluster Grafana

Port-forward Grafana from `monitoring` namespace:

```bash
kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80
```

In Grafana UI -> **Dashboards -> Import**, upload `observability/grafana/dashboards/observability-app-dashboard.json` and select your Prometheus datasource.

---

## Hands-On Observability & PromQL Exercises

Set `APP_URL` (e.g., `http://localhost:8000` or `http://localhost:8080`):

```bash
export APP_URL="http://localhost:8080"
```

1. **Inspect raw OpenTelemetry metrics at `/metrics`:**
   ```bash
   curl -s "${APP_URL}/metrics" | grep -E '^(http_server_|orders_|payment_gateway_|chaos_|target_info)'
   ```

2. **Burst 25 synthetic orders (15% error rate) and check orders:**
   ```bash
   curl -s -X POST "${APP_URL}/api/simulate/load" \
     -H "Content-Type: application/json" \
     -d '{"count": 25, "error_ratio": 0.15, "max_latency_ms": 300}' | jq
   ```

3. **Inject a live latency & 5xx incident via `/api/chaos` (watch Grafana + `PrometheusRule` alerts fire):**
   ```bash
   curl -s -X POST "${APP_URL}/api/chaos" \
     -H "Content-Type: application/json" \
     -d '{"error_rate": 0.35, "base_latency_ms": 600, "ready": true}' | jq
   ```
   Restore healthy state:
   ```bash
   curl -s -X POST "${APP_URL}/api/chaos" \
     -H "Content-Type: application/json" \
     -d '{"error_rate": 0.0, "base_latency_ms": 0, "ready": true}' | jq
   ```

4. **Useful PromQL Queries to Practice in Prometheus (`http://localhost:9090`):**
   - **Request Rate (RPS) by route:**
     ```promql
     sum by (route) (rate(http_server_requests_total[1m]))
     ```
   - **5xx Error Percentage:**
     ```promql
     100 * (sum(rate(http_server_requests_total{status_class="5xx"}[2m])) / clamp_min(sum(rate(http_server_requests_total[2m])), 0.0001))
     ```
   - **P95 HTTP Latency (seconds):**
     ```promql
     histogram_quantile(0.95, sum(rate(http_server_request_duration_seconds_bucket[2m])) by (le, route))
     ```
   - **Payment Gateway P95 Latency by Provider:**
     ```promql
     histogram_quantile(0.95, sum(rate(payment_gateway_duration_seconds_bucket[2m])) by (le, provider))
     ```
   - **Catalog Cache Hit Ratio:**
     ```promql
     sum(rate(cache_operations_total{result="hit"}[2m])) / clamp_min(sum(rate(cache_operations_total[2m])), 0.0001)
     ```

---

## Cleanup

```bash
./scripts/cleanup.sh
```

Set `DELETE_AWS_RESOURCES=true` to also delete the Amazon ECR repository:

```bash
DELETE_AWS_RESOURCES=true ./scripts/cleanup.sh
```
