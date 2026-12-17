"""Monitoring agent: controls monitoring services and refreshes Prometheus targets and Grafana dashboards."""

import asyncio
import json
import logging
import re
import secrets
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from fastapi import FastAPI, HTTPException, Request

from common import env

SERVICES = {
    "prometheus": env.get("PROMETHEUS_SERVICE", "obs-prometheus"),
    "grafana": env.get("GRAFANA_SERVICE", "Grafana"),
}
READY_URLS = {
    "prometheus": f"http://127.0.0.1:{env.get_int('PROMETHEUS_PORT', 9090)}/-/ready",
    "grafana": f"http://127.0.0.1:{env.get_int('GRAFANA_PORT', 3000)}/api/health",
}
# sc.exe error codes that just mean "already in that state"
HARMLESS_SC_ERRORS = {"1056", "1062"}
TARGETS_FILE = env.RUNTIME_DIR / "prometheus-app-targets.json"
# Grafana's file provider (provisioning/dashboards/obs-apps.yaml, written by setup.py) loads this folder.
DASHBOARDS_DIR = env.RUNTIME_DIR / "grafana-dashboards"
DASHBOARD_KEY = "grafana-dashboard"
# Base URL of the App Launcher; the agent GETs <MANAGER_URL>/api/scrape-targets.
# Default: the App VM's nginx on port 80, which proxies / to the launcher.
# Set MANAGER_URL when it sits behind a path, e.g. http://20.41.220.186/AppLauncher
MANAGER_URL = env.get("MANAGER_URL", "").rstrip("/") or (
    f"http://{env.get('APP_VM_HOST')}:{env.get_int('MANAGER_PORT', 80)}"
)
# Targets sent as "host:<view_name>" are scraped through the App VM's nginx: http://host:<port>/<view_name>/metrics
APP_HTTP_PORT = env.get_int("APP_HTTP_PORT", 80)
TARGET_POLL_SECONDS = 15
logger = logging.getLogger(__name__)


def write_json(path: Path, data) -> None:
    """Write atomically, and skip the write when the content is unchanged (no needless reloads)."""
    text = json.dumps(data, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        "w", encoding="utf-8", newline="", dir=path.parent, delete=False, suffix=".tmp"
    ) as tmp:
        tmp.write(text)
        temp_path = Path(tmp.name)
    try:
        # Windows refuses the replace while Prometheus/Grafana has the file open for reading; retry briefly.
        for attempt in range(10):
            try:
                temp_path.replace(path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.1)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def scrape_groups(group: dict) -> list[dict]:
    """Prometheus target groups for one Manager group; 'host:<view_name>' becomes nginx host:port + path."""
    labels = group["labels"]
    plain, by_path = [], []
    for target in group["targets"]:
        host, _, port = target.rpartition(":")
        if host and port and not port.isdigit():
            metrics_path = labels.get("__metrics_path__", "/metrics")
            by_path.append(
                {
                    "targets": [f"{host}:{APP_HTTP_PORT}"],
                    "labels": {**labels, "__metrics_path__": f"/{port.strip('/')}{metrics_path}"},
                }
            )
        else:
            plain.append(target)
    return ([{"targets": plain, "labels": labels}] if plain else []) + by_path


def with_job_variable(dashboard: dict, app_id: str) -> dict:
    """Queries use job="$job"; Prometheus sets job from app_id, so define $job as a hidden constant."""
    templating = dashboard.get("templating") if isinstance(dashboard.get("templating"), dict) else {}
    variables = [v for v in templating.get("list", []) if not (isinstance(v, dict) and v.get("name") == "job")]
    job = {"type": "constant", "name": "job", "query": app_id, "hide": 2,
           "current": {"text": app_id, "value": app_id}}
    return {**dashboard, "templating": {**templating, "list": [job, *variables]}}


def write_targets(targets: list[dict]) -> None:
    write_json(TARGETS_FILE, targets)


