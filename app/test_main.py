from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def test_health_and_readiness():
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}


def test_observability_status_and_catalog():
    status_resp = client.get("/api/observability/status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["service_name"] == "observability-app"
    assert body["prometheus_endpoint"] == "/metrics"

    cat1 = client.get("/api/catalog")
    assert cat1.status_code == 200
    assert cat1.json()["cache"] in ("miss", "hit")

    cat2 = client.get("/api/catalog")
    assert cat2.status_code == 200
    assert cat2.json()["cache"] == "hit"


def test_create_order_and_prometheus_metrics():
    order_resp = client.post(
        "/api/orders",
        json={
            "item": "observability-pack",
            "quantity": 2,
            "payment_method": "card",
            "simulate_latency_ms": 10,
            "simulate_error": False,
        },
    )
    assert order_resp.status_code == 201
    order_data = order_resp.json()["order"]
    assert order_data["total_usd"] == 150.0

    err_resp = client.post(
        "/api/orders",
        json={
            "item": "compute-node",
            "quantity": 1,
            "payment_method": "upi",
            "simulate_latency_ms": 5,
            "simulate_error": True,
        },
    )
    assert err_resp.status_code == 502

    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    metrics_text = metrics_resp.text
    assert "http_server_requests_total" in metrics_text
    assert "http_server_request_duration_seconds_bucket" in metrics_text
    assert "orders_processed_total" in metrics_text
    assert "payment_gateway_duration_seconds_bucket" in metrics_text
    assert "order_amount_usd_bucket" in metrics_text
    assert "target_info" in metrics_text


def test_simulate_endpoints_and_chaos_toggle():
    sim_err = client.get("/api/simulate/error", params={"status_code": 503})
    assert sim_err.status_code == 503

    sim_lat = client.get("/api/simulate/latency", params={"delay_ms": 5})
    assert sim_lat.status_code == 200
    assert sim_lat.json()["delay_ms"] == 5

    load_resp = client.post(
        "/api/simulate/load",
        json={"count": 5, "error_ratio": 0.0, "max_latency_ms": 5},
    )
    assert load_resp.status_code == 200
    assert load_resp.json()["succeeded"] == 5

    # Toggle readiness to false and restore cleanly
    degrade = client.post("/api/chaos", json={"ready": False, "error_rate": 0.25})
    assert degrade.status_code == 200
    assert client.get("/readyz").status_code == 503

    restore = client.post("/api/chaos", json={"ready": True, "error_rate": 0.0, "base_latency_ms": 0})
    assert restore.status_code == 200
    assert client.get("/readyz").status_code == 200
