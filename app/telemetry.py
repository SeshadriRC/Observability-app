import os
from dataclasses import dataclass
from typing import Callable

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import Histogram, MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

LATENCY_BUCKETS_SECONDS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)
ORDER_AMOUNT_BUCKETS = (10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2500.0)


@dataclass(frozen=True)
class TelemetryConfig:
    service_name: str
    service_namespace: str
    service_version: str
    environment: str
    otlp_endpoint: str
    otlp_export_interval_ms: int


def load_telemetry_config() -> TelemetryConfig:
    return TelemetryConfig(
        service_name=os.getenv("OTEL_SERVICE_NAME", "observability-app").strip()
        or "observability-app",
        service_namespace=os.getenv("OTEL_SERVICE_NAMESPACE", "observability-lab").strip()
        or "observability-lab",
        service_version=os.getenv("OTEL_SERVICE_VERSION", "1.0.0").strip() or "1.0.0",
        environment=os.getenv("DEPLOYMENT_ENVIRONMENT", "lab").strip() or "lab",
        otlp_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip(),
        otlp_export_interval_ms=int(
            os.getenv("OTEL_METRIC_EXPORT_INTERVAL", "5000").strip() or "5000"
        ),
    )


class AppMetrics:
    """Container for OpenTelemetry application and HTTP metrics."""

    def __init__(
        self,
        meter_provider: MeterProvider,
        config: TelemetryConfig,
        chaos_state_getter: Callable[[], dict],
    ) -> None:
        self.meter_provider = meter_provider
        self.config = config
        self._chaos_state_getter = chaos_state_getter
        meter = meter_provider.get_meter(config.service_name, config.service_version)

        # RED Method HTTP metrics
        self.http_requests_total = meter.create_counter(
            name="http_server_requests",
            unit="1",
            description="Total number of HTTP requests handled by FastAPI",
        )
        self.http_request_duration_seconds = meter.create_histogram(
            name="http_server_request_duration",
            unit="s",
            description="HTTP request latency distribution in seconds",
        )
        self.http_active_requests = meter.create_up_down_counter(
            name="http_server_active_requests",
            unit="1",
            description="Number of currently in-flight HTTP requests",
        )

        # Business & dependency metrics
        self.orders_processed_total = meter.create_counter(
            name="orders_processed",
            unit="1",
            description="Total orders processed by item, status, and payment method",
        )
        self.order_amount_usd = meter.create_histogram(
            name="order_amount_usd",
            unit="1",
            description="Distribution of order totals in USD",
        )
        self.payment_gateway_duration_seconds = meter.create_histogram(
            name="payment_gateway_duration",
            unit="s",
            description="Simulated payment gateway call latency in seconds",
        )
        self.orders_queue_depth = meter.create_up_down_counter(
            name="orders_queue_depth",
            unit="1",
            description="Current number of orders queued or being processed",
        )
        self.cache_operations_total = meter.create_counter(
            name="cache_operations",
            unit="1",
            description="Catalog cache lookups partitioned by hit/miss result",
        )

        # Observable gauges for runtime chaos / readiness state
        meter.create_observable_gauge(
            name="chaos_error_rate_ratio",
            callbacks=[self._observe_chaos_error_rate],
            unit="1",
            description="Configured runtime chaos error injection ratio (0.0 to 1.0)",
        )
        meter.create_observable_gauge(
            name="chaos_base_latency",
            callbacks=[self._observe_chaos_latency],
            unit="s",
            description="Configured runtime artificial latency in seconds",
        )
        meter.create_observable_gauge(
            name="app_readiness_state",
            callbacks=[self._observe_readiness],
            unit="1",
            description="Application readiness state (1 = ready, 0 = degraded)",
        )

    def _observe_chaos_error_rate(self, _options):
        state = self._chaos_state_getter()
        yield Observation(
            float(state["error_rate"]),
            {"service": self.config.service_name},
        )

    def _observe_chaos_latency(self, _options):
        state = self._chaos_state_getter()
        yield Observation(
            float(state["base_latency_ms"]) / 1000.0,
            {"service": self.config.service_name},
        )

    def _observe_readiness(self, _options):
        state = self._chaos_state_getter()
        yield Observation(
            1 if state["ready"] else 0,
            {"service": self.config.service_name},
        )


def setup_telemetry(chaos_state_getter: Callable[[], dict]) -> AppMetrics:
    """Configure OpenTelemetry MeterProvider with Prometheus and optional OTLP export."""
    config = load_telemetry_config()
    resource = Resource.create(
        {
            "service.name": config.service_name,
            "service.namespace": config.service_namespace,
            "service.version": config.service_version,
            "deployment.environment": config.environment,
        }
    )

    readers = [PrometheusMetricReader()]
    if config.otlp_endpoint:
        endpoint = config.otlp_endpoint.rstrip("/")
        if not endpoint.endswith("/v1/metrics"):
            endpoint = f"{endpoint}/v1/metrics"
        otlp_exporter = OTLPMetricExporter(endpoint=endpoint)
        readers.append(
            PeriodicExportingMetricReader(
                otlp_exporter,
                export_interval_millis=config.otlp_export_interval_ms,
            )
        )

    views = [
        View(
            instrument_type=Histogram,
            instrument_name="http_server_request_duration",
            aggregation=ExplicitBucketHistogramAggregation(LATENCY_BUCKETS_SECONDS),
        ),
        View(
            instrument_type=Histogram,
            instrument_name="payment_gateway_duration",
            aggregation=ExplicitBucketHistogramAggregation(LATENCY_BUCKETS_SECONDS),
        ),
        View(
            instrument_type=Histogram,
            instrument_name="order_amount_usd",
            aggregation=ExplicitBucketHistogramAggregation(ORDER_AMOUNT_BUCKETS),
        ),
    ]

    provider = MeterProvider(resource=resource, metric_readers=readers, views=views)
    metrics.set_meter_provider(provider)
    return AppMetrics(provider, config, chaos_state_getter)
