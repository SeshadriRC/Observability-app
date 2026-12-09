import asyncio
import random
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from telemetry import setup_telemetry

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
START_TIME = time.monotonic()

CATALOG = {
    "compute-node": {"name": "EKS Worker Node (t3.medium)", "price": 45.00, "tier": "compute"},
    "ebs-volume": {"name": "GP3 Storage Volume (100GB)", "price": 12.50, "tier": "storage"},
    "alb-ingress": {"name": "Application Load Balancer", "price": 28.00, "tier": "networking"},
    "observability-pack": {"name": "Prometheus + Grafana Stack", "price": 75.00, "tier": "observability"},
}

_state_lock = threading.Lock()
_chaos_state = {
    "error_rate": 0.0,
    "base_latency_ms": 0,
    "ready": True,
}
_recent_orders: deque = deque(maxlen=100)
_cache_warm = False


def get_chaos_state() -> dict:
    with _state_lock:
        return dict(_chaos_state)


app_metrics = setup_telemetry(get_chaos_state)

app = FastAPI(
    title="Observability Practice App (OpenTelemetry + Prometheus + Grafana)",
    version=app_metrics.config.service_version,
)


class OrderRequest(BaseModel):
    item: str = Field(default="observability-pack")
    quantity: int = Field(default=1, ge=1, le=50)
    payment_method: Literal["card", "upi", "invoice"] = "card"
    simulate_latency_ms: Optional[int] = Field(default=None, ge=0, le=10000)
    simulate_error: bool = False


class ChaosUpdateRequest(BaseModel):
    error_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    base_latency_ms: Optional[int] = Field(default=None, ge=0, le=10000)
    ready: Optional[bool] = None


class LoadSimulationRequest(BaseModel):
    count: int = Field(default=20, ge=1, le=100)
    error_ratio: float = Field(default=0.1, ge=0.0, le=1.0)
    max_latency_ms: int = Field(default=250, ge=0, le=2000)


@app.middleware("http")
async def otel_http_metrics_middleware(request: Request, call_next):
    if request.url.path in ("/metrics", "/favicon.ico"):
        return await call_next(request)

    method = request.method
    route_obj = request.scope.get("route")
    route_label = getattr(route_obj, "path", request.url.path)

    app_metrics.http_active_requests.add(1, {"method": method, "route": route_label})
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        duration = time.perf_counter() - start
        resolved_route = request.scope.get("route")
        if resolved_route is not None:
            route_label = getattr(resolved_route, "path", request.url.path)
        elif status_code == 404:
            route_label = "/unmatched"

        app_metrics.http_active_requests.add(-1, {"method": method, "route": route_label})
        attrs = {
            "method": method,
            "route": route_label,
            "status_code": str(status_code),
            "status_class": f"{status_code // 100}xx",
        }
        app_metrics.http_requests_total.add(1, attrs)
        app_metrics.http_request_duration_seconds.record(
            duration,
            {
                "method": method,
                "route": route_label,
                "status_code": str(status_code),
            },
        )


async def _process_order(payload: OrderRequest) -> dict:
    catalog_item = CATALOG.get(payload.item)
    if catalog_item is None:
        app_metrics.orders_processed_total.add(
            1,
            {
                "item": payload.item,
                "status": "invalid_item",
                "payment_method": payload.payment_method,
            },
        )
        raise HTTPException(status_code=404, detail=f"Unknown catalog item '{payload.item}'")

    chaos = get_chaos_state()
    extra_delay_ms = payload.simulate_latency_ms
    if extra_delay_ms is None:
        extra_delay_ms = chaos["base_latency_ms"] + random.randint(10, 65)

    app_metrics.orders_queue_depth.add(1, {"item": payload.item})
    gateway_start = time.perf_counter()
    try:
        if extra_delay_ms > 0:
            await asyncio.sleep(extra_delay_ms / 1000.0)

        should_fail = payload.simulate_error or (
            chaos["error_rate"] > 0 and random.random() < chaos["error_rate"]
        )
        gateway_duration = time.perf_counter() - gateway_start

        if should_fail:
            app_metrics.payment_gateway_duration_seconds.record(
                gateway_duration,
                {"provider": payload.payment_method, "outcome": "error"},
            )
            app_metrics.orders_processed_total.add(
                1,
                {
                    "item": payload.item,
                    "status": "failed",
                    "payment_method": payload.payment_method,
                },
            )
            raise HTTPException(
                status_code=502,
                detail="Simulated payment gateway failure (502 Bad Gateway)",
            )

        app_metrics.payment_gateway_duration_seconds.record(
            gateway_duration,
            {"provider": payload.payment_method, "outcome": "success"},
        )

        total_amount = round(catalog_item["price"] * payload.quantity, 2)
        order = {
            "order_id": str(uuid.uuid4())[:8],
            "item": payload.item,
            "quantity": payload.quantity,
            "payment_method": payload.payment_method,
            "total_usd": total_amount,
            "gateway_latency_ms": round(gateway_duration * 1000, 2),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with _state_lock:
            _recent_orders.appendleft(order)

        app_metrics.orders_processed_total.add(
            1,
            {
                "item": payload.item,
                "status": "completed",
                "payment_method": payload.payment_method,
            },
        )
        app_metrics.order_amount_usd.record(
            total_amount,
            {"item": payload.item, "payment_method": payload.payment_method},
        )
        return order
    finally:
        app_metrics.orders_queue_depth.add(-1, {"item": payload.item})


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    chaos = get_chaos_state()
    if not chaos["ready"]:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "Degraded via chaos toggle"},
        )
    return {"status": "ready"}