def safe_name(app_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", app_id)[:40]


def write_dashboards(dashboards: dict[str, dict]) -> None:
    """One file per app; files of apps no longer listed are removed (Grafana then drops the dashboard)."""
    DASHBOARDS_DIR.mkdir(parents=True, exist_ok=True)
    wanted = set()
    for app_id, dashboard in dashboards.items():
        dashboard = {**with_job_variable(dashboard, app_id), "id": None}
        # uid = app_id: stable across updates and matches the launcher's Dashboard link (/d/<app_id>).
        dashboard.setdefault("uid", safe_name(app_id))
        # File name follows the uid: Grafana ties a file to the dashboard it first created, so a uid
        # change under the same file name fails ("deprecatedInternalID already in use").
        path = DASHBOARDS_DIR / f"{safe_name(str(dashboard['uid']))}.json"
        write_json(path, dashboard)
        wanted.add(path.name)
    # The folder belongs to the agent: anything not listed by the Manager is removed.
    for old in DASHBOARDS_DIR.glob("*.json"):
        if old.name not in wanted:
            old.unlink()


def split_config(groups) -> tuple[list[dict], dict[str, dict]]:
    """Manager response -> (Prometheus target groups, {app_id: dashboard})."""
    if not isinstance(groups, list):
        raise ValueError("Manager returned an invalid scrape-target list.")
    targets, dashboards = [], {}
    for group in groups:
        if (
            not isinstance(group, dict)
            or not isinstance(group.get("targets"), list)
            or not isinstance(group.get("labels"), dict)
            or any(not isinstance(target, str) for target in group["targets"])
        ):
            raise ValueError("Manager returned an invalid scrape-target list.")
        dashboard = group.get(DASHBOARD_KEY)
        if dashboard is not None:
            app_id = group["labels"].get("app_id")
            if not isinstance(dashboard, dict) or not isinstance(app_id, str) or not app_id:
                raise ValueError("Manager returned a dashboard without a valid app_id.")
            dashboards[app_id] = dashboard
        # Prometheus only gets targets and labels, not the dashboard JSON.
        targets.extend(scrape_groups(group))
    return targets, dashboards


async def poll_scrape_targets_once() -> None:
    # /api/scrape-targets is open on the Manager (through nginx :80): no token is sent.
    async with httpx.AsyncClient(base_url=MANAGER_URL + "/", timeout=10) as client:
        response = await client.get("api/scrape-targets")  # relative: keeps any path in MANAGER_URL
    response.raise_for_status()
    targets, dashboards = split_config(response.json())
    write_targets(targets)
    write_dashboards(dashboards)


async def poll_scrape_targets() -> None:
    while True:
        try:
            await poll_scrape_targets_once()
        except (httpx.HTTPError, OSError, ValueError) as exc:
            logger.warning("Could not refresh targets/dashboards from Manager: %s", exc)
        await asyncio.sleep(TARGET_POLL_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    poller = asyncio.create_task(poll_scrape_targets())
    try:
        yield
    finally:
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Monitoring Agent", lifespan=lifespan)


def check_token(request: Request) -> None:
    expected = env.get("AGENT_TOKEN", "")
    supplied = request.headers.get("authorization", "")
    if not expected or not secrets.compare_digest(supplied.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(status_code=401, detail="Wrong or missing token.")


def sc(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sc.exe", *args], capture_output=True, text=True, timeout=20)


def service_state(name: str) -> str:
    """running | start_pending | stop_pending | stopped | missing | unknown"""
    try:
        result = sc("query", name)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if "1060" in result.stdout:
        return "missing"
    match = re.search(r"STATE\s*:\s*\d+\s+(\w+)", result.stdout)
    return match.group(1).lower() if match else "unknown"


def is_ready(service: str) -> bool:
    try:
        return httpx.get(READY_URLS[service], timeout=1.5).status_code == 200
    except httpx.HTTPError:
        return False


def describe(service: str) -> dict:
    state = service_state(SERVICES[service])
    if state == "running" and not is_ready(service):
        state = "starting"
    elif state == "start_pending":
        state = "starting"
    elif state == "stop_pending":
        state = "stopping"
    return {"service": SERVICES[service], "state": state}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/services")
def services(request: Request):
    check_token(request)
    return {name: describe(name) for name in SERVICES}


@app.post("/services/{name}/{action}")
def control(name: str, action: str, request: Request):
    check_token(request)
    if name not in SERVICES or action not in ("start", "stop"):
        raise HTTPException(status_code=404, detail="Use prometheus|grafana and start|stop.")
    try:
        result = sc(action, SERVICES[name])
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=500, detail=f"sc.exe failed: {exc}") from exc
    failed = re.search(r"FAILED (\d+)", result.stdout + result.stderr)
    if failed and failed.group(1) not in HARMLESS_SC_ERRORS:
        detail = (result.stdout + result.stderr).strip().splitlines()[-1]
        if failed.group(1) == "5":
            detail = "Access denied. Run the agent service as LocalSystem (setup.py does this)."
        raise HTTPException(status_code=500, detail=f"{action} {SERVICES[name]}: {detail}")
    return {name: describe(name)}
