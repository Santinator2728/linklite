"""AI-powered alert summary (Jira XP-46).

Reads the alerts that are firing in Prometheus, collects a few related metrics, and asks Claude for
a short summary: what is happening, which service is the likely cause and what to check first.
Prometheus decides when an alert fires, with the fixed rules in observability/prometheus/alerts.yml;
the AI only explains an alert that is already firing. Model, prompt and settings are versioned in
this folder.

Usage: python observability/ai-alert/summarize_alert.py  (writes alert-summary.json and .md)
Exit codes: 0 summary written or no alert firing, 2 the summary could not be made.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
import httpx
import yaml

HERE = Path(__file__).resolve().parent
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
REQUIRED_CONFIG = ("model", "effort", "max_tokens")
SERVICES = ["link-service", "redirect-service", "analytics-service", "unknown"]
OUTPUT_JSON = "alert-summary.json"
OUTPUT_MD = "alert-summary.md"

# Fixed queries, so every summary is based on the same kind of evidence.
CONTEXT_QUERIES = {
    "services_up": 'up{job=~"link|redirect|analytics"}',
    "redirect_requests_per_second_by_status": (
        'sum by (status) (rate(http_requests_total{job="redirect",handler="/{code}"}[1m]))'
    ),
    "redirect_p95_seconds": (
        "histogram_quantile(0.95, sum by (le) "
        '(rate(http_request_duration_seconds_bucket{job="redirect",handler="/{code}"}[1m])))'
    ),
    "dependency_calls_per_second": (
        "sum by (dependency, outcome) (rate(linklite_dependency_call_seconds_count[1m]))"
    ),
    "dependency_avg_seconds": (
        "sum by (dependency) (rate(linklite_dependency_call_seconds_sum[1m])) "
        "/ sum by (dependency) (rate(linklite_dependency_call_seconds_count[1m]))"
    ),
}

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "what_is_happening": {"type": "string"},
        "likely_cause": {"type": "string", "enum": SERVICES},
        "user_impact": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "first_checks": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "headline",
        "what_is_happening",
        "likely_cause",
        "user_impact",
        "evidence",
        "first_checks",
    ],
    "additionalProperties": False,
}


class SummaryError(Exception):
    """The summary could not be made."""


def load_config(path: Path) -> dict[str, Any]:
    config = yaml.safe_load(path.read_text())
    missing = [key for key in REQUIRED_CONFIG if key not in config]
    if missing:
        raise SummaryError(f"config.yaml is missing: {', '.join(missing)}")
    return config


def fingerprint(*texts: str) -> str:
    """Short hash of the settings, to show which model, prompt and config made a summary."""
    return hashlib.sha256("\n".join(texts).encode()).hexdigest()[:12]


def prometheus_get(http: httpx.Client, path: str, params: dict[str, str] | None = None) -> Any:
    response = http.get(f"{PROMETHEUS_URL}{path}", params=params)
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise SummaryError(f"Prometheus answered {body.get('status')} for {path}")
    return body["data"]


def firing_alerts(http: httpx.Client) -> list[dict[str, Any]]:
    alerts = prometheus_get(http, "/api/v1/alerts")["alerts"]
    return [
        {
            "name": a["labels"].get("alertname", "?"),
            "labels": a["labels"],
            "summary": a.get("annotations", {}).get("summary", ""),
            "active_since": a.get("activeAt", ""),
        }
        for a in alerts
        if a.get("state") == "firing"
    ]


def collect_metrics(http: httpx.Client) -> dict[str, list[dict[str, Any]]]:
    metrics: dict[str, list[dict[str, Any]]] = {}
    for name, expr in CONTEXT_QUERIES.items():
        result = prometheus_get(http, "/api/v1/query", {"query": expr})["result"]
        metrics[name] = [
            {
                "labels": {k: v for k, v in r["metric"].items() if k != "__name__"},
                "value": r["value"][1],
            }
            for r in result
        ]
    return metrics


def ask_claude(
    client: Any, config: dict[str, Any], prompt: str, alerts: list, metrics: dict
) -> dict[str, Any]:
    content = (
        "Summarize these firing alerts.\n\n"
        f"<alerts>\n{json.dumps(alerts, indent=2)}\n</alerts>\n\n"
        f"<metrics>\n{json.dumps(metrics, indent=2)}\n</metrics>"
    )
    response = client.messages.create(
        model=config["model"],
        max_tokens=config["max_tokens"],
        system=prompt,
        output_config={
            "effort": config["effort"],
            "format": {"type": "json_schema", "schema": SUMMARY_SCHEMA},
        },
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason != "end_turn":
        raise SummaryError(f"the model stopped early (stop_reason={response.stop_reason})")
    texts = [block.text for block in response.content if block.type == "text"]
    try:
        summary = json.loads(texts[0])
    except (IndexError, json.JSONDecodeError) as error:
        raise SummaryError("the model did not return the expected JSON") from error
    return {
        "summary": summary,
        "model": response.model,
        "request_id": getattr(response, "_request_id", None),
        "usage": {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        },
    }


def to_markdown(result: dict[str, Any]) -> str:
    names = ", ".join(sorted({a["name"] for a in result["alerts"]}))
    s = result["summary"]
    lines = [
        f"## 🚨 {s['headline']}",
        "",
        f"**Firing alerts:** {names}  ",
        f"**Likely cause:** {s['likely_cause']}  ",
        f"**User impact:** {s['user_impact']}",
        "",
        s["what_is_happening"],
        "",
        "**Evidence**",
        *[f"- {item}" for item in s["evidence"]],
        "",
        "**Check first**",
        *[f"{i}. {item}" for i, item in enumerate(s["first_checks"], start=1)],
        "",
        f"_Written by AI (`{result['model']}`, config `{result['config_fingerprint']}`) "
        f"at {result['generated_at']}. Prometheus fired the alerts; the AI only explains them._",
    ]
    return "\n".join(lines) + "\n"


def main(client: Any = None, http: httpx.Client | None = None) -> int:
    config_text = (HERE / "config.yaml").read_text()
    prompt = (HERE / "prompt.md").read_text()
    http = http or httpx.Client(timeout=5.0)
    try:
        config = load_config(HERE / "config.yaml")
        alerts = firing_alerts(http)
        if not alerts:
            print("No alert is firing. Nothing to summarize.")
            return 0
        metrics = collect_metrics(http)
        result = ask_claude(client or anthropic.Anthropic(), config, prompt, alerts, metrics)
    except (SummaryError, anthropic.AnthropicError, httpx.HTTPError, KeyError) as error:
        print(f"Could not summarize the alerts: {error}")
        return 2
    finally:
        http.close()

    result.update(
        alerts=alerts,
        metrics=metrics,
        config_fingerprint=fingerprint(config_text, prompt),
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
    )
    report = to_markdown(result)
    Path(OUTPUT_JSON).write_text(json.dumps(result, indent=2), encoding="utf-8")
    Path(OUTPUT_MD).write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
