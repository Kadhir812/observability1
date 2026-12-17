# Monitoring Setup: App VM and Monitoring VM

How the App VM (`C:\applauncher`) and the Monitoring VM (`C:\monitoring`) are set
up for monitoring, step by step, as it was actually done. Last updated: 2026-12-15.

## Overview

| | App VM (this machine) | Monitoring VM |
|---|---|---|
| Private IP | `10.0.2.4` | `10.0.3.4` |
| Public IP | `40.81.234.106` | – |
| Runs | App Launcher, apps, nginx, Postgres | Prometheus, Grafana, monitoring agent |
| Folder | `C:\applauncher` | `C:\monitoring` (the `monitoring_vm` folder) |

The **App Launcher** ([launcher/app_launcher.py](./launcher/app_launcher.py)) is the
"Manager" for monitoring. There is no separate Manager service on the App VM.

```text
Browser ──80──> nginx ──> App Launcher :8090   (UI, start/stop apps, monitoring)
                     └──> /<app>/ ──> app frontend :85xx ──> app backend :80xx

Monitoring VM agent ──80────> nginx ──> App Launcher /api/scrape-targets   (which apps to scrape, no token)
Prometheus          ──80xx──> app backend /metrics               (the metrics)
App Launcher        ──9443──> Monitoring VM agent                (start/stop Prometheus, Grafana)
App Launcher        ──3000──> Grafana API                        (push dashboards)
```

## Status

| Item | State |
|---|---|
| App Launcher | Running on `8090`, opened at `http://40.81.234.106/` |
| Monitoring agent | **online** |
| Prometheus / Grafana | **running** |
| Start after reboot (App VM) | Scheduled tasks `AppLauncher` and `nginx` (see step 11) |
| Start after reboot (Monitoring VM) | Services `Grafana`, `obs-prometheus`, `obs-agent`, all Automatic (see step M4) |
| Prometheus targets | `up` for running apps (TicketRush confirmed `up` on 2026-12-15) |

## App VM: step by step

### Step 1. One nginx config

nginx uses only [nginx.conf](./nginx.conf) in the root, for the launcher and all
apps. The unused per-app templates (`apps\*\nginx.conf`) were deleted.

```text
http://<VM-IP>/            -> App Launcher (127.0.0.1:8090)
http://<VM-IP>/<app>/      -> that app's frontend (127.0.0.1:85xx)
```

nginx listens on `0.0.0.0:80` with `server_name _`, so it answers on both the
private and the public IP. Windows Firewall already allows `nginx.exe`.

### Step 2. Azure NSG: HTTP 80 (public access)

Already present. Lets users open `http://40.81.234.106/`.

| Field | Value |
|---|---|
| Source | Any |
| Source port ranges | `*` |
| Destination | Any |
| Service | HTTP |
| Destination port ranges | `80` |
| Protocol | TCP |
| Action | Allow |

### Step 3. App Launcher rebuilt with monitoring

The old launcher (`app_lanucher.py`) was missing from disk. It was rebuilt as one
file, [launcher/app_launcher.py](./launcher/app_launcher.py), with the old
`process_manager.py` merged in. Sections:

1. **Settings and config.json:** reads the app list from [config.json](./config.json).
2. **Processes:** starts and stops each app's frontend and backend.
3. **Grafana dashboards:** every 10 seconds, pushes new or changed `apps\<app>\dashboard.json` to Grafana.
4. **API, status and applications:** `/api/status`, `/api/applications`, `/api/applications/<app>/start` and `/stop`.
5. **API, monitoring:**
   - `GET /api/scrape-targets`: polled by the agent every 15 s through nginx on port 80. Open, no token.
   - `GET /api/monitoring`: agent, Prometheus and Grafana state.
   - `POST /api/monitoring/<prometheus|grafana>/<start|stop>`.
   - `POST /api/dashboards/sync`: push pending dashboards now.
6. **UI:** serves `launcher\dist`. App cards have **Dashboard** links, and there is a **Monitoring** section.

Run it by hand (from `C:\applauncher`):

