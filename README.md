# PocketPanel

PocketPanel is a small, private control center for an Android phone running
[Termux](https://termux.dev/). It serves live system telemetry and a private
file drop for devices on the same [Tailscale](https://tailscale.com/) network,
wrapped in a classic Windows-era / early-2000s web portal.

Version 2 is a complete Rust rewrite of the original Flask dashboard. Pastebin
(MicroBin), Glance and Immich are not part of the stack: the only extra service
is file hosting, which runs inside the same binary.

- **Rust service** — `axum` + `tokio`, one static ARM64 binary (~900 KB)
- **No database, no Docker, no Node** — reads `/proc`, `statvfs` and `sysinfo`
- **Retro portal design** — 960px framed portal with an orange masthead, blue
  Windows-style title bars and nav, orange section headers, boxy sidebar panels,
  88×31 badges and a live fastfetch terminal panel; stacks cleanly on phones.
- **Tailscale-only** — loopback and CGNAT/ULA source allowlist enforced in code

## Features

- **Live host stats** — load average, memory, storage, uptime, CPU cores and
  frequency, temperature, device model, Android version and Tailscale address,
  refreshed every 10 seconds while the tab is visible.
- **Fastfetch panel** — runs the phone's own `fastfetch --pipe` and renders its
  rows (OS, kernel, display, CPU, GPU, swap, disks, IPs, battery, locale) with a
  30-second cache, so the site mirrors the terminal output without the load.
- **File hosting** — upload, list, download and delete files from any device on
  the tailnet. Files are stored on the host, collisions get a numeric suffix
  (`name-1.ext`), and the default limit is 512 MiB.
- **Classic portal design** — blue gradient title bars, orange section headers,
  square bordered panels, Tahoma/Verdana/Georgia typography and underlined
  links.
- **Honest metrics on Android** — where Android 14 blocks `/proc/stat`, the API
  returns `cpu_percent: null` instead of inventing a number, and the UI shows
  kernel load average instead of fake CPU usage.

## Architecture

```text
Browser (Tailscale device)
        |
        v
PocketPanel (Rust/axum, 0.0.0.0:8080)
  |-- /                    dashboard UI
  |-- /assets/*            embedded CSS/JS
  |-- /static/images/*     local WebP photos
  |-- /api/stats           JSON telemetry
  |-- /api/health          service health
  `-- /api/files, /files/download/*, /api/files/upload, /api/files/delete
```

File hosting runs in-process; there is no separate server to supervise.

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
./target/release/pocketpanel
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
| `POCKETPANEL_PORT` | Listen port | `8080` |
| `POCKETPANEL_BIND` | Listen address | `0.0.0.0` |
| `POCKETPANEL_STATIC_DIR` | Directory containing `images/` | `static` |
| `POCKETPANEL_FILES_DIR` | Upload directory | `~/server/files` |
| `POCKETPANEL_FILES_MAX_BYTES` | Maximum upload size | `536870912` (512 MiB) |
| `POCKETPANEL_ALLOW_ALL` | `1` disables the allowlist (local testing only) | `0` |
| `POCKET_SSH_HOST` | SSH target used by `scripts/deploy` | `pocket` |

## API

| Endpoint | Description |
|---|---|
| `GET /api/stats` | Host telemetry as JSON |
| `GET /api/health` | Service status, version and process uptime |
| `GET /api/files` | `{ok, files: [{name, size, mtime, url}], max_bytes}` |
| `POST /api/files/upload` | Multipart upload, field name `file` |
| `GET /files/download/<name>` | Download a stored file |
| `POST /api/files/delete` | JSON body `{"name": "file.txt"}` |

`cpu_percent` is `null` on Android hosts where `/proc/stat` is restricted.
`fastfetch` is a list of plain-text rows captured from the host's own
`fastfetch --pipe`; the list is empty and the UI falls back to `stats` fields
when fastfetch is not installed.

## Deploying to a Termux host

The deploy script cross-compiles the static binary, backs up the current
production files, stops the old service, swaps the binary, starts it, verifies
hashes and runs HTTP/remote smoke tests, including a file upload round trip.

```sh
POCKET_SSH_HOST=your-host ./scripts/deploy
```

It assumes an SSH host alias in `~/.ssh/config`. It does not stop SSH or install
packages.

## Project layout

```text
.
├── Cargo.toml
├── src/
│   ├── main.rs        # router, allowlist, static assets, APIs
│   ├── stats.rs       # /proc, statvfs, sysinfo, getprop, route lookup
│   └── files.rs       # upload/list/download/delete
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
- Uploaded files are served as attachments, never rendered inline.
- Keep the service behind Tailscale; do not port-forward it.
- Treat uploaded files as untrusted and back up anything important.

## Links

- GitHub: [VinceSuck](https://github.com/VinceSuck)
- TikTok: [@ihardly_knower](https://www.tiktok.com/@ihardly_knower)
