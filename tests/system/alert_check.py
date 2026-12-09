"""Check that an alert fires when a service goes down (XP-46).

Run it after stopping analytics-service. It keeps sending redirects and waits until Prometheus
fires ServiceDown for analytics and DependencyCallsFailing for the redirect's calls to it.
While analytics is down the redirects must still work (the click is best effort, ADR-001).

Usage: docker compose stop analytics && python tests/system/alert_check.py
"""

import os
import sys
import time

import httpx

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
LINK_URL = os.environ.get("LINK_URL", "http://localhost:8001")
REDIRECT_URL = os.environ.get("REDIRECT_URL", "http://localhost:8000")
WAIT_SECONDS = 120
EXPECTED = {("ServiceDown", "analytics"), ("DependencyCallsFailing", "analytics")}


def firing(http: httpx.Client) -> set[tuple[str, str]]:
    alerts = http.get(f"{PROMETHEUS_URL}/api/v1/alerts").json()["data"]["alerts"]
    return {
        (a["labels"]["alertname"], a["labels"].get("job") or a["labels"].get("dependency", ""))
        for a in alerts
        if a["state"] == "firing"
    }


def main() -> None:
    with httpx.Client(timeout=5.0) as http:
        code = http.post(f"{LINK_URL}/links", json={"url": "https://example.com/alert"}).json()[
            "code"
        ]
        deadline = time.monotonic() + WAIT_SECONDS
        seen: set[tuple[str, str]] = set()
        while time.monotonic() < deadline:
            for _ in range(5):
                status = http.get(f"{REDIRECT_URL}/{code}", follow_redirects=False).status_code
                if status != 302:
                    print(f"FAIL: redirect answered {status} while analytics is down")
                    sys.exit(1)
            seen = firing(http)
            if seen >= EXPECTED:
                print(f"ok:   alerts firing: {sorted(seen)}")
                print("ok:   redirects kept working while analytics was down")
                print("Alert check passed")
                return
            time.sleep(2)
    print(f"FAIL: expected {sorted(EXPECTED)}, firing after {WAIT_SECONDS}s: {sorted(seen)}")
    sys.exit(1)


if __name__ == "__main__":
    main()
