import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")

GITHUB_USER = "VinceSuck"
GITHUB_API = f"https://api.github.com/users/{GITHUB_USER}/repos?per_page=100&sort=updated&type=owner"
GITHUB_CACHE_TTL = int(os.environ.get("POCKETPANEL_GITHUB_TTL", "600"))
STATS_CACHE_TTL = float(os.environ.get("POCKETPANEL_STATS_TTL", "2"))
ALLOW_ALL = os.environ.get("POCKETPANEL_ALLOW_ALL") == "1"

_cache = {"github": {"ts": 0.0, "data": None, "error": None}}
_cache_lock = threading.Lock()
_cpu_lock = threading.Lock()
_cpu_prev = {"total": None, "idle": None, "ts": 0.0}


def _log(msg):
    print(f"[pocketpanel] {msg}", flush=True)


# --- access control ---------------------------------------------------------

def _ip_allowed(ip):
    if ALLOW_ALL:
        return True
    if not ip:
        return False
    # IPv4-mapped IPv6
    if ip.startswith("::ffff:"):
        ip = ip.split("::ffff:", 1)[1]
    if ip == "127.0.0.1" or ip == "::1":
        return True
    # Tailscale CGNAT 100.64.0.0/10
    parts = ip.split(".")
    if len(parts) == 4:
        try:
            a, b = int(parts[0]), int(parts[1])
            if a == 100 and 64 <= b <= 127:
                return True
        except ValueError:
            pass
    # Tailscale ULA fd7a:115c:a1e0::/48
    low = ip.lower()
    if low.startswith("fd7a:115c:a1e0:"):
        return True
    return False


@app.before_request
def _gate():
    # Allow static files and index only from tailnet/loopback too.
    remote = request.headers.get("X-Forwarded-For", request.remote_addr or "")
    remote = remote.split(",")[0].strip()
    if not _ip_allowed(remote):
        return jsonify({"ok": False, "error": "forbidden"}), 403


# --- system stats -----------------------------------------------------------