```powershell
.venv\Scripts\python launcher\app_launcher.py
```

After changing the UI in `launcher\src`, rebuild it with `npm run build` in `launcher`.

### Step 4. `.env` settings

```ini
APP_VM_HOST=10.0.2.4
MONITORING_VM_HOST=10.0.3.4
MANAGER_PORT=8090        # the App Launcher listens here (nginx on 80 proxies to it)
```

`MANAGER_TOKEN`, `AGENT_TOKEN` and `POSTGRES_APP_PASSWORD` were already
generated. Do **not** run `scripts\generate_tokens.py` again. `.env` is a
secret: keep it on the two VMs only.

### Step 5. Azure NSG rule: 8090 from the Monitoring VM

The agent asks the App Launcher which apps to monitor, every 15 seconds.

**App VM → Networking → Create port rule → Inbound port rule**

| Field | Value |
|---|---|
| Source | IP Addresses |
| Source IP addresses/CIDR ranges | `10.0.3.4/32` |
| Source port ranges | `*` |
| Destination | IP Addresses |
| Destination IP addresses/CIDR ranges | `10.0.2.4/32` |
| Service | Custom |
| Destination port ranges | `8090` |
| Protocol | TCP |
| Action | Allow |
| Priority | `300` |
| Name | `Allow-Launcher-8090-From-MonitoringVM` |

### Step 6. Azure NSG rule: 8001-8025 from the Monitoring VM

Prometheus reads each app backend's `/metrics` directly on its backend port.
The range `8001-8025` is reserved for app backends, so new apps need no new rule.

| Field | Value |
|---|---|
| Source | IP Addresses |
| Source IP addresses/CIDR ranges | `10.0.3.4/32` |
| Source port ranges | `*` |
| Destination | IP Addresses |
| Destination IP addresses/CIDR ranges | `10.0.2.4/32` |
| Service | Custom |
| Destination port ranges | `8001-8025` |
| Protocol | TCP |
| Action | Allow |
| Priority | `310` |
| Name | `Allow-Metrics-8001-8025-From-MonitoringVM` |

### Step 7 (optional). Azure NSG rule: deny everyone else

Azure's default `AllowVnetInBound` rule lets every VM in the virtual network in.
This rule limits `8090` and `8001-8025` to the Monitoring VM only. It must have a
higher priority number than the allow rules.

| Field | Value |
|---|---|
| Source | Any |
| Source port ranges | `*` |
| Destination | Any |
| Service | Custom |
| Destination port ranges | `8090,8001-8025` |
| Protocol | TCP |
| Action | **Deny** |
| Priority | `400` |
| Name | `Deny-Launcher-Metrics-Others` |

Users are not affected: they use port `80`.

Notes:
- Use the Monitoring VM's own IP with `/32` (exactly one machine), not the
  virtual network range `10.0.0.0/16`.
- **Inbound** means traffic arriving at this VM. Outbound traffic from the App VM
  (to `9443` and `3000` on the Monitoring VM) is allowed by Azure by default.

### Step 8. Windows Firewall rules

Azure NSG and Windows Firewall are separate. Both must allow the traffic.

| Name | Direction | Protocol | Local port | Remote IP | Profile |
|---|---|---|---|---|---|
| `launcher-from-monitoring` | Inbound | TCP | `8090` | `10.0.3.4` | Any |
| `metrics-from-monitoring` | Inbound | TCP | `8001-8025` | `10.0.3.4` | Any |

From **Administrator PowerShell**:

```powershell
netsh advfirewall firewall add rule name="launcher-from-monitoring" dir=in action=allow protocol=TCP localport=8090 remoteip=10.0.3.4
netsh advfirewall firewall add rule name="metrics-from-monitoring" dir=in action=allow protocol=TCP localport=8001-8025 remoteip=10.0.3.4
```

Or in `wf.msc`: **Inbound Rules → New Rule → Port → TCP, port → Allow → all
profiles → name**, then **Properties → Scope → Remote IP address → These IP
addresses → `10.0.3.4`**.

