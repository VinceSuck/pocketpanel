# PocketPanel

PocketPanel is a small, private dashboard for an Android phone running
[Termux](https://termux.dev/). It shows real system telemetry from the host,
links to an [Immich](https://immich.app/) media server, and stays reachable only
over [Tailscale](https://tailscale.com/).

Version 2 is a complete Rust rewrite of the original Flask dashboard. The
Pastebin (MicroBin), Glance and file-hosting features have been removed;
Immich replaces them. The UI is mobile-first: a single-column stack on phones,
two columns on desktop, 44 px touch targets, no horizontal scrolling, and no
frontend framework.

- **Rust service** — `axum` + `tokio`, one static ARM64 binary (~900 KB)
- **No database, no Docker, no Node** — reads `/proc`, `statvfs` and `sysinfo`
- **Mobile-first UI** — embedded HTML/CSS/JS, no build step, no tracking
- **Tailscale-only** — loopback and CGNAT/ULA source allowlist enforced in code

## Features

- **Live host stats** — load average, memory, storage, uptime, CPU cores and
  frequency, temperature, device model, Android version and Tailscale address,
  refreshed every 10 seconds while the tab is visible.
- **Immich service card** — real health probe against `IMMICH_URL` with latency,
  plus links in the nav, hero, service card and quick links.
- **Responsive layout** — phone-first CSS, safe-area insets, sticky header,
  horizontally scrollable nav, lazy-loaded gallery images.
- **Honest metrics on Android** — where Android 14 blocks `/proc/stat`, the API
  returns `cpu_percent: null` instead of inventing a number, and the UI shows
  load average (which the kernel does expose) instead of fake CPU usage.
- **Retro Windows-era visual identity** — blue gradient title bars, orange
  headers, square bordered panels, Tahoma/Verdana/Georgia typography.

## Architecture

```text
Browser (Tailscale device)
        |
        v
PocketPanel (Rust/axum, 0.0.0.0:8080)
  |-- /                 embedded dashboard UI
  |-- /assets/*         embedded CSS/JS
  |-- /static/images/*  local WebP photos
  |-- /api/stats        JSON telemetry
  |-- /api/health       service health
  `-- /api/immich/status  Immich ping (link only, no proxying)
```

Immich runs on its own machine and keeps its own hostname. PocketPanel does not
proxy it: Immich is designed to be served at the root of a host, and sub-path
proxying breaks uploads and websockets. Tailscale provides transport encryption,
so the probe and links use plain `http://`.

## Requirements

To run:

- Linux, or Android with Termux (ARM64)
- Tailscale on the host and on client devices

To build:

- Rust 1.75+ (stable)
- `rustup target add aarch64-unknown-linux-musl` for phone builds

The release binary is statically linked against musl, so it runs on Termux
without extra libraries.

## Installation

```sh
git clone https://github.com/VinceSuck/pocketpanel.git
cd pocketpanel
cargo build --release
```

For the phone:

```sh
rustup target add aarch64-unknown-linux-musl
LLD="$(rustc --print sysroot)/lib/rustlib/x86_64-unknown-linux-gnu/bin/rust-lld"
CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER="$LLD" \
  cargo build --release --target aarch64-unknown-linux-musl
```

`rust-lld` ships with the Rust toolchain, so no cross-compiler or Docker is
needed.

## Running

```sh
IMMICH_URL=http://100.64.0.10:2283 ./target/release/pocketpanel
```

The service listens on `0.0.0.0:8080` and rejects any request whose source
address is not loopback, `100.64.0.0/10` or the Tailscale ULA prefix
`fd7a:115c:a1e0::/48`.

```text
http://<tailscale-host>:8080
```

Do **not** publish port 8080 to the internet.

## Configuration

Set environment variables directly, or put `KEY=VALUE` lines in
`~/server/pocketpanel.env`, which the binary loads at startup without
overwriting existing variables.

| Variable | Purpose | Default |
|---|---|---|
| `IMMICH_URL` | Base URL of the Immich server, e.g. `http://100.64.0.10:2283` | unset |
| `POCKETPANEL_PORT` | Listen port | `8080` |
| `POCKETPANEL_BIND` | Listen address | `0.0.0.0` |
| `POCKETPANEL_STATIC_DIR` | Directory containing `images/` | `static` |
| `POCKETPANEL_ALLOW_ALL` | `1` disables the allowlist (local testing only) | `0` |
| `POCKET_SSH_HOST` | SSH target used by `scripts/deploy` | `pocket` |

The Immich probe supports `http://` only. HTTPS would require a separate
reverse proxy; Tailscale already encrypts traffic in transit.

## API

| Endpoint | Description |
|---|---|
| `GET /api/stats` | Host telemetry as JSON |
| `GET /api/health` | Service status, version and process uptime |
| `GET /api/immich/status` | `configured`, `online`, `status`, `url`, `latency_ms` |

`cpu_percent` is `null` on Android hosts where `/proc/stat` is restricted.

## Deploying to a Termux host

The deploy script cross-compiles the static binary, backs up the current
production files, stops the old services, swaps the binary, starts it, verifies
hashes and runs HTTP/remote smoke tests.

```sh
POCKET_SSH_HOST=your-host ./scripts/deploy
```

It assumes an SSH host alias in `~/.ssh/config`. It does not stop SSH or install
packages. Existing Pastebin/Glance data directories are **not** deleted by the
deploy; they are simply no longer started.

## Project layout

```text
.
├── Cargo.toml
├── src/
│   ├── main.rs        # router, allowlist, static assets, APIs
│   ├── stats.rs       # /proc, statvfs, sysinfo, getprop, route lookup
│   └── immich.rs      # TCP health probe
├── assets/            # embedded index.html, app.css, app.js
├── scripts/           # deploy and Termux service helpers
└── static/images/     # local WebP photos + ASSETS.md attribution
```

## Image credits

Photos under `static/images/` are from Wikimedia Commons and are used under
their respective licenses. See [`static/images/ASSETS.md`](static/images/ASSETS.md)
for source links, authors and license details.

## Security notes

- Access is restricted to loopback and Tailscale sources in application code.
- No secrets, tokens or private keys are stored in this repository.
- Immich credentials stay in Immich; PocketPanel only pings its public endpoint.
- Keep the service behind Tailscale; do not port-forward it.

## Links

- GitHub: [VinceSuck](https://github.com/VinceSuck)
- TikTok: [@ihardly_knower](https://www.tiktok.com/@ihardly_knower)
