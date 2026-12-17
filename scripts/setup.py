"""Set up the Monitoring VM from an Administrator PowerShell:

    .venv\\Scripts\\python scripts\\setup.py
    .venv\\Scripts\\python scripts\\setup.py remove

What runs here:
    obs-agent       polls <MANAGER_URL>/api/scrape-targets every 15 s and writes
                    runtime/prometheus-app-targets.json  (read by Prometheus)
                    runtime/grafana-dashboards/<app>.json (loaded by Grafana)
    obs-prometheus  scrapes the apps listed in the targets file
    Grafana         shows the dashboards from runtime/grafana-dashboards
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from common import env  # noqa: E402

RUNTIME = env.RUNTIME_DIR
INFRA = ROOT / "infra"
PYTHON = sys.executable
SERVICES = ["obs-agent", env.get("PROMETHEUS_SERVICE", "obs-prometheus")]


# ---------------------------------------------------------------- helpers
def step(text: str) -> None:
    print(f"\n==> {text}")


def render(template: Path, **extra: str) -> str:
    """Replace {{KEY}} with .env values (and extra values)."""
    values = {**os.environ, **extra}
    text = template.read_text(encoding="utf-8")

    def value(match):
        key = match.group(1)
        if key not in values:
            raise SystemExit(f"{template.name}: {{{{{key}}}}} is not set in .env")
        return values[key]

    return re.sub(r"\{\{([A-Z0-9_]+)\}\}", value, text)


def write(path: Path, text: str, backup: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.with_name(path.name + ".original")
    if backup and path.is_file() and not original.exists():
        path.replace(original)
        print(f"  backed up {path.name} -> {original.name}")
    path.write_text(text, encoding="utf-8")
    print(f"  wrote {path}")


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(list(command), capture_output=True, text=True)
    if check and result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        raise SystemExit(f"Command failed: {' '.join(command)}\n{output}")
    return result


def nssm(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return run(env.get("NSSM_EXE"), *args, check=check)


def install_service(name: str, program: str, arguments: str, directory: Path) -> None:
    """(Re)create a Windows service with NSSM: automatic start, output to runtime/logs/<name>.log."""
    if nssm("status", name, check=False).returncode == 0:
        nssm("stop", name, check=False)
        nssm("remove", name, "confirm")
    nssm("install", name, program)
    nssm("set", name, "AppParameters", arguments)
    nssm("set", name, "AppDirectory", str(directory))
    logs = RUNTIME / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    nssm("set", name, "AppStdout", str(logs / f"{name}.log"))
    nssm("set", name, "AppStderr", str(logs / f"{name}.log"))
    nssm("set", name, "Start", "SERVICE_AUTO_START")
    print(f"  service {name} installed (automatic start)")


def require(*keys: str) -> None:
    missing = [k for k in keys if not env.get(k, "")]
    if missing:
        raise SystemExit(f"Set these in .env first: {', '.join(missing)}")


def wait_ready(name: str, url: str, seconds: int = 120) -> None:
    for _ in range(seconds // 2):
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                print(f"  {name} is ready")
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise SystemExit(f"{name} did not become ready within {seconds} s ({url}). Check runtime/logs.")


# ---------------------------------------------------------------- monitoring VM
def setup_monitoring() -> None:
    require("AGENT_TOKEN", "NSSM_EXE", "PROMETHEUS_HOME", "PROMETHEUS_DATA_DIR", "GRAFANA_HOME",
            "PROMETHEUS_PORT", "GRAFANA_PORT", "AGENT_BIND_HOST", "AGENT_PORT")
    if not (env.get("MANAGER_URL", "") or env.get("APP_VM_HOST", "")):
        raise SystemExit("Set MANAGER_URL (e.g. http://20.41.220.186/AppLauncher) or APP_VM_HOST in .env.")
    prometheus_service = env.get("PROMETHEUS_SERVICE", "obs-prometheus")
    grafana_service = env.get("GRAFANA_SERVICE", "Grafana")
    grafana_home = Path(env.get("GRAFANA_HOME"))
    provisioning = grafana_home / "conf" / "provisioning"

    step("Render Prometheus and Grafana config")
    prometheus_config = RUNTIME / "prometheus.yml"
    app_targets_file = RUNTIME / "prometheus-app-targets.json"
    if not app_targets_file.is_file():
        write(app_targets_file, "[]\n")  # the agent fills it on its first poll
    write(prometheus_config, render(INFRA / "prometheus.yml", APP_TARGETS_FILE=app_targets_file.as_posix()))
    write(provisioning / "datasources" / "obs-prometheus.yaml", render(INFRA / "grafana-datasource.yaml"))
    dashboards_dir = RUNTIME / "grafana-dashboards"
    dashboards_dir.mkdir(parents=True, exist_ok=True)
    write(provisioning / "dashboards" / "obs-apps.yaml",
          render(INFRA / "grafana-dashboards.yaml", DASHBOARDS_DIR=dashboards_dir.as_posix()))
    write(grafana_home / "conf" / "custom.ini", render(INFRA / "grafana-custom.ini"), backup=True)

    step("Prometheus service")
    data_dir = Path(env.get("PROMETHEUS_DATA_DIR"))
    data_dir.mkdir(parents=True, exist_ok=True)
    install_service(
        prometheus_service,
        str(Path(env.get("PROMETHEUS_HOME")) / "prometheus.exe"),
        f'--config.file="{prometheus_config}" --storage.tsdb.path="{data_dir}" '
        f'--storage.tsdb.retention.time={env.get("PROMETHEUS_RETENTION", "30d")} '
        f'--web.listen-address=127.0.0.1:{env.get("PROMETHEUS_PORT")}',
        Path(env.get("PROMETHEUS_HOME")),
    )
    nssm("start", prometheus_service)
    wait_ready("Prometheus", f"http://127.0.0.1:{env.get('PROMETHEUS_PORT')}/-/ready")

    step("Grafana service (restart to load the new provisioning)")
    run("sc.exe", "config", grafana_service, "start=", "auto")
    run("sc.exe", "stop", grafana_service, check=False)
    time.sleep(5)
    run("sc.exe", "start", grafana_service, check=False)
    wait_ready("Grafana", f"http://127.0.0.1:{env.get('GRAFANA_PORT')}/api/health")

    step("Monitoring agent service")
    install_service(
        "obs-agent", PYTHON,
        f"-m uvicorn agent.main:app --host {env.get('AGENT_BIND_HOST')} --port {env.get('AGENT_PORT')}",
        ROOT,
    )
    nssm("start", "obs-agent")
    wait_ready("Agent", f"http://127.0.0.1:{env.get('AGENT_PORT')}/health")

    print(
        "\nMonitoring VM ready. Within ~25 s the agent fills the targets file and Grafana shows the"
        "\napp dashboards in the 'Applications' folder. Agent log: runtime/logs/obs-agent.log"
    )


# ---------------------------------------------------------------- remove
def remove_services() -> None:
    for name in SERVICES:
        if nssm("status", name, check=False).returncode == 0:
            nssm("stop", name, check=False)
            nssm("remove", name, "confirm")
            print(f"  removed {name}")
    print("Grafana's own service is left installed (automatic startup).")


if __name__ == "__main__":
    actions = {"monitoring": setup_monitoring, "remove": remove_services}
    action = sys.argv[1] if len(sys.argv) == 2 else "monitoring"
    if action not in actions:
        raise SystemExit(__doc__)
    actions[action]()