def _read_first(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return None


def _read_int(path):
    text = _read_first(path)
    if text is None:
        return None
    try:
        return int(float(text.strip()))
    except Exception:
        return None


def _getprop(key):
    for cmd in (["getprop", key], ["/system/bin/getprop", key]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=1.5)
            if out.returncode == 0:
                value = out.stdout.strip()
                if value:
                    return value
        except Exception:
            continue
    return None


def _hostname():
    name = socket.gethostname()
    if name and name not in ("localhost", "(none)"):
        return name
    host = _read_first("/proc/sys/kernel/hostname")
    if host:
        return host
    prop = _getprop("net.hostname")
    return prop or "unknown"


def _android_version():
    ver = _getprop("ro.build.version.release")
    sdk = _getprop("ro.build.version.sdk")
    if ver and sdk:
        return f"Android {ver} (SDK {sdk})"
    if ver:
        return f"Android {ver}"
    return None


def _device_model():
    model = _getprop("ro.product.model")
    brand = _getprop("ro.product.brand")
    if model and brand and brand.lower() not in model.lower():
        return f"{brand} {model}"
    return model or None


def _kernel_version():
    try:
        return platform.release() or None
    except Exception:
        return None


def _arch():
    try:
        return platform.machine() or None
    except Exception:
        return None


def _uptime_seconds():
    text = _read_first("/proc/uptime")
    if text:
        try:
            return float(text.split()[0])
        except Exception:
            pass
    # fallback: clock boottime via /proc/stat btime not enough; use sysinfo-like
    try:
        with open("/proc/stat", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("btime "):
                    btime = int(line.split()[1])
                    return max(0.0, time.time() - btime)
    except Exception:
        pass
    return None


def _memory():
    info = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if not parts:
                    continue
                try:
                    # values are kB
                    info[key] = int(parts[0]) * 1024
                except ValueError:
                    continue
    except Exception:
        return None
    total = info.get("MemTotal")
    if not total:
        return None
    available = info.get("MemAvailable")
    if available is None:
        # rough fallback
        free = info.get("MemFree", 0)
        buffers = info.get("Buffers", 0)
        cached = info.get("Cached", 0)
        available = free + buffers + cached
    used = max(0, total - available)
    percent = round((used / total) * 100, 1) if total else None
    return {
        "total_bytes": total,
        "used_bytes": used,
        "available_bytes": available,
        "percent": percent,
    }


def _storage():
    path = os.environ.get("HOME", str(BASE_DIR))
    try:
        usage = shutil.disk_usage(path)
        total = usage.total
        used = usage.used
        free = usage.free
        percent = round((used / total) * 100, 1) if total else None
        return {
            "path": path,
            "total_bytes": total,
            "used_bytes": used,
            "available_bytes": free,
            "percent": percent,
        }
    except Exception:
        return None


def _cpu_usage():
    # Try /proc/stat delta. Android may block this.
    try:
        with open("/proc/stat", "r", encoding="utf-8", errors="ignore") as f:
            first = f.readline()
    except Exception:
        return {"percent": None, "source": "unavailable"}
    if not first.startswith("cpu "):
        return {"percent": None, "source": "unavailable"}
    parts = first.split()[1:]
    try:
        values = [int(x) for x in parts]
    except Exception:
        return {"percent": None, "source": "unavailable"}
    if len(values) < 4:
        return {"percent": None, "source": "unavailable"}
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values)
    now = time.time()
    with _cpu_lock:
        prev_total = _cpu_prev["total"]
        prev_idle = _cpu_prev["idle"]
        prev_ts = _cpu_prev["ts"]
        _cpu_prev["total"] = total
        _cpu_prev["idle"] = idle
        _cpu_prev["ts"] = now
        if prev_total is None or total <= prev_total or now - prev_ts > 120:
            # Prime the sample; compute since boot as a reasonable first value.
            busy = total - idle
            percent = round((busy / total) * 100, 1) if total else None
            return {"percent": percent, "source": "proc_stat_boot"}
        dt_total = total - prev_total
        dt_idle = idle - prev_idle
        busy = dt_total - dt_idle
        percent = round((busy / dt_total) * 100, 1) if dt_total else None
        percent = max(0.0, min(100.0, percent)) if percent is not None else None
        return {"percent": percent, "source": "proc_stat"}


def _cpu_count():
    try:
        count = os.cpu_count()
        if count:
            return count
    except Exception:
        pass
    return None


def _load_average():
    try:
        one, five, fifteen = os.getloadavg()
        return {"1m": round(one, 2), "5m": round(five, 2), "15m": round(fifteen, 2)}
    except Exception:
        return None


def _battery():
    # Termux: /sys/class/power_supply/battery/capacity
    for base in ("/sys/class/power_supply/battery", "/sys/class/power_supply/BAT0"):
        cap = _read_int(os.path.join(base, "capacity"))
        if cap is not None and 0 <= cap <= 100:
            status = _read_first(os.path.join(base, "status"))
            return {"percent": cap, "status": status}
    # Termux:API may not be installed; avoid calling it.
    return None


def _temperature():
    # Try thermal zones
    best = None
    try:
        thermal = Path("/sys/class/thermal")
        if thermal.is_dir():
            for zone in sorted(thermal.glob("thermal_zone*")):
                t = _read_int(zone / "temp")
                if t is None:
                    continue
                # usually millidegrees C
                c = t / 1000.0 if t > 1000 else float(t)
                if c <= 0 or c > 120:
                    continue
                name = _read_first(zone / "type") or zone.name
                # prefer battery/cpu/skin-ish labels
                score = 1
                lname = name.lower()
                if any(k in lname for k in ("cpu", "soc", "tsens", "cluster")):
                    score = 3
                elif any(k in lname for k in ("battery", "skin", "case")):
                    score = 2
                item = {"celsius": round(c, 1), "label": name, "score": score}
                if best is None or item["score"] > best["score"]:
                    best = item
    except Exception:
        pass
    if best:
        return {"celsius": best["celsius"], "label": best["label"]}
    return None


def collect_stats():
    mem = _memory()
    disk = _storage()
    cpu = _cpu_usage()
    battery = _battery()
    temp = _temperature()
    uptime = _uptime_seconds()
    load = _load_average()

    return {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "hostname": _hostname(),
        "device_model": _device_model(),
        "android_version": _android_version(),
        "kernel": _kernel_version(),
        "arch": _arch(),
        "uptime_seconds": round(uptime, 1) if uptime is not None else None,
        "cpu": {
            "percent": cpu.get("percent"),
            "source": cpu.get("source"),
            "cores": _cpu_count(),
            "load": load,
        },
        "memory": mem,
        "storage": disk,
        "battery": battery,
        "temperature": temp,
    }


# --- GitHub -----------------------------------------------------------------

def _github_fetch():
    req = urllib.request.Request(
        GITHUB_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "PocketPanel/3.0 (+https://github.com/VinceSuck/pocketpanel)",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="ignore")[:200]
        except Exception:
            pass
        raise RuntimeError(f"GitHub API HTTP {e.code}{': ' + body if body else ''}")
    except Exception as e:
        raise RuntimeError(f"GitHub API request failed: {e}")

    if not isinstance(data, list):
        raise RuntimeError("Unexpected GitHub API response")

    repos = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("private"):
            continue
        repos.append({
            "name": item.get("name"),
            "full_name": item.get("full_name"),
            "description": item.get("description"),
            "html_url": item.get("html_url"),
            "homepage": item.get("homepage") or None,
            "language": item.get("language"),
            "stars": item.get("stargazers_count", 0),
            "forks": item.get("forks_count", 0),
            "archived": bool(item.get("archived")),
            "fork": bool(item.get("fork")),
            "updated_at": item.get("updated_at"),
            "pushed_at": item.get("pushed_at"),
            "topics": item.get("topics") or [],
            "size": item.get("size"),
        })

    # default: recently updated
    repos.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return repos


def get_github_repos(force=False):
    now = time.time()
    with _cache_lock:
        cached = _cache["github"]
        if not force and cached["data"] is not None and now - cached["ts"] < GITHUB_CACHE_TTL:
            return {
                "ok": True,
                "repos": cached["data"],
                "cached": True,
                "cache_age_seconds": int(now - cached["ts"]),
                "error": None,
            }
    try:
        repos = _github_fetch()
    except Exception as e:
        with _cache_lock:
            cached = _cache["github"]
            if cached["data"] is not None:
                # stale-while-error
                return {
                    "ok": True,
                    "repos": cached["data"],
                    "cached": True,
                    "stale": True,
                    "cache_age_seconds": int(now - cached["ts"]),
                    "error": str(e),
                }
            cached["error"] = str(e)
        return {
            "ok": False,
            "repos": [],
            "cached": False,
            "error": str(e),
        }

    with _cache_lock:
        _cache["github"] = {"ts": now, "data": repos, "error": None}
    return {
        "ok": True,
        "repos": repos,
        "cached": False,
        "cache_age_seconds": 0,
        "error": None,
    }


# --- routes -----------------------------------------------------------------

@app.after_request
def _headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "style-src 'self'; "
        "script-src 'self'; "
        "img-src 'self' data: https://avatars.githubusercontent.com; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    return resp


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/stats")
def api_stats():
    return jsonify(collect_stats())


@app.route("/api/github")
def api_github():
    force = request.args.get("refresh") == "1"
    payload = get_github_repos(force=force)
    payload["user"] = GITHUB_USER
    payload["profile_url"] = f"https://github.com/{GITHUB_USER}"
    payload["generated_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    status = 200 if payload["ok"] else 502
    return jsonify(payload), status


@app.route("/api/health")
def api_health():
    return jsonify({"ok": True, "service": "pocketpanel", "version": "3.0.0"})


@app.errorhandler(404)
def _not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "not found"}), 404
    return send_from_directory(app.static_folder, "index.html")


@app.errorhandler(403)
def _forbidden(_e):
    return jsonify({"ok": False, "error": "forbidden"}), 403


if __name__ == "__main__":
    port = int(os.environ.get("POCKETPANEL_PORT", "8080"))
    host = os.environ.get("POCKETPANEL_BIND", "0.0.0.0")
    debug = os.environ.get("POCKETPANEL_DEBUG") == "1"
    _log(f"starting on {host}:{port} (allow_all={ALLOW_ALL})")
    # prime CPU sample
    try:
        _cpu_usage()
    except Exception:
        pass
    app.run(host=host, port=port, debug=debug, threaded=True)
