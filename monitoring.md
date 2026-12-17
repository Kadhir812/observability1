# Monitoring Setup: App VM and Monitoring VM

How to set up monitoring for the apps run by the App Launcher, on two Windows VMs.
Last updated: 2026-12-17.

## Overview

| | App VM | Monitoring VM |
|---|---|---|
| Private IP (test setup) | `10.0.2.4` | `10.0.3.4` |
| Runs | App Launcher, apps, nginx, Postgres | Prometheus, Grafana, monitoring agent |
| Folder | `C:\applauncher` | `C:\monitoring` |

The **App Launcher** is the "Manager": it knows which apps exist and which
dashboard belongs to each one. The Monitoring VM **pulls** everything from it.
Nothing on the App VM writes to Prometheus or Grafana.

```text
Monitoring VM                                              App VM
-------------                                              ------
obs-agent   ── every 15 s ── :80 ──> nginx ──> App Launcher  GET /api/scrape-targets
   │                                                         (targets + dashboards, no token)
   ├─> runtime\prometheus-app-targets.json ──> Prometheus
   └─> runtime\grafana-dashboards\<app>.json ──> Grafana

Prometheus  ── every 5 s ─── :80 ──> nginx ──> /<app>/metrics

App Launcher ── :9443 (AGENT_TOKEN) ──> obs-agent   (status, start/stop Prometheus and Grafana)
Browser      ── :3000 ──> Grafana                   (the launcher's "Dashboard" links)
```

| Direction | Port | Used for | Token |
|---|---|---|---|
| Monitoring VM → App VM | `80` | Poll `/api/scrape-targets`, scrape `/<app>/metrics` | None |
| App VM → Monitoring VM | `9443` | Launcher calls the agent (`/services`) | `AGENT_TOKEN` |
| Users → Monitoring VM | `3000` | Open Grafana | Grafana login |

### What one poll does

`GET /api/scrape-targets` returns one entry per app that has `"prometheus": true` in
`config.json`:

```json
{
  "targets": ["10.0.2.4:wallet"],
  "labels": {"app_id": "wallet", "app_name": "Wallet", "app_path": "/wallet", "__metrics_path__": "/metrics"},
  "grafana-dashboard": { ...contents of the app's dashboard JSON, or null... }
}
```

The agent turns that into:

| From the launcher | On the Monitoring VM |
|---|---|
| `"10.0.2.4:wallet"` (`host:view_name`) | Prometheus scrapes `http://10.0.2.4:80/wallet/metrics` |
| `app_id` | Prometheus label `job="wallet"`; dashboard uid `wallet` (URL `/d/wallet`); hidden dashboard variable `$job = wallet` |
| `grafana-dashboard` | `runtime\grafana-dashboards\wallet.json`, loaded by Grafana into the **Applications** folder |
| `grafana-dashboard: null` | Metrics only, no dashboard |
| App removed, or `prometheus` not `true` | Its target and dashboard are removed |

A change on the App VM reaches Prometheus within ~20 s and Grafana within ~25 s.

## App VM: what monitoring needs

These are the only monitoring-related requirements on the App VM.

1. **nginx on port 80** serves the launcher at `/` and each app at `/<view_name>/`.
   `http://<APP_VM_HOST>/<view_name>/metrics` must return Prometheus text
   (lines starting with `# HELP` / `# TYPE`), not HTML or a 404.
2. **`config.json`**: each app to monitor has `"prometheus": true`. `view_name`
   (defaults to the app id) is used for the URL path and the dashboard file name.
