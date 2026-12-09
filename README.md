# LinkLite

URL shortener with click analytics, built as the vehicle for an intelligent CI/CD pipeline with AI-augmented quality gates (X-Ops course project, UBI 2026/27).

Project management: Jira project `XP` (https://guerreroortiz4.atlassian.net).

## Architecture

Three small FastAPI services, each owning its data (see [ADR-001](docs/adr/ADR-001-architectural-style.md)):

| Service | Port (local) | Responsibility |
|---|---|---|
| `link` | 8001 | Validate URLs, create and read short links |
| `redirect` | 8000 | Resolve a short code and redirect (hot path) |
| `analytics` | 8003 | Record clicks and return statistics |

## Run

```bash
docker compose up --build
```

Then open **http://localhost:8001** to create short links and see how many times each one was opened. The same can be done with the API:

```bash
curl -X POST localhost:8001/links -H 'Content-Type: application/json' -d '{"url": "https://example.com"}'
curl -i localhost:8000/<code>
```

## Observability

`docker compose up` also starts Prometheus (http://localhost:9090) and Grafana (http://localhost:3000, read-only without login). The dashboard **LinkLite – redirect bottleneck** shows how much of the redirect time is spent waiting on link-service and analytics-service, the known weakness accepted in ADR-001.

To fill the dashboard with data:

```bash
.venv/bin/python scripts/generate_traffic.py 600
```

Each service exposes its metrics at `/metrics`. The redirect service also records how long each call to the other services takes (`linklite_dependency_call_seconds`). Prometheus reads them every 5 seconds; its settings and the dashboard live in `observability/`.

### AI alert summary

Prometheus has three alert rules in `observability/prometheus/alerts.yml`: a service is down, the redirect's calls to another service fail, or redirects are slow. When an alert fires, this script asks Claude for a short summary (what is happening, the likely cause, the user impact and what to check first) and saves it to `alert-summary.md`:

```bash
.venv/bin/python observability/ai-alert/summarize_alert.py
```

Prometheus decides when an alert fires; the AI only explains it. The model, prompt and settings are versioned in `observability/ai-alert/`. To try it, stop a service (`docker compose stop analytics`) and wait about 30 seconds. The script needs Claude API credentials (`ANTHROPIC_API_KEY`).

## Develop

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov
```

## Pipeline

Every pull request runs [CI](.github/workflows/ci.yml). A pull request can only be merged into `main` when these six gates pass:

1. **Lint and unit tests**: ruff, and pytest with coverage of at least 80%.
2. **SAST (Semgrep)**: security rules on the code.
3. **Quality gate (SonarCloud)**: quality, security and coverage of the new code.
4. **Build images and smoke test**: builds the system with Docker Compose, tests it end to end, checks Prometheus and Grafana, then stops analytics-service and checks that the alerts fire while redirects keep working.
5. **AI code review**: Claude reviews the diff (see `ai-gates/code-review/`).
6. **DAST (OWASP ZAP)**: attacks the running services (see `dast/`).

After a merge to `main` the same gates run again (except the AI code review, which reviews pull requests only), and then the pipeline delivers the release:

7. **Publish images**: the three LinkLite images are pushed to GitHub Container Registry (`ghcr.io/santinator2728/linklite-*`), tagged with the commit SHA.
8. **Deploy to staging**: exactly those images are pulled (nothing is built again) and started in the `staging` environment, then the deployed release is checked with the smoke test and the observability check. Each deployment is listed on the repository's *Environments* page. Staging is temporary: it runs on the CI runner and is stopped after the checks.

Known limitation: the publish job builds the images again instead of reusing the ones the gates tested. That is why the deploy job tests the published images once more before the release counts as deployed.

To run the staging setup on your own machine with images you built locally:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.staging.yml IMAGE_PREFIX=local IMAGE_TAG=dev docker compose up --build
```
