# PocketPanel

PocketPanel is a private, self-hosted control panel and web portal designed for
an Android phone running [Termux](https://termux.dev/). It bundles real system
statistics, a themed Pastebin proxy, a file drop for trusted devices, and a
[Glance](https://github.com/glanceapp/glance) information dashboard behind a
Tailscale-only access layer.

The interface uses a classic Windows-era / early-2000s gaming website style:
blue gradient title bars, orange section headers, square bordered panels, and
compact, dense layouts. All pages are lightweight, responsive, and built with
plain HTML, CSS and JavaScript.

## Features

- **Live system stats** — CPU, memory, storage, uptime, device model and local
  network address, polled from `/api/stats` every 10 seconds while visible.
- **Service health checks** — shows whether Pastebin and Glance are responding.
- **Pastebin proxy** — serves MicroBin under `/pastebin/`, injects the shared
  theme, and supports optional paste titles.
- **File hosting** — upload, list, download and delete files under a private
  Tailscale-only endpoint. Uploads are stored on the host device.
- **Glance portal** — reverse-proxies a Glance dashboard at `/glance/` with
  gaming, technology, internet and personal sections.
- **Tailscale-only access** — every route is protected by a source-address
  allowlist for loopback and Tailscale CGNAT clients.
- **Classic retro design** — shared styling across all three applications,
  with locally hosted WebP images and no frontend framework.

## Architecture

```text
Browser (Tailscale device)
        |
        v
PocketPanel (Flask, port 8080)
  |-- /                 dashboard UI and system API
  |-- /pastebin/        reverse proxy -> MicroBin (127.0.0.1:8081)
  |-- /glance/          reverse proxy -> Glance   (127.0.0.1:8082)
  |-- /files/           private file upload/download
  |-- /api/*            stats, health and file APIs
```

MicroBin and Glance bind to loopback only. PocketPanel is the single public
entry point and enforces the Tailscale source allowlist before proxying.

## Requirements

- Python 3.10+ with Flask
- [Termux](https://termux.dev/) on Android (ARM64), or a normal Linux host
- [Tailscale](https://tailscale.com/) on the host and client devices
- [MicroBin](https://github.com/danielszabo99/microbin) for the Pastebin feature
- The vendored Glance ARM64 binary, or a compatible Glance install
- `proot` on Termux if you use the included Glance startup script

The Glance binary in `glance/glance` is the upstream v0.8.8 ARM64 release. On a
non-ARM64 development machine you can replace it with a build for your platform,
or run Glance separately.

## Installation

```sh
git clone https://github.com/VinceSuck/pocketpanel.git
cd pocketpanel

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Set up MicroBin and Glance separately if you want those features. PocketPanel
expects them at:

- MicroBin: `127.0.0.1:8081`
- Glance: `127.0.0.1:8082`

The included `glance/glance.yml` uses environment variables for the Glance host,
port, assets path and weather location. See `scripts/glance-start` for the
expected values.

## Running

```sh
python dashboard.py
```

The dashboard listens on `0.0.0.0:8080` and rejects requests that do not come
from loopback or the Tailscale CGNAT range (`100.64.0.0/10`). Open it from a
Tailscale-connected device:

```text
http://<tailscale-host>:8080
```

Do **not** expose port 8080 to the public internet. PocketPanel is designed to
run only on a private Tailscale network.

## Configuration

| Variable | Purpose | Default |
|---|---|---|
| `POCKETPANEL_FILES_MAX_BYTES` | Maximum file upload size | `536870912` (512 MiB) |
| `GLANCE_HOST` | Glance bind host | `127.0.0.1` |
| `GLANCE_PORT` | Glance port | `8082` |
| `GLANCE_ASSETS_PATH` | Glance custom asset directory | set by `glance-start` |
| `GLANCE_WEATHER_LOCATION` | Weather location for Glance | unset |
| `POCKET_SSH_HOST` | SSH target used by `scripts/deploy` | `pocket` |
| `POCKETPANEL_PUBLIC_HOST` | Host printed by `scripts/startserver` | unset |

Uploaded files are stored in `~/server/files` by default. Paste titles are kept
in `~/server/microbin/data/titles.json`.

## Deploying to a Termux host

The deployment script uses SSH and SCP. Configure an SSH host alias in
`~/.ssh/config` first, then run:

```sh
POCKET_SSH_HOST=your-host ./scripts/deploy
```

The script backs up the current production files, copies the dashboard, scripts,
Glance config/assets and static images, restarts the dashboard and Glance, and
verifies hashes and HTTP endpoints. It does not stop SSH or install packages.

## Project layout

```text
.
├── dashboard.py              # Flask app: dashboard, proxies, APIs, file host
├── requirements.txt          # Python dependencies
├── glance/
│   ├── glance                # vendored Glance ARM64 binary (v0.8.8)
│   ├── glance.yml            # Glance layout and theme config
│   └── assets/
│       └── pocketpanel.css   # supported Glance custom CSS
├── scripts/                  # service and deployment helpers
└── static/
    └── images/               # local WebP images + ASSETS.md attribution
```

## Image credits

Photos under `static/images/` are from Wikimedia Commons and are used under
their respective licenses. See [`static/images/ASSETS.md`](static/images/ASSETS.md)
for source links, authors and license details.

## Security notes

- Access is restricted to loopback and Tailscale CGNAT sources.
- No passwords, API tokens or private keys are stored in this repository.
- File uploads and paste data remain on the host device.
- Keep the service behind Tailscale; do not port-forward it.
- Treat uploaded files as untrusted content and back up important data.

## Links

- GitHub: [VinceSuck](https://github.com/VinceSuck)
- TikTok: [@ihardly_knower](https://www.tiktok.com/@ihardly_knower)