3. **Dashboard file** per app (`<view_name>.json` in the launcher's Grafana folder):
   - every query filters with `job="$job"` (the agent defines `$job`)
   - Prometheus data source uid `workspace-prometheus`
   - keep `view_name` equal to the app id, so the launcher's **Dashboard** link
     (`http://<MONITORING_VM_HOST>:3000/d/<app_id>`) matches the dashboard uid
4. **`APP_VM_HOST`** in the App VM `.env` is the address Prometheus scrapes: use the
   address the Monitoring VM can reach (private IP if both VMs share a network).
5. **`AGENT_TOKEN`** in the App VM `.env` is the same value as on the Monitoring VM.
6. **The launcher must not push dashboards to Grafana.** Grafana loads them from the
   agent's files and rejects API saves with `400 Cannot save provisioned dashboard`;
   a launcher that still pushes shows *"Dashboard upload failed (400)"* on every
   app card. Remove the push loop, `POST /api/dashboards/sync` and the warning.
   `GRAFANA_TOKEN` is then no longer needed on the App VM.

### Azure NSG and Windows Firewall (App VM)

Allow **TCP 80 from the Monitoring VM**. If port 80 is already open to everyone for
users, nothing more is needed. Ports `8090` and `8001-8025` no longer need to be
reachable from the Monitoring VM.

`/api/scrape-targets` has no token. If the launcher is on a public IP, limit that
path to the Monitoring VM's IP in nginx, for example:

```nginx
location = /api/scrape-targets {
    allow 10.0.3.4;
    deny all;
    proxy_pass http://127.0.0.1:8090;
}
```

## Monitoring VM: step by step

All commands run in `C:\monitoring`. The Windows services point at this folder, so
do not move it after setup.

### Step 1. Install the tools

| Tool | Default location (set in `.env`) |
|---|---|
| Python 3.12+ with the `py` launcher, on PATH | python.org installer |
| NSSM 2.24 | `C:\nssm-2.24\win64\nssm.exe` |
| Prometheus 3.x (`windows-amd64` zip) | `C:\prometheus-3.17.0.windows-amd64` |
| Grafana OSS (Windows installer) | `C:\Program Files\GrafanaLabs\grafana`, service `Grafana` |

The `python.exe` in `WindowsApps` is only the Microsoft Store shortcut. Open a new
PowerShell after installing Python.

Why NSSM: `prometheus.exe` and `uvicorn` are console programs and cannot run as
Windows services on their own. NSSM wraps them, starts them at boot, restarts them if
they crash and writes their output to `runtime\logs`. Grafana's installer creates its
own service.

### Step 2. Copy the files

Copy the repository to `C:\monitoring`:

```text
agent\main.py              the agent
common\env.py              reads .env
infra\prometheus.yml       Prometheus config template
infra\grafana-datasource.yaml   Grafana data source (uid workspace-prometheus)
infra\grafana-dashboards.yaml   Grafana dashboard provider (runtime\grafana-dashboards)
infra\grafana-custom.ini   Grafana listen address and port
scripts\setup.py           installs everything
requirements.txt
.env.example
```

### Step 3. Create `.env`

```powershell
Copy-Item .env.example .env
```

Edit `C:\monitoring\.env`:

| Key | Example | Meaning |
|---|---|---|
| `APP_VM_HOST` | `10.0.2.4` | App VM address (used when `MANAGER_URL` is not set) |
| `MANAGER_PORT` | `80` | nginx port on the App VM |
| `MANAGER_URL` | `http://20.41.220.186/AppLauncher` | Optional. Set when the launcher is behind a path; replaces `APP_VM_HOST`/`MANAGER_PORT` for polling |
| `APP_HTTP_PORT` | `80` | Optional. nginx port used to scrape `/<app>/metrics` |
| `AGENT_PORT` | `9443` | Agent port |
| `AGENT_BIND_HOST` | `0.0.0.0` | Agent listen address |
| `PROMETHEUS_PORT` | `9090` | Prometheus (listens on `127.0.0.1` only) |
| `GRAFANA_PORT` | `3000` | Grafana |
| `NSSM_EXE` | `C:/nssm-2.24/win64/nssm.exe` | |
| `PROMETHEUS_HOME` | `C:/prometheus-3.17.0.windows-amd64` | |
| `PROMETHEUS_DATA_DIR` | `C:/monitoring/prom-data` | Prometheus data (kept 30 days; `PROMETHEUS_RETENTION` to change) |
| `GRAFANA_HOME` | `C:/Program Files/GrafanaLabs/grafana` | |
| `PROMETHEUS_SERVICE` | `obs-prometheus` | Service name |
| `GRAFANA_SERVICE` | `Grafana` | Service name |
| `AGENT_TOKEN` | *(secret)* | **Same value as in the App VM `.env`** |

- Use forward slashes in paths.
- The agent polls `MANAGER_URL/api/scrape-targets` if `MANAGER_URL` is set,
  otherwise `http://APP_VM_HOST:MANAGER_PORT/api/scrape-targets`.
- `AGENT_TOKEN` is used only when the launcher calls the agent. If it differs between
  the VMs, the launcher shows **agent: offline**. Polling does not use it.
- `.env` holds a secret and is not committed (`.gitignore`).

### Step 4. Python venv

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### Step 5. Run setup

From **Administrator PowerShell**:

```powershell
.venv\Scripts\python scripts\setup.py
```

| # | What it does | Result |
|---|---|---|
| 1 | Checks `.env` | Stops with a list of missing keys |
| 2 | Renders `infra\prometheus.yml` | `runtime\prometheus.yml`; `runtime\prometheus-app-targets.json` (empty, only if missing) |
| 3 | Renders `infra\grafana-datasource.yaml` | `<GRAFANA_HOME>\conf\provisioning\datasources\obs-prometheus.yaml` |
| 4 | Renders `infra\grafana-dashboards.yaml` | `<GRAFANA_HOME>\conf\provisioning\dashboards\obs-apps.yaml` → folder `runtime\grafana-dashboards` |
| 5 | Renders `infra\grafana-custom.ini` | `<GRAFANA_HOME>\conf\custom.ini` (first original kept as `custom.ini.original`) |
| 6 | Installs Prometheus with NSSM | Service `obs-prometheus`, automatic, `127.0.0.1:9090`; waits until ready |
| 7 | Sets Grafana to automatic and restarts it | Loads the provisioning; waits until ready |
| 8 | Installs the agent with NSSM | Service `obs-agent`, automatic, `0.0.0.0:9443`; waits until ready |

Running it again is safe: it reinstalls `obs-prometheus` and `obs-agent` and restarts
Grafana. Prometheus data is kept. Monitoring is down for about a minute.

`setup.py` does **not** create firewall rules. Do step 6.

### Step 6. Network rules (Monitoring VM)

Inbound rules, in the Azure NSG **and** Windows Firewall (both must allow it):

| Port | From | Why |
|---|---|---|
| `9443` | App VM only | Launcher calls the agent |
| `3000` | Users who open Grafana (and the App VM if needed) | Grafana |
| `9090` | Nobody | Prometheus listens on `127.0.0.1` only |

Windows Firewall, from Administrator PowerShell:

```powershell
netsh advfirewall firewall add rule name="obs-agent"   dir=in action=allow protocol=TCP localport=9443 remoteip=10.0.2.4
netsh advfirewall firewall add rule name="obs-grafana" dir=in action=allow protocol=TCP localport=3000 remoteip=any
```

Azure NSG (`<RG>` = resource group, `<NSG>` = the Monitoring VM's NSG):

```bash
az network nsg rule create -g <RG> --nsg-name <NSG> -n Allow-Agent-9443-From-AppVM --priority 300 --direction Inbound --access Allow --protocol Tcp --source-address-prefixes 10.0.2.4/32 --source-port-ranges '*' --destination-address-prefixes 10.0.3.4/32 --destination-port-ranges 9443
az network nsg rule create -g <RG> --nsg-name <NSG> -n Allow-Grafana-3000 --priority 310 --direction Inbound --access Allow --protocol Tcp --source-address-prefixes <trusted range> --source-port-ranges '*' --destination-address-prefixes 10.0.3.4/32 --destination-port-ranges 3000
```

Use the exact IP with `/32`, not the whole virtual network. Outbound traffic (to
port 80 on the App VM) is allowed by Azure by default.

### Step 7. Check

```powershell
Get-Service obs-agent,obs-prometheus,Grafana | Select Name,Status,StartType
Get-Content runtime\logs\obs-agent.log -Tail 20
Get-Content runtime\prometheus-app-targets.json
Get-ChildItem runtime\grafana-dashboards
(Invoke-RestMethod http://127.0.0.1:9090/api/v1/targets).data.activeTargets |
  Select @{n='job';e={$_.labels.job}},scrapeUrl,health,lastError
```

Expected:

| Check | Result |
|---|---|
| Services | `obs-agent`, `obs-prometheus`, `Grafana`: **Running**, **Automatic** |
| Agent log | No `Could not refresh targets/dashboards` lines |
| `prometheus-app-targets.json` | One entry per app, `"10.0.2.4:80"` with `"__metrics_path__": "/<app>/metrics"`, no `grafana-dashboard` key |
| `runtime\grafana-dashboards` | One `<app_id>.json` per app with a dashboard |
| Prometheus targets | `up` for running apps, `down` (502) for stopped apps |
| Grafana | Folder **Applications** with one dashboard per app; `/d/<app_id>` opens it |

Reachability from the Monitoring VM:

```powershell
Invoke-WebRequest http://10.0.2.4/api/scrape-targets -UseBasicParsing | Select StatusCode
Invoke-WebRequest http://10.0.2.4/wallet/metrics -UseBasicParsing | Select StatusCode   # 200 while the app runs
```

### Files and logs

| Path | What |
|---|---|
| `.env` | Settings and `AGENT_TOKEN` (secret) |
| `runtime\prometheus.yml` | Rendered Prometheus config (job `applications`, `file_sd`, re-read every 5 s, `job` = `app_id`) |
| `runtime\prometheus-app-targets.json` | Targets, written by the agent |
| `runtime\grafana-dashboards\` | Dashboards, written by the agent. **The agent owns this folder:** any `.json` the launcher does not list is deleted |
| `runtime\logs\obs-agent.log` | Agent log |
| `runtime\logs\obs-prometheus.log` | Prometheus log |
| `<GRAFANA_HOME>\data\log\grafana.log` | Grafana log (search `provisioning.dashboard` for dashboard errors) |
| `prom-data\` | Prometheus data |

Remove the `obs-agent` and `obs-prometheus` services:
`.venv\Scripts\python scripts\setup.py remove` (Grafana stays installed).

## Agent API (port 9443)

| Endpoint | Auth | Does |
|---|---|---|
| `GET /health` | None | `{"status": "ok"}` |
| `GET /services` | `Authorization: Bearer <AGENT_TOKEN>` | State of Prometheus and Grafana: `running`, `starting`, `stopping`, `stopped`, `missing`, `unknown` |
| `POST /services/{prometheus\|grafana}/{start\|stop}` | `Authorization: Bearer <AGENT_TOKEN>` | Starts or stops the service |

## Changing a dashboard

Edit the app's dashboard JSON on the App VM. The agent picks it up on its next poll
and Grafana reloads it within ~25 s. Edits saved in the Grafana UI are refused
(`allowUiUpdates: false`): use **Save as / Copy JSON**, paste it into the file on the
App VM, and keep `job="$job"` in every query.

## Adding a new app

| # | What | Where |
|---|---|---|
| 1 | Backend exposes `/metrics`, reachable at `http://<APP_VM_HOST>/<view_name>/metrics` through nginx | App VM |
| 2 | Entry in `config.json` with `"prometheus": true` | App VM |
| 3 | Dashboard file `<view_name>.json`, every query with `job="$job"`, data source uid `workspace-prometheus` | App VM |
| 4 | Nothing | Monitoring VM: target within ~20 s, dashboard within ~25 s |

## Troubleshooting

| Symptom | Check |
|---|---|
| Agent log: `Could not refresh targets/dashboards … ConnectError` | App VM reachable on port 80? `MANAGER_URL` / `APP_VM_HOST` / `MANAGER_PORT` correct? Launcher running? |
| Agent log: `… 404` | Wrong path: set `MANAGER_URL` if the launcher is behind a prefix (e.g. `/AppLauncher`) |
| Agent log: `… invalid scrape-target list` | The launcher returned something that is not the expected list; nothing is updated until it is fixed |
| Target **down**, `502 Bad Gateway` | The app is stopped: start it from the launcher |
| Target **down**, `404` or HTML | nginx does not route `/<view_name>/metrics` to the backend's `/metrics` |
| Target **down**, `context deadline exceeded` | Port 80 on the App VM not reachable from the Monitoring VM (NSG / firewall) |
| Launcher: **agent: offline** | Port 9443 open from the App VM (step 6)? `obs-agent` running? Same `AGENT_TOKEN` on both VMs? |
| Launcher: *Dashboard upload failed (400) … provisioned dashboard* | The launcher still pushes dashboards: remove the push (App VM item 6). Grafana itself is fine |
| Grafana: **Dashboard not found** at `/d/<app_id>` | Is `runtime\grafana-dashboards\<app_id>.json` there? Errors in `grafana.log` (`provisioning.dashboard`)? `view_name` different from the app id? |
| Dashboard panels **No data** | App running and target `up`? Queries use `job="$job"`? Data source uid `workspace-prometheus`? |
| `grafana.log`: `deprecatedInternalID … already in use` | A dashboard uid changed under the same file name. Delete the file and let the agent rewrite it, or restart Grafana |
| Old copies of the dashboards in other folders | Left over from the old push design: delete them in Grafana |
