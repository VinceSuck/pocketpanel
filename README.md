# PocketPanel

PocketPanel is a small personal homepage served from a **Redmi Note 10 5G** running **Termux**. It shows two things only:

1. **Your public GitHub repositories** (`VinceSuck`).
2. **Live stats** from the phone hosting the page (CPU, RAM, storage, battery, temperature, uptime, hostname, Android version, kernel, arch).

The design is a clean, minimalist Apple-inspired look (iOS 6/7 era, 2013–2015): white background, hairline separators, restrained blue accents, simple table rows, usage bars, and careful typography. No glass, no neon, no retro skeuomorphism.

---

## Project layout

```text
.
├── app.py               # Flask backend: static serving + /api/stats, /api/github, /api/health
├── requirements.txt     # only Flask
├── README.md
├── .gitignore
├── static/
│   ├── index.html       # main page (header, intro, GitHub list, device panel)
│   ├── style.css        # Apple-like minimalist styling
│   ├── app.js           # vanilla JS: data fetching, rendering, auto-refresh
│   └── icons/
│       └── favicon.svg
└── scripts/
    ├── startserver      # Termux start script (wake lock, sshd, python app.py)
    ├── serverstop       # stops only PocketPanel (leaves SSH and wake lock)
    └── deploy           # Artix→Redmi deploy helper (backup, copy, restart, verify)
```

---

## Quick start (local, desktop)

```bash
# create a venv and install the single dependency
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# allow all IPs for local testing only
POCKETPANEL_ALLOW_ALL=1 python app.py
```

Open `http://127.0.0.1:8080`.

Without `POCKETPANEL_ALLOW_ALL=1` the app only serves loopback and Tailscale‑routed IPs, so it stays private.

---

## Run on the phone (Redmi / Termux)

1. Copy the project to `~/server` (e.g. via `scp -r` or the `scripts/deploy` from the Artix machine).
2. Install the dependency **once** on the phone:

   ```bash
   cd ~/server
   pip install --user -r requirements.txt
   ```

3. Start:

   ```bash
   cd ~/server
   ./scripts/startserver
   ```

   It sets a wake lock, starts `sshd` if needed, and launches the Flask app with `python app.py`.

4. Stop (only PocketPanel):

   ```bash
   ./scripts/serverstop
   ```

Logs: `~/server/pocketpanel.log`.

### Environment variables (optional)

- `POCKETPANEL_BIND` – bind address (default `0.0.0.0`)
- `POCKETPANEL_PORT` – port (default `8080`)
- `POCKETPANEL_ALLOW_ALL=1` – allow any IP (local testing only)
- `POCKETPANEL_GITHUB_TTL` – GitHub cache TTL in seconds (default `600`)
- `POCKETPANEL_PUBLIC_HOST` – host to print in the start script

---

## API

| Endpoint | Description |
|----------|-------------|
| `/` | index page (static HTML/CSS/JS) |
| `/api/stats` | live phone stats (CPU %, load, RAM, storage, battery, temp, uptime, hostname, Android version, kernel, arch) |
| `/api/github` | public repos for `VinceSuck` (cached, `?refresh=1` to force) |
| `/api/health` | simple health JSON |

All responses are JSON except the static page. Stats/GitHub responses degrade gracefully: missing values are omitted or shown as `N/A` in the UI.

---

## Deploying (Artix → Redmi)

From the project root on your dev machine:

```bash
./scripts/deploy
```

It:

- backs up the current files on the phone (`~/server/backups/pocketpanel-YYYYMMDD-HHMMSS`)
- copies `app.py`, `requirements.txt`, `README.md`, `static/`, `scripts/`
- restarts only PocketPanel (via the phone’s `serverstop` / `startserver`)
- verifies the three API endpoints over localhost on the phone

It does **not** install packages, change networking, or touch SSH/wake lock.

---

## Notes

- Only public repos are fetched; no credentials are used (unauthenticated GitHub API).
- Stats are read from `/proc`, `/sys`, `platform` etc. — no faked data.
- Frontend is plain HTML/CSS/JS; backend is Flask.
- Do not commit secrets, generated files, or `.venv/`.