### Step 9. App backends listen on `0.0.0.0`

The backends were bound to `127.0.0.1`, so Prometheus could not reach them (the
target timed out). Each `apps\<app>\backend\main.py` now ends with:

```python
uvicorn.run(app, host=os.environ.get("APP_BIND_HOST", "0.0.0.0"), port=...)
```

Access stays limited to `10.0.3.4` by steps 6-8.

### Step 10. Grafana token

The launcher needs `GRAFANA_TOKEN` to push dashboards. It was created from the
App VM:

- Grafana service account **`app-launcher`**, role **Editor**
- Token saved as `GRAFANA_TOKEN` in `C:\applauncher\.env`
- `GRAFANA_ADMIN_PASSWORD` in `.env` updated to Grafana's real admin password
  (the default `admin` had been changed)

Without the token, each app card shows *"GRAFANA_TOKEN is empty in .env…"*.
Restart the launcher after changing `.env`: it reads `.env` only at startup.

### Step 11. Start after reboot

[auto-boot.ps1](./auto-boot.ps1) registers two scheduled tasks (run as SYSTEM, at startup):

| Task | Runs |
|---|---|
| `AppLauncher` | `C:\applauncher\.venv\Scripts\python.exe C:\applauncher\launcher\app_launcher.py` |
| `nginx` | `C:\nginx-1.31.11\nginx.exe -p C:/nginx-1.31.11/ -c C:/applauncher/nginx.conf` |

To re-register, run `auto-boot.ps1` from Administrator PowerShell. The apps
themselves are **not** started at boot: start them from the launcher.

## Port reference (App VM)

| Port | What | Reachable from |
|---:|---|---|
| `80` | nginx | Anyone (Azure rule, step 2) |
| `8090` | App Launcher | This VM (nginx) and the Monitoring VM (steps 5-8) |
| `8001-8025` | App backends and `/metrics` | This VM and the Monitoring VM (steps 6-8) |
| `8501-8525` | App frontends (`vite preview`) | This VM only (nginx) |
| `5432` | Postgres | This VM only |


## Monitoring VM: step by step

The Monitoring VM (`10.0.3.4`, hostname `app2vm`) runs from `C:\monitoring`
(the `monitoring_vm` folder). The Windows services point at this path, so do not
move it.

### Step M1. Install the tools

| Tool | Installed at |
|---|---|
| Python 3.15 (3.12+ needed), with the `py` launcher, added to PATH | python.org installer |
| NSSM 2.24 | `C:\nssm-2.24\win64\nssm.exe` |
| Prometheus 3.17.0 (`windows-amd64`) | `C:\prometheus-3.17.0.windows-amd64` |
| Grafana OSS 13.4.0 | `C:\Program Files\GrafanaLabs\grafana` (Windows service `Grafana`) |

The `python.exe` in `WindowsApps` is only the Microsoft Store shortcut, not a
real Python. Open a new PowerShell after installing Python.

### Step M2. `.env`

`C:\monitoring\.env` holds the App VM's values, with the install folders changed to
match this machine:

```ini
APP_VM_HOST=10.0.2.4
MONITORING_VM_HOST=10.0.3.4
MANAGER_PORT=80          # the agent polls the launcher through the App VM's nginx
AGENT_PORT=9443
PROMETHEUS_PORT=9090
GRAFANA_PORT=3000
AGENT_BIND_HOST=0.0.0.0

NSSM_EXE=C:/nssm-2.24/win64/nssm.exe
PROMETHEUS_HOME=C:/prometheus-3.17.0.windows-amd64
PROMETHEUS_DATA_DIR=C:/monitoring/prom-data
GRAFANA_HOME=C:/Program Files/GrafanaLabs/grafana

PROMETHEUS_SERVICE=obs-prometheus
GRAFANA_SERVICE=Grafana

GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=<real Grafana admin password>
AGENT_TOKEN=<same as the App VM>
```

- `AGENT_TOKEN` **must** be the same on both VMs. If it differs, the launcher
  cannot call the agent (`/services`) and shows **agent: offline**. Polling
  `/api/scrape-targets` does not use a token.
