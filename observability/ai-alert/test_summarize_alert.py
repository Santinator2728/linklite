import json
from types import SimpleNamespace

import httpx
import pytest

import summarize_alert

FIRING = {
    "labels": {"alertname": "ServiceDown", "job": "analytics", "severity": "critical"},
    "annotations": {"summary": "analytics-service does not answer Prometheus"},
    "state": "firing",
    "activeAt": "2026-12-09T21:00:00Z",
}
PENDING = {"labels": {"alertname": "RedirectSlow"}, "state": "pending"}
SUMMARY = {
    "headline": "analytics-service is down",
    "what_is_happening": "Prometheus cannot reach analytics-service.",
    "likely_cause": "analytics-service",
    "user_impact": "Redirects still work, but clicks are not counted.",
    "evidence": ["up{job=analytics} = 0"],
    "first_checks": ["docker compose ps analytics"],
}


def prometheus(alerts, status="success"):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": status, "data": {"alerts": alerts}})
        result = [{"metric": {"__name__": "up", "job": "analytics"}, "value": [0, "0"]}]
        return httpx.Response(200, json={"status": "success", "data": {"result": result}})

    return httpx.Client(transport=httpx.MockTransport(handler))


class FakeClaude:
    def __init__(self, text=None, stop_reason="end_turn"):
        text = json.dumps(SUMMARY) if text is None else text
        self.calls = []
        self.response = SimpleNamespace(
            stop_reason=stop_reason,
            content=[SimpleNamespace(type="text", text=text)],
            model="claude-opus-5-5",
            usage=SimpleNamespace(input_tokens=100, output_tokens=50),
        )
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def test_writes_summary_for_firing_alerts(tmp_path):
    claude = FakeClaude()
    assert summarize_alert.main(claude, prometheus([FIRING, PENDING])) == 0

    result = json.loads((tmp_path / "alert-summary.json").read_text())
    assert [a["name"] for a in result["alerts"]] == ["ServiceDown"]  # pending is left out
    assert result["summary"]["likely_cause"] == "analytics-service"
    assert result["metrics"]["services_up"] == [{"labels": {"job": "analytics"}, "value": "0"}]
    report = (tmp_path / "alert-summary.md").read_text()
    assert "analytics-service is down" in report
    assert "1. docker compose ps analytics" in report


def test_sends_versioned_settings_and_data_to_claude():
    claude = FakeClaude()
    summarize_alert.main(claude, prometheus([FIRING]))

    call = claude.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["schema"] == summarize_alert.SUMMARY_SCHEMA
    assert "<alerts>" in call["messages"][0]["content"]
    assert "ServiceDown" in call["messages"][0]["content"]


def test_no_firing_alert_means_no_ai_call(tmp_path):
    claude = FakeClaude()
    assert summarize_alert.main(claude, prometheus([PENDING])) == 0
    assert claude.calls == []
    assert not (tmp_path / "alert-summary.json").exists()


def test_model_stopping_early_is_an_error():
    assert summarize_alert.main(FakeClaude(stop_reason="refusal"), prometheus([FIRING])) == 2


def test_answer_that_is_not_json_is_an_error():
    assert summarize_alert.main(FakeClaude(text="not json"), prometheus([FIRING])) == 2


def test_prometheus_error_is_an_error():
    assert summarize_alert.main(FakeClaude(), prometheus([FIRING], status="error")) == 2


def test_config_must_have_the_model(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("effort: low\n")
    with pytest.raises(summarize_alert.SummaryError, match="model"):
        summarize_alert.load_config(path)