@app.get("/api/observability/status")
def observability_status():
    cfg = app_metrics.config
    with _state_lock:
        recent_count = len(_recent_orders)
        chaos = dict(_chaos_state)
    return {
        "service_name": cfg.service_name,
        "service_namespace": cfg.service_namespace,
        "service_version": cfg.service_version,
        "environment": cfg.environment,
        "prometheus_endpoint": "/metrics",
        "otlp_enabled": bool(cfg.otlp_endpoint),
        "otlp_endpoint": cfg.otlp_endpoint or None,
        "uptime_seconds": round(time.monotonic() - START_TIME, 2),
        "recent_orders_count": recent_count,
        "chaos": chaos,
    }


@app.get("/api/catalog")
def get_catalog():
    global _cache_warm
    with _state_lock:
        result = "hit" if _cache_warm else "miss"
        _cache_warm = True
    app_metrics.cache_operations_total.add(1, {"operation": "catalog_read", "result": result})
    return {
        "cache": result,
        "items": [
            {"id": item_id, **details}
            for item_id, details in CATALOG.items()
        ],
    }


@app.post("/api/orders", status_code=201)
async def create_order(payload: OrderRequest):
    order = await _process_order(payload)
    return {"status": "created", "order": order}


@app.get("/api/orders")
def list_orders():
    with _state_lock:
        orders = list(_recent_orders)
    return {"count": len(orders), "orders": orders}


@app.post("/api/simulate/load")
async def simulate_load(payload: LoadSimulationRequest):
    items = list(CATALOG.keys())
    methods = ["card", "upi", "invoice"]
    succeeded = 0
    failed = 0

    for _ in range(payload.count):
        simulate_err = random.random() < payload.error_ratio
        delay_ms = random.randint(5, payload.max_latency_ms) if payload.max_latency_ms > 5 else 0
        req = OrderRequest(
            item=random.choice(items),
            quantity=random.randint(1, 5),
            payment_method=random.choice(methods),
            simulate_latency_ms=delay_ms,
            simulate_error=simulate_err,
        )
        try:
            await _process_order(req)
            succeeded += 1
        except HTTPException:
            failed += 1

    return {
        "requested": payload.count,
        "succeeded": succeeded,
        "failed": failed,
    }


@app.get("/api/simulate/latency")
async def simulate_latency(delay_ms: int = Query(default=500, ge=0, le=10000)):
    await asyncio.sleep(delay_ms / 1000.0)
    return {"status": "completed", "delay_ms": delay_ms}


@app.get("/api/simulate/error")
def simulate_error(status_code: int = Query(default=500, ge=400, le=599)):
    raise HTTPException(
        status_code=status_code,
        detail=f"Intentional simulated HTTP {status_code} error for observability testing",
    )


@app.get("/api/chaos")
def get_chaos():
    return get_chaos_state()


@app.post("/api/chaos")
def update_chaos(payload: ChaosUpdateRequest):
    with _state_lock:
        if payload.error_rate is not None:
            _chaos_state["error_rate"] = payload.error_rate
        if payload.base_latency_ms is not None:
            _chaos_state["base_latency_ms"] = payload.base_latency_ms
        if payload.ready is not None:
            _chaos_state["ready"] = payload.ready
        updated = dict(_chaos_state)
    return {"status": "updated", "chaos": updated}