- `MANAGER_PORT` is `80` here (nginx on the App VM), not the launcher's own `8090`.
- `GRAFANA_ADMIN_PASSWORD` must be Grafana's real admin password. The default
  `admin` / `admin` had been changed at the first login.
- Use forward slashes in paths.

### Step M3. Python venv

From `C:\monitoring`:

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # fastapi, uvicorn, httpx
```

### Step M4. Run setup

From **Administrator PowerShell** in `C:\monitoring`:

```powershell
.venv\Scripts\python scripts\setup.py monitoring
```

It does the following, in order:

| # | Action | Result |
|---|---|---|
| 1 | Renders `infra\prometheus.yml` | `runtime\prometheus.yml` and an empty `runtime\prometheus-app-targets.json` |
| 2 | Renders `infra\grafana-datasource.yaml` | `<GRAFANA_HOME>\conf\provisioning\datasources\obs-prometheus.yaml` (data source `Workspace Prometheus` → `http://127.0.0.1:9090`) |
| 3 | Renders `infra\grafana-custom.ini` | `<GRAFANA_HOME>\conf\custom.ini` (`http_addr = 0.0.0.0`, port `3000`). The first original is kept as `custom.ini.original` |
| 4 | Installs Prometheus with NSSM | Service `obs-prometheus`, automatic start, listens on `127.0.0.1:9090`, data in `C:\monitoring\prom-data`, retention `30d` |
| 5 | Sets Grafana to automatic and restarts it | Service `Grafana` |
| 6 | Creates a Grafana service account `obs-manager` (Editor) and a token | Saved as `GRAFANA_TOKEN` in `C:\monitoring\.env` |
| 7 | Installs the agent with NSSM | Service `obs-agent`, automatic start, `uvicorn agent.main:app` on `0.0.0.0:9443` |
| 8 | Adds the Windows Firewall rules | See step M6 |

**Known issue:** step 4 can fail with
`obs-prometheus: Unexpected status SERVICE_START_PENDING in response to START control`.
Prometheus is only slow to start: it comes up a few seconds later
(`http://127.0.0.1:9090/-/ready` returns `Prometheus Server is Ready.`).
The script stops at that point, so steps 5-8 must still be run. Running the whole
script again is safe, but it reinstalls Prometheus and can hit the same error. This happened on the first run here, and
steps 5-8 were run separately afterwards.

The App VM uses its **own** Grafana token (service account `app-launcher`, App VM
step 10). The `obs-manager` token in `C:\monitoring\.env` is not used by the
agent. Either token works for the launcher.

### Step M5. Azure NSG rules on the Monitoring VM

**Monitoring VM → Networking → Create port rule → Inbound port rule**

**Rule 1: agent `9443` from the App VM.** The App Launcher uses it to read service state and start/stop Prometheus and Grafana.

| Field | Value |
|---|---|
| Source | IP Addresses |
| Source IP addresses/CIDR ranges | `10.0.2.4/32` |
| Source port ranges | `*` |
| Destination | IP Addresses |
| Destination IP addresses/CIDR ranges | `10.0.3.4/32` |
| Service | Custom |
| Destination port ranges | `9443` |
| Protocol | TCP |
| Action | Allow |
| Priority | `300` |
| Name | `Allow-Agent-9443-From-AppVM` |

**Rule 2: Grafana `3000` from the App VM.** The App Launcher uses it to push dashboards through the Grafana API.

| Field | Value |
|---|---|
| Source | IP Addresses |
| Source IP addresses/CIDR ranges | `10.0.2.4/32` |
| Source port ranges | `*` |
| Destination | IP Addresses |
| Destination IP addresses/CIDR ranges | `10.0.3.4/32` |
| Service | Custom |
| Destination port ranges | `3000` |
| Protocol | TCP |
| Action | Allow |
| Priority | `310` |
| Name | `Allow-Grafana-3000-From-AppVM` |

**Rule 3 (optional): deny everyone else.** Azure's `AllowVnetInBound` rule would otherwise let every VM in the virtual network reach these ports.

| Field | Value |
|---|---|
| Source | Any |
| Source port ranges | `*` |
| Destination | Any |
| Service | Custom |
| Destination port ranges | `9443,3000` (only `9443` if users open Grafana in a browser from other machines) |
| Protocol | TCP |
| Action | **Deny** |
| Priority | `400` |
| Name | `Deny-Agent-Grafana-Others` |

Same rules with the Azure CLI (`<RG>` = resource group, `<NSG>` = the Monitoring VM's NSG):

```bash
az network nsg rule create -g <RG> --nsg-name <NSG> -n Allow-Agent-9443-From-AppVM --priority 300 --direction Inbound --access Allow --protocol Tcp --source-address-prefixes 10.0.2.4/32 --source-port-ranges '*' --destination-address-prefixes 10.0.3.4/32 --destination-port-ranges 9443
az network nsg rule create -g <RG> --nsg-name <NSG> -n Allow-Grafana-3000-From-AppVM --priority 310 --direction Inbound --access Allow --protocol Tcp --source-address-prefixes 10.0.2.4/32 --source-port-ranges '*' --destination-address-prefixes 10.0.3.4/32 --destination-port-ranges 3000
az network nsg rule create -g <RG> --nsg-name <NSG> -n Deny-Agent-Grafana-Others --priority 400 --direction Inbound --access Deny --protocol Tcp --source-address-prefixes '*' --source-port-ranges '*' --destination-address-prefixes '*' --destination-port-ranges 9443 3000
```

No rule for Prometheus `9090`: it listens on `127.0.0.1` only and must not be
exposed. Outbound traffic from the Monitoring VM (to `8090` and `8001-8025` on the
App VM) is allowed by Azure by default.

### Step M6. Windows Firewall rules (added by setup)

| Name | Direction | Protocol | Local port | Remote IP | Profile |
|---|---|---|---|---|---|
| `obs-agent` | Inbound | TCP | `9443` | `10.0.2.4` | Any |
| `obs-grafana` | Inbound | TCP | `3000` | Any | Any |

`obs-grafana` allows any source, so the Azure NSG (step M5) is what limits
Grafana. To add the rules by hand, from Administrator PowerShell:

```powershell
netsh advfirewall firewall add rule name="obs-agent" dir=in action=allow protocol=TCP localport=9443 remoteip=10.0.2.4
netsh advfirewall firewall add rule name="obs-grafana" dir=in action=allow protocol=TCP localport=3000 remoteip=any
```

### Step M7. Check

```powershell
Get-Service Grafana,obs-prometheus,obs-agent | Select Name,Status,StartType
Get-NetTCPConnection -State Listen -LocalPort 9443,3000,9090 | Select LocalAddress,LocalPort
Invoke-WebRequest http://127.0.0.1:9090/-/ready -UseBasicParsing
Get-Content C:\monitoring\runtime\prometheus-app-targets.json
(Invoke-RestMethod http://127.0.0.1:9090/api/v1/targets).data.activeTargets |
  Select @{n='job';e={$_.labels.job}},scrapeUrl,health,lastError
```

Expected:

| Check | Result |
|---|---|
| Services | `Grafana`, `obs-prometheus`, `obs-agent`: **Running**, **Automatic** |
| Listening | `0.0.0.0:9443`, `:::3000`, `127.0.0.1:9090` |
| `runtime\obs-agent.log` | `GET /services ... 200 OK` from `10.0.2.4` (the launcher polling) |
| `prometheus-app-targets.json` | `10.0.2.4:8001`, `:8002`, `:8003`, refreshed every 15 s |
| Prometheus targets | `up` for each **running** app, `down` for stopped apps |

Reachability test from the Monitoring VM to the App VM:

```powershell
Test-NetConnection 10.0.2.4 -Port 8090    # launcher, must be True
Test-NetConnection 10.0.2.4 -Port 8003    # an app backend, True only while the app runs
```

### Monitoring VM files and logs

| Path | What |
|---|---|
| `C:\monitoring\.env` | Settings and tokens (secret) |
| `C:\monitoring\runtime\prometheus.yml` | Rendered Prometheus config (job `applications`, `file_sd`, refresh 5 s) |
| `C:\monitoring\runtime\prometheus-app-targets.json` | Targets written by the agent |
| `C:\monitoring\runtime\logs\obs-agent.log` | Agent log |
| `C:\monitoring\runtime\logs\obs-prometheus.log` | Prometheus log |
| `C:\monitoring\prom-data` | Prometheus data (30 days) |

To remove the `obs-agent` and `obs-prometheus` services:
`.venv\Scripts\python scripts\setup.py remove` (Grafana stays installed).

## Port reference (Monitoring VM)

| Port | What | Reachable from |
|---:|---|---|
| `9443` | Monitoring agent | App VM only (step M5 + M6) |
| `3000` | Grafana | App VM (step M5); add an NSG rule for trusted users to open it in a browser |
| `9090` | Prometheus | This VM only (`127.0.0.1`) |

## Using it

Open `http://40.81.234.106/`:

- **App cards:** Start, Stop, Open, and **Dashboard ↗**. **Refresh** only re-reads
  the status: it does not restart anything. To restart an app, click Stop, then Start.
- **Monitoring section:** agent online/offline, Prometheus and Grafana with Start
  and Stop.

Grafana links point to `http://10.0.3.4:3000`, so they open only from inside the
Azure network (for example a browser on this VM).

The buttons have no login. Anyone who can open the launcher can use them.

## Adding a new app

| # | What | Needed? |
|---|---|---|
| 1 | App folder `apps\<app>\`: backend with `/metrics` listening on `0.0.0.0`, frontend with `base` `/<app>/` and the `/api` proxy, `npm run build` | Yes |
| 2 | Entry in `config.json` → `"applications"`, backend port in `8001-8025`, frontend port in `8501-8525` | Yes |
| 3 | Block in `nginx.conf`, then reload nginx | Yes |
| 4 | `apps\<app>\dashboard.json`, every query with `job="$job"` | Yes, for a dashboard |
| 5 | Launcher UI | No: the card appears automatically |
| 6 | Prometheus, agent, Grafana | No: found within 15 s, dashboard pushed within 10 s |
| 7 | Azure NSG or Windows Firewall | No, while the backend port is in `8001-8025` |

## Troubleshooting

| Symptom | Check |
|---|---|
| **agent: offline** | `10.0.3.4:9443` reachable? Monitoring VM NSG and firewall for `9443` (steps M5, M6); `obs-agent` running; same `AGENT_TOKEN` on both VMs |
| Target **DOWN**, `context deadline exceeded` | App running? Backend on `0.0.0.0` (`Get-NetTCPConnection -LocalPort 80xx` on the App VM)? Steps 6, 8 and 9. Test from the Monitoring VM: `Test-NetConnection 10.0.2.4 -Port 80xx` |
| Prometheus or Grafana **stopped** | On the Monitoring VM: `Get-Service obs-prometheus,Grafana`; logs in `C:\monitoring\runtime\logs` |
| `setup.py` fails with `SERVICE_START_PENDING` | Prometheus is slow to start, not broken. See step M4 |
| `setup.py`: *Grafana rejected GRAFANA_ADMIN_USER / PASSWORD* | Set the real admin password in `C:\monitoring\.env` |
| Grafana **Dashboard not found** | `GRAFANA_TOKEN` set and launcher restarted? Warning shown on the app card |
| Dashboard rejected | Every query in `dashboard.json` must contain `job="$job"` |
| `/<app>/` returns 502 | The app is stopped: start it from the launcher |
| App missing from the launcher | Its block must be inside `"applications"` in `config.json`, and the file must be saved and valid JSON |

Logs: `C:\applauncher\runtime\logs\launcher.log` and `launcher.log.err`. They are
overwritten each time the launcher is started with the commands in this guide.
Monitoring VM logs: `C:\monitoring\runtime\logs\obs-agent.log` and `obs-prometheus.log`.
