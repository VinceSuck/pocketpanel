from flask import Flask, Response, jsonify, request
import html
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import parse_qsl, urlencode, quote
from werkzeug.utils import secure_filename

app = Flask(__name__, static_folder="static", static_url_path="/static")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_warned = set()
_warned_lock = threading.Lock()

HOME_DIR = os.path.expanduser("~")
FILES_DIR = os.path.join(HOME_DIR, "server", "files")
FILES_MAX_BYTES = int(os.environ.get("POCKETPANEL_FILES_MAX_BYTES", str(512 * 1024 * 1024)))

_cache_lock = threading.Lock()
_cache = {}


def warn_once(key, message):
    """Log a recurring, expected failure only once."""
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    app.logger.warning(message)


def _cached(key, ttl, producer):
    """Reuse an expensive system reading for a short time."""
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is not None and now - entry[0] < ttl:
            return entry[1]

    value = producer()

    with _cache_lock:
        _cache[key] = (time.monotonic(), value)
    return value


# ---------------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------------

# Tailscale assigns IPv4 addresses from the CGNAT range 100.64.0.0/10.
TAILSCALE_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def _client_is_allowed(remote_addr):
    """Allow only loopback and Tailscale CGNAT clients."""
    if not remote_addr:
        return False

    try:
        address = ipaddress.ip_address(remote_addr.split("%", 1)[0])
    except ValueError:
        return False

    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped

    if address.is_loopback:
        return True

    return address.version == 4 and address in TAILSCALE_NETWORK


@app.before_request
def restrict_to_tailscale():
    if _client_is_allowed(request.remote_addr):
        return None

    warn_once(
        f"blocked-{request.remote_addr}",
        f"Blocked non-Tailscale request from {request.remote_addr} to {request.path}",
    )
    return "Forbidden: PocketPanel is accessible only over Tailscale.\n", 403


@app.after_request
def disable_html_cache(response):
    """Prevent a stale dashboard or Pastebin page from flashing on reload."""
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store"
    elif request.path.startswith("/static/images/"):
        response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@app.route("/static/images/<path:filename>")
def static_images(filename):
    return app.send_static_file(f"images/{filename}")


# ---------------------------------------------------------------------------
# MicroBin reverse proxy
# ---------------------------------------------------------------------------

# MicroBin listens on loopback only. PocketPanel exposes it under /pastebin/
# so the Tailscale source-IP allowlist above also protects the pastebin.
MICROBIN_HOST = "127.0.0.1"
MICROBIN_PORT = 8081
MICROBIN_PREFIX = "/pastebin"
MICROBIN_TIMEOUT = 30

# Glance is a separate Go binary listening on loopback only. PocketPanel
# exposes it under /glance/ so the Tailscale allowlist protects it as well.
GLANCE_HOST = "127.0.0.1"
GLANCE_PORT = 8082
GLANCE_PREFIX = "/glance"
GLANCE_TIMEOUT = 15

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


_UNAVAILABLE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px;background:#E8EEF5;font-family:Tahoma,Verdana,Arial,sans-serif;color:#10243D}
.box{width:min(520px,100%);border:1px solid #001B40;background:#F5F7FA;box-shadow:2px 2px 0 rgba(0,27,64,.15)}
.titlebar{display:flex;align-items:center;justify-content:space-between;padding:4px 6px;background:linear-gradient(180deg,#3D90E8,#0645A8 55%,#04367F);color:#fff;font:700 12px/1.2 Tahoma,Verdana,sans-serif;border-bottom:1px solid #002B66}
.controls span{display:inline-grid;place-items:center;width:16px;height:16px;margin-left:2px;background:linear-gradient(180deg,#F5FAFF,#C2D8EE);border:1px solid #DCE9F8;color:#001B40;font-size:10px}
.body{padding:16px}
.kicker{font:700 11px/1.2 Tahoma,Verdana,sans-serif;text-transform:uppercase;letter-spacing:.5px;color:#D96B00;margin-bottom:8px}
h1{margin:0 0 10px;font:700 24px/1.1 Georgia,'Times New Roman',serif;color:#0645A8}
p{margin:0 0 14px;font-size:13px;line-height:1.5;color:#35506F}
code{font-family:'Courier New',monospace;background:#fff;border:1px solid #B9CEE3;padding:1px 4px}
a.btn{display:inline-block;padding:5px 12px;font:700 12px/1.2 Tahoma,Verdana,sans-serif;color:#fff;text-decoration:none;background:linear-gradient(180deg,#4E93E3,#1763C5 45%,#0645A8);border:1px solid #001B40;box-shadow:inset 1px 1px 0 rgba(255,255,255,.35)}
a.btn:hover{background:linear-gradient(180deg,#FFB347,#F28A00 50%,#D96B00)}
</style>
</head>
<body>
<div class="box">
<div class="titlebar"><span>__TITLE__</span><span class="controls"><span>_</span><span>□</span><span>×</span></span></div>
<div class="body">
<div class="kicker">__KICKER__</div>
<h1>__HEADING__</h1>
<p>__MESSAGE__</p>
<a class="btn" href="__HREF__">__LABEL__</a>
</div>
</div>
</body>
</html>
"""


def _unavailable_page(title, kicker, heading, message, href, label):
    body = (
        _UNAVAILABLE_TEMPLATE.replace("__TITLE__", title)
        .replace("__KICKER__", kicker)
        .replace("__HEADING__", heading)
        .replace("__MESSAGE__", message)
        .replace("__HREF__", href)
        .replace("__LABEL__", label)
    )
    return Response(body, status=502, content_type="text/html; charset=utf-8")


def _microbin_unavailable():
    return _unavailable_page(
        "MicroBin unavailable",
        "PocketPanel // Pastebin",
        "Signal Lost",
        "The Pastebin service is not responding. Start it on the phone with "
        "<code>microbin-start</code>, then try again.",
        "/pastebin/",
        "Retry Uplink",
    )


def _glance_unavailable():
    return _unavailable_page(
        "Glance unavailable",
        "PocketPanel // Glance",
        "Feed Offline",
        "Glance is not responding. Start it on the phone with "
        "<code>glance-start</code>, then try again.",
        "/glance/",
        "Retry Uplink",
    )


# Windows-era theme injected into MicroBin HTML by the proxy.
# Server-side injection avoids a flash of MicroBin default styling.
PASTEBIN_THEME_CSS = """
:root {
    --win-bg:#E8EEF5;
    --win-panel:#F5F7FA;
    --win-panel-alt:#DDE7F3;
    --win-text:#10243D;
    --win-muted:#35506F;
    --win-blue:#0645A8;
    --win-blue-dark:#001B40;
    --win-blue-bright:#1763C5;
    --win-orange:#F28A00;
    --win-orange-dark:#D96B00;
    --win-border:#4A78B8;
    --win-border-dark:#001B40;
    --win-link:#0645A8;
    --win-visited:#5A2CA0;
    --win-shadow:#8CA9C8;
}
html { background: var(--win-bg) !important; }
body {
    background: var(--win-bg) !important;
    background-image: linear-gradient(180deg, #f7fbff 0%, var(--win-bg) 180px) !important;
    color: var(--win-text) !important;
    font-family: Tahoma, Verdana, Arial, "MS Sans Serif", sans-serif !important;
    font-size: 13px !important;
    line-height: 1.4 !important;
    max-width: 1120px !important;
    margin: 0 auto !important;
    padding: 10px !important;
}
#nav {
    display: flex !important; flex-wrap: wrap !important; align-items: stretch !important; gap: 0 !important;
    background: linear-gradient(180deg, #2A78D8 0%, #0645A8 45%, #04367F 100%) !important;
    border: 1px solid var(--win-border-dark) !important;
    padding: 0 !important; margin-bottom: 10px !important;
    box-shadow: inset 1px 1px 0 rgba(255,255,255,.35);
}
#nav img { display: none !important; }
#nav b {
    margin: 0 auto 0 0 !important; padding: 8px 12px !important;
    font: 700 18px/1 Tahoma,Verdana,Arial,sans-serif !important;
    color: #fff !important; text-shadow: 1px 1px 0 #001B40 !important;
    letter-spacing: .2px !important;
}
#nav b::after { content: "  // PASTEBIN"; font-size: 11px; color: #FFD27A; font-weight: 700; }
#nav a {
    display: inline-flex !important; align-items: center !important; justify-content: center !important;
    margin: 0 !important; padding: 8px 14px !important; text-decoration: none !important;
    color: #fff !important; font: 700 12px/1 Tahoma,Verdana,Arial,sans-serif !important;
    border-left: 1px solid rgba(255,255,255,.2) !important; border-right: 1px solid rgba(0,27,64,.35) !important;
    background: transparent !important; box-shadow: none !important; border-radius: 0 !important; text-transform: none !important;
}
#nav a:hover { background: linear-gradient(180deg, #FFB040, #F28A00 50%, #D96B00) !important; color: #fff !important; }
a { color: var(--win-link) !important; text-decoration: underline !important; }
a:visited { color: var(--win-visited) !important; }
a:hover { color: #D96B00 !important; }
h1,h2,h3,h4 { font-family: Tahoma,Verdana,Arial,sans-serif !important; color: var(--win-blue-dark) !important; }
h3 {
    margin: 14px 0 0 !important; padding: 7px 10px !important;
    background: linear-gradient(180deg, #FFB347 0%, #F28A00 50%, #D96B00 100%) !important;
    color: #fff !important; font: 700 13px/1.2 Tahoma,Verdana,Arial,sans-serif !important;
    text-transform: uppercase !important; letter-spacing: .4px !important;
    border: 1px solid #9A5200 !important; border-bottom: 0 !important;
    text-shadow: 1px 1px 0 rgba(0,0,0,.25) !important;
}
#settings, #pp-new-title, #pp-title-editor {
    background: var(--win-panel) !important;
    border: 1px solid var(--win-border) !important;
    box-shadow: inset 1px 1px 0 #fff !important;
    padding: 10px !important; margin-bottom: 10px !important;
}
#settings { display: grid !important; grid-gap: 8px 10px !important; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)) !important; }
#pp-new-title, #pp-title-editor { display: flex !important; flex-wrap: wrap !important; gap: 8px 10px !important; align-items: center !important; border-left: 4px solid var(--win-orange) !important; }
#pp-new-title label, #pp-title-editor label { font: 700 12px/1.2 Tahoma,Verdana,Arial,sans-serif !important; color: var(--win-blue-dark) !important; }
input, select, textarea {
    background: #fff !important; color: var(--win-text) !important;
    border: 1px solid #7F9DB9 !important; border-radius: 0 !important;
    font: 12px/1.4 Tahoma,Verdana,Arial,sans-serif !important;
    padding: 5px 6px !important; box-shadow: inset 1px 1px 2px rgba(0,0,0,.08) !important;
}
textarea, code, pre, .line-numbers, .hljs { font-family: "Courier New", Courier, monospace !important; font-size: 12px !important; }
textarea {
    min-height: 280px !important; background: #0F1A24 !important; color: #E6EDF3 !important;
    border: 1px solid #001B40 !important; line-height: 1.5 !important;
}
input:focus, select:focus, textarea:focus { outline: 1px dotted #001B40 !important; outline-offset: 1px !important; border-color: #0645A8 !important; }
button, input[type="submit"], input[type="button"], a[role="button"], .copy-button,
a[href*="/raw/"], a[href*="/qr/"], a[href*="/edit/"], a[href*="/remove/"], a[href*="/file/"], a[href*="/guide/"],
div[style*="float: left"] a, div[style*="float: left"] button, div[style*="float: right"] a, div[style*="float: right"] button {
    display: inline-flex !important; align-items: center !important; justify-content: center !important;
    padding: 5px 12px !important; margin: 2px !important;
    font: 700 12px/1.2 Tahoma,Verdana,Arial,sans-serif !important;
    color: #fff !important; text-decoration: none !important;
    background: linear-gradient(180deg, #4E93E3 0%, #1763C5 45%, #0645A8 100%) !important;
    border: 1px solid #001B40 !important; border-radius: 0 !important;
    box-shadow: inset 1px 1px 0 rgba(255,255,255,.35), 1px 1px 0 rgba(0,0,0,.2) !important;
    cursor: pointer !important; text-transform: none !important; letter-spacing: 0 !important;
}
button:hover, input[type="submit"]:hover, input[type="button"]:hover, a[role="button"]:hover, .copy-button:hover,
a[href*="/raw/"]:hover, a[href*="/qr/"]:hover, a[href*="/edit/"]:hover, a[href*="/remove/"]:hover, a[href*="/file/"]:hover, a[href*="/guide/"]:hover {
    background: linear-gradient(180deg, #FFB347 0%, #F28A00 50%, #D96B00 100%) !important; color: #fff !important;
}
button:active, input[type="submit"]:active { box-shadow: inset 1px 1px 2px rgba(0,0,0,.35) !important; }
a[href*="/remove/"], button.destructive { background: linear-gradient(180deg, #D95B5B, #A82020) !important; border-color: #5A0000 !important; }
div[style*="float: left"], div[style*="float: right"] { float: none !important; display: flex !important; flex-wrap: wrap !important; gap: 6px !important; align-items: center !important; margin: 8px 0 !important; }
table { width: 100% !important; border-collapse: collapse !important; background: #fff !important; border: 1px solid var(--win-border) !important; margin: 0 0 14px !important; }
th, td { border: 1px solid #B9CEE3 !important; padding: 6px 8px !important; text-align: left !important; font-size: 12px !important; vertical-align: middle !important; }
th { background: linear-gradient(180deg, #EAF2FB, #D3E3F4) !important; color: var(--win-blue-dark) !important; font: 700 11px/1.2 Tahoma,Verdana,Arial,sans-serif !important; }
tbody tr:nth-child(even) { background: #F5F9FD !important; }
tbody tr:hover { background: #FFF6E5 !important; }
td a[href*="/upload/"] { font-weight: 700 !important; }
pre { background: #F7FAFD !important; color: var(--win-text) !important; border: 1px solid #B9CEE3 !important; padding: 10px !important; overflow-x: auto !important; }
hr { border: 0 !important; border-top: 1px solid #B9CEE3 !important; margin: 12px 0 !important; }
#pp-title-status { font: 11px/1.2 Tahoma,Verdana,Arial,sans-serif !important; color: var(--win-muted) !important; }
#pp-social { margin: 14px 0 4px !important; padding: 7px 10px !important; background: linear-gradient(180deg,#EDF4FC,#DCE9F7) !important; border: 1px solid var(--win-border) !important; font: 12px/1.4 Tahoma,Verdana,Arial,sans-serif !important; color: var(--win-muted) !important; }
#pp-social strong { color: var(--win-blue-dark) !important; margin-right: 8px; }
#pp-social a { font-weight: 700 !important; }
@media (max-width: 700px) {
    body { padding: 6px !important; }
    #nav b { flex: 1 1 100% !important; border-bottom: 1px solid rgba(0,27,64,.35); }
    #nav a { flex: 1 1 calc(50% - 1px) !important; border: 1px solid rgba(0,27,64,.15) !important; }
    #settings { grid-template-columns: 1fr !important; }
    input, select, textarea, button, input[type="submit"], input[type="button"] { width: 100% !important; max-width: 100% !important; }
    div[style*="overflow-x: auto"] { overflow: visible !important; }
    table, thead, tbody, th, td, tr { display: block !important; width: 100% !important; }
    thead { display: none !important; }
    tbody tr { margin-bottom: 10px !important; border: 1px solid var(--win-border) !important; background: #fff !important; }
    td { border: 0 !important; border-bottom: 1px dotted #B9CEE3 !important; display: flex !important; justify-content: space-between; gap: 10px; padding: 7px 8px !important; }
    td:last-child { border-bottom: 0 !important; }
    td::before { content: attr(data-label); font: 700 11px/1.2 Tahoma,Verdana,Arial,sans-serif; color: var(--win-blue-dark); flex: 0 0 90px; }
    td:nth-child(1)::before { content: "Key"; }
    td:nth-child(2)::before { content: "Copy"; }
    td:nth-child(3)::before { content: "Created"; }
    td:nth-child(4)::before { content: "Expires"; }
    td:nth-child(5)::before { content: "Contents"; }
    td:nth-child(6)::before { content: "Edit"; }
    td:nth-child(7)::before { content: "Delete"; }
}
"""

PASTEBIN_DEFAULT_SCRIPT = """<script>
document.addEventListener('DOMContentLoaded', function () {
    const privacy = document.getElementById('privacy');
    if (!privacy || privacy.value !== 'public') return;
    const options = Array.prototype.slice.call(privacy.options || []);
    if (options.some(function (option) { return option.value === 'unlisted'; })) {
        privacy.value = 'unlisted';
    }
});
</script>
"""

PASTEBIN_SOCIAL_HTML = (
    '<div id="pp-social"><strong>Find me online:</strong> '
    '<a href="https://github.com/VinceSuck" target="_blank" rel="noopener noreferrer">GitHub</a> · '
    '<a href="https://www.tiktok.com/@ihardly_knower" target="_blank" rel="noopener noreferrer">TikTok</a>'
    '</div>'
)

PASTEBIN_COMMON_SCRIPT = """<script>
document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('a[href*="/remove/"]').forEach(function (link) {
        link.addEventListener('click', function (event) {
            if (!window.confirm('Delete this paste? This cannot be undone.')) {
                event.preventDefault();
            }
        });
    });

    const editor = document.getElementById('pp-title-editor');
    if (!editor) return;
    const titleInput = document.getElementById('pp-title-input');
    const saveButton = document.getElementById('pp-title-save');
    const status = document.getElementById('pp-title-status');
    if (!titleInput || !saveButton || !status) return;

    saveButton.addEventListener('click', async function () {
        status.textContent = 'Saving...';
        try {
            const response = await fetch('/api/pastebin/title', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    id: editor.getAttribute('data-id'),
                    title: titleInput.value
                })
            });
            status.textContent = response.ok ? 'Saved' : 'Error';
        } catch (error) {
            status.textContent = 'Error';
        }
    });
});
</script>
"""

# Paste titles live beside MicroBin's own data so the existing backup covers
# them. MicroBin is not modified; PocketPanel adds the field and renders it.
_TITLES_LOCK = threading.Lock()
_TITLES_FILE = os.path.join(HOME_DIR, "server", "microbin", "data", "titles.json")
_TITLE_MAX = 80

_UPLOAD_ID_RE = re.compile(r"^upload/([A-Za-z0-9_-]+)$")
_REMOVE_ID_RE = re.compile(r"^remove/([A-Za-z0-9_-]+)$")
_REMOVE_LINK_RE = re.compile(
    rb'(<a\b[^>]*href="(?:/pastebin)?/remove/[A-Za-z0-9_-]+"[^>]*>)Remove(</a>)'
)
_LOCATION_ID_RE = re.compile(r"/(?:pastebin/)?upload/([A-Za-z0-9_-]+)")
_UPLOAD_LINK_RE = re.compile(
    rb'(<a\s+href="(?:/pastebin)?/upload/)([A-Za-z0-9_-]+)("[^>]*>)(.*?)(</a>)',
    re.DOTALL,
)
_FORM_RE = re.compile(rb'(<form id="pasta-form"[^>]*>)')
_BODY_RE = re.compile(rb'(<body[^>]*>)')


def _clean_title(value):
    return str(value or "").strip()[:_TITLE_MAX]


def _load_titles():
    try:
        with open(_TITLES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(key): _clean_title(value) for key, value in data.items()}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        warn_once("titles", f"Could not read paste titles: {exc}")
    return {}


def _write_titles(titles):
    os.makedirs(os.path.dirname(_TITLES_FILE), exist_ok=True)
    temp = _TITLES_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(titles, f, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    os.chmod(temp, 0o600)
    os.replace(temp, _TITLES_FILE)


def _set_title(paste_id, title):
    with _TITLES_LOCK:
        titles = _load_titles()
        if title:
            titles[paste_id] = title
        else:
            titles.pop(paste_id, None)
        _write_titles(titles)


def _title_editor_html(paste_id):
    title = _load_titles().get(paste_id, "")
    return (
        '<div id="pp-title-editor" data-id="' + html.escape(paste_id, quote=True) + '">'
        '<label for="pp-title-input">Title</label>'
        '<input type="text" id="pp-title-input" maxlength="80" value="'
        + html.escape(title, quote=True)
        + '" placeholder="Untitled paste" autocomplete="off">'
        '<button type="button" id="pp-title-save">Save Title</button>'
        '<span id="pp-title-status"></span>'
        '</div>'
    )


# ---------------------------------------------------------------------------
# File hosting (Tailscale-only, PocketPanel-managed)
# ---------------------------------------------------------------------------

_FILES_LOCK = threading.Lock()


def _ensure_files_dir():
    os.makedirs(FILES_DIR, exist_ok=True)
    return FILES_DIR


def _safe_filename(name):
    name = os.path.basename(str(name or "").replace("\\", "/")).strip()
    name = secure_filename(name)
    if not name or name in {".", ".."}:
        return None
    return name[:180]


def _file_record(name):
    path = os.path.join(FILES_DIR, name)
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return {
        "name": name,
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "url": "/files/download/" + quote(name),
    }


def _list_files():
    _ensure_files_dir()
    items = []
    with _FILES_LOCK:
        for entry in os.scandir(FILES_DIR):
            if not entry.is_file():
                continue
            name = _safe_filename(entry.name)
            if not name or name != entry.name:
                continue
            try:
                st = entry.stat()
            except FileNotFoundError:
                continue
            items.append({
                "name": name,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "url": "/files/download/" + quote(name),
            })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def _add_new_title_field(payload):
    match = _FORM_RE.search(payload)
    if match is None:
        return payload
    field = (
        b'<div id="pp-new-title"><label for="pp_title">Title</label>'
        b'<input type="text" id="pp_title" maxlength="80" '
        b'placeholder="Optional title" autocomplete="off"></div>'
    )
    end = match.end()
    return payload[:end] + field + payload[end:]


def _rewrite_upload_xhr(payload):
    old = b"xhr.open('POST', '/pastebin/upload', true);"
    new = (
        b"xhr.open('POST', '/pastebin/upload?pp_title=' + "
        b"encodeURIComponent((document.getElementById('pp_title') || {}).value || ''), true);"
    )
    return payload.replace(old, new)


def _apply_titles(payload):
    titles = _load_titles()
    if not titles:
        return payload

    def replace(match):
        paste_id = match.group(2).decode("ascii", "ignore")
        title = titles.get(paste_id)
        if not title:
            return match.group(0)
        return (
            match.group(1)
            + match.group(2)
            + match.group(3)
            + html.escape(title).encode("utf-8")
            + match.group(5)
        )

    return _UPLOAD_LINK_RE.sub(replace, payload)


def _inject_pastebin_theme(payload, path=""):
    """Add the PocketPanel theme, title fields, and controls to MicroBin HTML."""
    payload = _REMOVE_LINK_RE.sub(rb"\1Delete\2", payload)

    if path == "":
        payload = _add_new_title_field(payload)
        payload = _rewrite_upload_xhr(payload)
    elif path == "list" or path.startswith("upload/"):
        payload = _apply_titles(payload)

    upload_match = _UPLOAD_ID_RE.match(path)
    if upload_match:
        editor = _title_editor_html(upload_match.group(1)).encode("utf-8")
        payload = _BODY_RE.sub(
            lambda match: match.group(1) + editor, payload, count=1
        )

    head_end = payload.lower().rfind(b"</head>")
    if head_end == -1:
        return payload

    injection = (
        '<style id="pocketpanel-winretro">\n' + PASTEBIN_THEME_CSS + "</style>\n"
        + PASTEBIN_COMMON_SCRIPT
    )
    if b'id="privacy"' in payload:
        injection += PASTEBIN_DEFAULT_SCRIPT

    payload = payload[:head_end] + injection.encode("utf-8") + payload[head_end:]
    body_end = payload.lower().rfind(b"</body>")
    if body_end != -1:
        payload = payload[:body_end] + PASTEBIN_SOCIAL_HTML.encode("utf-8") + payload[body_end:]
    return payload


def _proxy_microbin(path):
    """Forward a request to the loopback-only MicroBin instance."""
    submitted_title = _clean_title(request.args.get("pp_title", ""))
    query = [
        (key, value)
        for key, value in parse_qsl(
            request.query_string.decode("latin-1"), keep_blank_values=True
        )
        if key != "pp_title"
    ]
    target = "/" + path
    if query:
        target += "?" + urlencode(query)

    headers = {}
    for key, value in request.headers.items():
        lower = key.lower()
        # Keep the HTML uncompressed so the theme can be injected safely.
        if lower in _HOP_BY_HOP_HEADERS or lower in ("host", "accept-encoding"):
            continue
        headers[key] = value

    has_body = request.method not in ("GET", "HEAD", "OPTIONS")
    body = request.stream if has_body else None
    encode_chunked = has_body and request.content_length is None

    connection = http.client.HTTPConnection(
        MICROBIN_HOST,
        MICROBIN_PORT,
        timeout=MICROBIN_TIMEOUT,
    )

    try:
        connection.request(
            request.method,
            target,
            body=body,
            headers=headers,
            encode_chunked=encode_chunked,
        )
        upstream = connection.getresponse()

        payload = b"" if request.method == "HEAD" else upstream.read()
        location = upstream.getheader("location", "")
        content_type = upstream.getheader("content-type", "").lower()
        inject_theme = (
            request.method != "HEAD"
            and upstream.status == 200
            and content_type.startswith("text/html")
        )
        if inject_theme:
            payload = _inject_pastebin_theme(payload, path)

        if submitted_title and request.method == "POST" and path == "upload":
            match = _LOCATION_ID_RE.search(location)
            if match:
                _set_title(match.group(1), submitted_title)

        remove_match = _REMOVE_ID_RE.match(path)
        if remove_match and location.endswith("/list"):
            _set_title(remove_match.group(1), "")

        response_headers = []
        for key, value in upstream.getheaders():
            lower = key.lower()
            if lower in _HOP_BY_HOP_HEADERS:
                continue
            if inject_theme and lower == "content-length":
                continue

            # MicroBin has a few hard-coded root-relative redirects. Rewrite
            # them so they stay under the /pastebin/ prefix.
            if lower == "location" and value.startswith("/") \
                    and not value.startswith("//") \
                    and value != MICROBIN_PREFIX \
                    and not value.startswith(MICROBIN_PREFIX + "/"):
                value = MICROBIN_PREFIX + value

            response_headers.append((key, value))

        return Response(
            payload,
            status=upstream.status,
            headers=response_headers,
        )
    except Exception as exc:
        app.logger.warning("MicroBin proxy failed: %s", exc)
        return _microbin_unavailable()
    finally:
        connection.close()


def _proxy_glance(path):
    """Forward a request to the loopback-only Glance instance.

    Glance is configured with base-url /glance, so it generates correct links
    while still serving assets at its own root. The prefix is stripped here
    before forwarding, as required by Glance reverse-proxy support.
    """
    query = request.query_string.decode("latin-1")
    target = "/" + path
    if query:
        target += "?" + query

    headers = {}
    for key, value in request.headers.items():
        lower = key.lower()
        if lower in _HOP_BY_HOP_HEADERS or lower in ("host", "accept-encoding"):
            continue
        headers[key] = value
    headers["X-Forwarded-Proto"] = request.scheme
    headers["X-Forwarded-Host"] = request.host
    headers["X-Forwarded-For"] = request.remote_addr or ""

    has_body = request.method not in ("GET", "HEAD", "OPTIONS")
    body = request.stream if has_body else None
    encode_chunked = has_body and request.content_length is None

    connection = http.client.HTTPConnection(
        GLANCE_HOST,
        GLANCE_PORT,
        timeout=GLANCE_TIMEOUT,
    )

    try:
        connection.request(
            request.method,
            target,
            body=body,
            headers=headers,
            encode_chunked=encode_chunked,
        )
        upstream = connection.getresponse()
        payload = b"" if request.method == "HEAD" else upstream.read()

        response_headers = []
        for key, value in upstream.getheaders():
            lower = key.lower()
            if lower in _HOP_BY_HOP_HEADERS:
                continue
            # Keep redirects inside the proxied path.
            if lower == "location" and value.startswith("/") \
                    and not value.startswith("//") \
                    and not value.startswith(GLANCE_PREFIX + "/") \
                    and value != GLANCE_PREFIX:
                value = GLANCE_PREFIX + value
            response_headers.append((key, value))

        return Response(
            payload,
            status=upstream.status,
            headers=response_headers,
        )
    except Exception as exc:
        app.logger.warning("Glance proxy failed: %s", exc)
        return _glance_unavailable()
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# CPU
# ---------------------------------------------------------------------------

# /proc/stat exposes cumulative CPU tick counters. Android denies direct
# reads to Termux, but non-interactive sudo can read it on this device.
_CPU_TICKS = 8  # user nice system idle iowait irq softirq steal
_CPU_SAMPLE_SECONDS = 2.0
_CPU_MAX_AGE = 8.0

_cpu_lock = threading.Lock()
_cpu_thread_lock = threading.Lock()
_cpu_thread = None
_cpu_cache = {
    "value": None,
    "at": 0.0,
}


def _read_cpu_counters():
    """Return (idle, total) ticks from /proc/stat, or None."""
    line = None

    try:
        with open("/proc/stat") as f:
            line = f.readline()
    except Exception:
        try:
            line = subprocess.check_output(
                ["sudo", "-n", "cat", "/proc/stat"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            ).splitlines()[0]
        except Exception as exc:
            warn_once("cpu-stat", f"CPU unavailable: {exc}")
            return None

    parts = line.split()
    if not parts or parts[0] != "cpu":
        warn_once("cpu-format", "CPU unavailable: unexpected /proc/stat format")
        return None

    try:
        values = [int(value) for value in parts[1:1 + _CPU_TICKS]]
    except ValueError:
        warn_once("cpu-format", "CPU unavailable: invalid /proc/stat counters")
        return None

    if len(values) < _CPU_TICKS:
        warn_once("cpu-format", "CPU unavailable: incomplete /proc/stat line")
        return None

    total = sum(values)
    idle = values[3] + values[4]  # idle + iowait
    return idle, total


def _cpu_percent(previous, current):
    idle_delta = current[0] - previous[0]
    total_delta = current[1] - previous[1]

    if total_delta <= 0 or idle_delta < 0:
        return None

    usage = 100.0 * (total_delta - idle_delta) / total_delta
    return round(max(0.0, min(100.0, usage)), 1)


def _cpu_sampler():
    """Sample /proc/stat away from the request path."""
    previous = None

    while True:
        current = _read_cpu_counters()

        if current is not None:
            if previous is None or current[1] <= previous[1]:
                # A counter reset needs a second reading before a delta.
                previous = current
                time.sleep(0.5)
                continue

            value = _cpu_percent(previous, current)
            previous = current

            with _cpu_lock:
                _cpu_cache["value"] = value
                _cpu_cache["at"] = time.monotonic()

        time.sleep(_CPU_SAMPLE_SECONDS)


def _ensure_cpu_sampler():
    global _cpu_thread

    with _cpu_thread_lock:
        if _cpu_thread is not None and _cpu_thread.is_alive():
            return

        _cpu_thread = threading.Thread(
            target=_cpu_sampler,
            name="cpu-sampler",
            daemon=True,
        )
        _cpu_thread.start()


def get_cpu():
    _ensure_cpu_sampler()

    with _cpu_lock:
        value = _cpu_cache["value"]
        sampled_at = _cpu_cache["at"]

    if sampled_at == 0 or time.monotonic() - sampled_at > _CPU_MAX_AGE:
        return None
    return value


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

def _read_memory():
    try:
        data = {}
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if key and parts:
                    data[key.strip()] = int(parts[0])

        total = data.get("MemTotal", 0) / 1024
        if total <= 0:
            return None

        if "MemAvailable" in data:
            available = data["MemAvailable"] / 1024
        else:
            available = (
                data.get("MemFree", 0)
                + data.get("Buffers", 0)
                + data.get("Cached", 0)
            ) / 1024

        used = max(0.0, total - available)
        return {
            "total": round(total),
            "used": round(used),
            "percent": round(min(100.0, used / total * 100), 1),
        }
    except Exception as exc:
        app.logger.warning("Memory unavailable: %s", exc)
        return None


def get_memory():
    return _cached("memory", 1.0, _read_memory)


# ---------------------------------------------------------------------------
# Uptime
# ---------------------------------------------------------------------------

def _format_uptime(seconds):
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, _ = divmod(seconds, 60)
    return f"{days}d {hours}h {minutes}m"


def _read_uptime_seconds():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except Exception:
        pass

    # Termux can block /proc/uptime for the app user. sudo is configured on
    # this device; -n makes it fail fast instead of waiting for a password.
    result = subprocess.check_output(
        ["sudo", "-n", "cat", "/proc/uptime"],
        text=True,
        timeout=3,
        stderr=subprocess.DEVNULL,
    )
    return float(result.split()[0])


def _read_uptime():
    """Read uptime without prompting. Never invent a value."""
    try:
        seconds = int(_read_uptime_seconds())
        if seconds < 0:
            raise ValueError("negative uptime")
        return _format_uptime(seconds)
    except Exception as exc:
        warn_once("uptime", f"Uptime unavailable: {exc}")
        return "Unavailable"


def get_uptime():
    return _cached("uptime", 10.0, _read_uptime)


# ---------------------------------------------------------------------------
# Disk
# ---------------------------------------------------------------------------

def _read_disk():
    try:
        usage = shutil.disk_usage(HOME_DIR)
        if usage.total <= 0:
            return None
        return {
            "total": round(usage.total / 1024**3, 1),
            "free": round(usage.free / 1024**3, 1),
            "percent": round((usage.used / usage.total) * 100, 1),
        }
    except Exception as exc:
        app.logger.warning("Disk unavailable: %s", exc)
        return None


def get_disk():
    return _cached("disk", 10.0, _read_disk)


# ---------------------------------------------------------------------------
# Device / network
# ---------------------------------------------------------------------------

_device_info = {}
_device_lock = threading.Lock()


def _getprop(name, fallback):
    try:
        value = subprocess.check_output(
            ["getprop", name],
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
        ).strip()
        return value or fallback
    except Exception as exc:
        warn_once(f"getprop-{name}", f"getprop {name} failed: {exc}")
        return fallback


def get_device_info():
    if _device_info:
        return dict(_device_info)

    with _device_lock:
        if not _device_info:
            _device_info["device"] = _getprop("ro.product.model", "Android")
            _device_info["android"] = (
                "Android " + _getprop("ro.build.version.release", "?")
            )
        return dict(_device_info)


def _read_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1)
            sock.connect(("1.1.1.1", 80))
            return sock.getsockname()[0]
    except Exception as exc:
        warn_once("ip", f"Local IP unavailable: {exc}")
        return "Unavailable"


def get_ip():
    return _cached("ip", 30.0, _read_ip)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/api/pastebin/status")
def pastebin_status():
    connection = None
    try:
        connection = http.client.HTTPConnection(
            MICROBIN_HOST,
            MICROBIN_PORT,
            timeout=4,
        )
        connection.request("GET", "/")
        upstream = connection.getresponse()
        upstream.read(64)
        ok = 200 <= upstream.status < 400
        return jsonify({"ok": ok, "status": upstream.status}), (200 if ok else 503)
    except Exception as exc:
        app.logger.warning("MicroBin health check failed: %s", exc)
        return jsonify({"ok": False, "status": None}), 503
    finally:
        if connection is not None:
            connection.close()


@app.route("/pastebin", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.route("/pastebin/", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.route(
    "/pastebin/<path:path>",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
def pastebin(path=""):
    return _proxy_microbin(path)


@app.route("/api/glance/status")
def glance_status():
    connection = None
    try:
        connection = http.client.HTTPConnection(
            GLANCE_HOST,
            GLANCE_PORT,
            timeout=4,
        )
        connection.request("GET", "/")
        upstream = connection.getresponse()
        upstream.read(64)
        ok = 200 <= upstream.status < 400
        return jsonify({"ok": ok, "status": upstream.status}), (200 if ok else 503)
    except Exception as exc:
        app.logger.warning("Glance health check failed: %s", exc)
        return jsonify({"ok": False, "status": None}), 503
    finally:
        if connection is not None:
            connection.close()


@app.route("/glance", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.route("/glance/", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.route(
    "/glance/<path:path>",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
def glance(path=""):
    return _proxy_glance(path)


@app.route("/api/pastebin/titles", methods=["GET"])
def api_pastebin_titles():
    return jsonify({"ok": True, "titles": _load_titles()})


@app.route("/api/pastebin/title", methods=["POST"])
def api_pastebin_set_title():
    data = request.get_json(silent=True) or {}
    paste_id = str(data.get("id", "")).strip()
    title = _clean_title(data.get("title", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]+", paste_id):
        return jsonify({"ok": False, "error": "invalid paste id"}), 400
    _set_title(paste_id, title)
    return jsonify({"ok": True, "id": paste_id, "title": title})


@app.route("/api/files", methods=["GET"])
def api_files_list():
    return jsonify({"ok": True, "files": _list_files(), "max_bytes": FILES_MAX_BYTES})


@app.route("/api/files/upload", methods=["POST"])
def api_files_upload():
    _ensure_files_dir()
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"ok": False, "error": "missing file"}), 400

    name = _safe_filename(upload.filename)
    if not name:
        return jsonify({"ok": False, "error": "invalid filename"}), 400

    # Prevent overwriting by adding numeric suffix.
    base, ext = os.path.splitext(name)
    candidate = name
    with _FILES_LOCK:
        n = 1
        while os.path.exists(os.path.join(FILES_DIR, candidate)):
            candidate = f"{base}-{n}{ext}"
            n += 1
        path = os.path.join(FILES_DIR, candidate)
        size = 0
        try:
            with open(path, "wb") as f:
                while True:
                    chunk = upload.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > FILES_MAX_BYTES:
                        raise ValueError("file too large")
                    f.write(chunk)
        except ValueError:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            return jsonify({"ok": False, "error": f"file too large (max {FILES_MAX_BYTES} bytes)"}), 413
        except Exception as exc:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            app.logger.warning("File upload failed: %s", exc)
            return jsonify({"ok": False, "error": "upload failed"}), 500

    rec = _file_record(candidate)
    return jsonify({"ok": True, "file": rec})


@app.route("/files/download/<path:filename>", methods=["GET"])
def files_download(filename):
    name = _safe_filename(filename)
    if not name:
        return "Not found", 404
    path = os.path.join(FILES_DIR, name)
    if not os.path.isfile(path):
        return "Not found", 404
    return app.send_static_file(os.path.relpath(path, app.static_folder)) if False else Response(
        open(path, "rb"),
        mimetype="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@app.route("/api/files/delete", methods=["POST"])
def api_files_delete():
    data = request.get_json(silent=True) or {}
    name = _safe_filename(data.get("name", ""))
    if not name:
        return jsonify({"ok": False, "error": "invalid filename"}), 400
    path = os.path.join(FILES_DIR, name)
    with _FILES_LOCK:
        try:
            os.remove(path)
        except FileNotFoundError:
            return jsonify({"ok": False, "error": "not found"}), 404
        except Exception as exc:
            app.logger.warning("File delete failed: %s", exc)
            return jsonify({"ok": False, "error": "delete failed"}), 500
    return jsonify({"ok": True, "name": name})


@app.route("/")
def home():
    return """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PocketPanel - Server Control Center</title>
<style>
:root {
  --bg:#E8EEF5;
  --panel:#F5F7FA;
  --panel-alt:#DDE7F3;
  --white:#FFFFFF;
  --text:#10243D;
  --muted:#35506F;
  --blue:#0645A8;
  --blue-dark:#001B40;
  --blue-mid:#1763C5;
  --blue-light:#3A86D8;
  --orange:#F28A00;
  --orange-dark:#D96B00;
  --orange-light:#FFB347;
  --border:#4A78B8;
  --border-light:#B9CEE3;
  --shadow:#8CA9C8;
  --ok:#0A7A32;
  --bad:#A82020;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--text);font-family:Tahoma,Verdana,Arial,"MS Sans Serif",sans-serif;font-size:13px;line-height:1.4}
body{background:linear-gradient(180deg,#F8FBFF 0%,var(--bg) 220px)}
a{color:var(--blue);text-decoration:underline}
a:hover{color:var(--orange-dark)}
img{max-width:100%;height:auto;border:0}
.page{width:min(1180px,calc(100% - 16px));margin:8px auto 16px;border:1px solid var(--blue-dark);background:#fff;box-shadow:2px 2px 0 rgba(0,27,64,.15)}
/* Header */
.site-header{border-bottom:1px solid var(--blue-dark)}
.titlebar{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 6px;background:linear-gradient(180deg,#3D90E8 0%,#1763C5 18%,#0645A8 55%,#04367F 100%);color:#fff;border-bottom:1px solid #002B66}
.titlebar-left{display:flex;align-items:center;gap:8px;min-width:0}
.win-icon{width:16px;height:16px;background:linear-gradient(135deg,#FFB347,#F28A00);border:1px solid #fff;box-shadow:inset 1px 1px 0 rgba(255,255,255,.7);flex:0 0 16px}
.titlebar-title{font-weight:700;font-size:12px;text-shadow:1px 1px 0 #001B40;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.win-buttons{display:flex;gap:2px}
.win-btn{width:18px;height:18px;border:1px solid #DCE9F8;background:linear-gradient(180deg,#F5FAFF,#C2D8EE);color:#001B40;font:700 11px/1 Tahoma,sans-serif;display:grid;place-items:center;padding:0}
.win-btn.close{background:linear-gradient(180deg,#FF8A80,#D64545);color:#fff;border-color:#FFD4D4}
.hero-banner{display:grid;grid-template-columns:1.3fr .9fr;gap:0;background:#001B40;color:#fff}
.hero-copy{padding:18px 20px;background:linear-gradient(135deg,rgba(0,27,64,.95),rgba(6,69,168,.85)),url('/static/images/hero/hero-arcade-neon.webp') center/cover;min-height:210px;display:flex;flex-direction:column;justify-content:center;border-right:1px solid #002B66}
.site-kicker{font-size:11px;font-weight:700;color:#FFD27A;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px}
.site-logo{margin:0;font:700 46px/0.95 Georgia,"Times New Roman",serif;letter-spacing:-1px;text-shadow:2px 2px 0 #001B40}
.site-logo span{color:#FFB347}
.site-tag{margin:10px 0 0;max-width:560px;font-size:13px;color:#EAF2FF}
.hero-art{background:url('/static/images/technology/tech-retro-computer.webp') center/cover;min-height:210px;position:relative}
.hero-art::after{content:"POCKET NODE // REDMI";position:absolute;left:0;right:0;bottom:0;padding:6px 10px;background:rgba(0,27,64,.78);font:700 11px/1 Tahoma,sans-serif;color:#FFD27A;letter-spacing:.8px;border-top:1px solid rgba(255,255,255,.15)}
/* Nav */
.navbar{display:flex;flex-wrap:wrap;align-items:stretch;background:linear-gradient(180deg,#2A78D8 0%,#0645A8 45%,#04367F 100%);border-top:1px solid #6AA7E8;border-bottom:1px solid #001B40}
.nav-btn,.nav-link{appearance:none;border:0;border-right:1px solid rgba(0,27,64,.35);border-left:1px solid rgba(255,255,255,.12);background:transparent;color:#fff;padding:9px 14px;font:700 12px/1 Tahoma,Verdana,sans-serif;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:6px}
.nav-btn:hover,.nav-link:hover,.nav-btn.active{background:linear-gradient(180deg,#FFB347 0%,#F28A00 50%,#D96B00 100%);color:#fff}
.nav-btn::before{content:"▸";font-size:10px;color:#FFD27A}
.nav-btn.active::before{color:#fff}
/* Ticker */
.ticker{display:flex;gap:10px;align-items:center;background:#001B40;color:#fff;padding:5px 10px;font-size:11px;border-bottom:1px solid #002B66}
.ticker-label{background:linear-gradient(180deg,#FFB347,#D96B00);color:#001B40;font-weight:700;padding:2px 7px;border:1px solid #FFD27A;white-space:nowrap}
.ticker-text{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#DCE9F8}
.ticker-text strong{color:#FFD27A}
/* Layout */
.content{display:grid;grid-template-columns:240px minmax(0,1fr);gap:10px;padding:10px;background:var(--bg)}
.sidebar,.main{min-width:0}
.stack{display:flex;flex-direction:column;gap:10px}
/* Window/panel */
.win{border:1px solid var(--border);background:var(--panel);box-shadow:inset 1px 1px 0 #fff}
.win-title{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 7px;background:linear-gradient(180deg,#3D90E8 0%,#1763C5 18%,#0645A8 55%,#04367F 100%);color:#fff;font:700 12px/1.2 Tahoma,Verdana,sans-serif;border-bottom:1px solid #002B66}
.win-title .cap{display:flex;align-items:center;gap:6px;min-width:0}
.win-title .cap::before{content:"";width:12px;height:12px;background:linear-gradient(135deg,#FFD27A,#F28A00);border:1px solid rgba(255,255,255,.7);flex:0 0 12px}
.win-controls{display:flex;gap:2px}
.win-controls span{width:14px;height:14px;background:linear-gradient(180deg,#F5FAFF,#C2D8EE);border:1px solid #DCE9F8;color:#001B40;font-size:9px;display:grid;place-items:center;line-height:1}
.section-head{padding:6px 8px;background:linear-gradient(180deg,#FFB347 0%,#F28A00 50%,#D96B00 100%);color:#fff;font:700 12px/1.2 Tahoma,Verdana,sans-serif;text-transform:uppercase;letter-spacing:.4px;border:1px solid #9A5200;border-bottom:0;text-shadow:1px 1px 0 rgba(0,0,0,.25)}
.win-body{padding:10px;background:var(--panel)}
.win-body.white{background:#fff}
.compact{padding:8px}
.muted{color:var(--muted)}
.small{font-size:11px}
/* Sidebar */
.side-list{list-style:none;margin:0;padding:0}
.side-list li{padding:5px 0;border-bottom:1px dotted #AFC5DC}
.side-list li:last-child{border-bottom:0;padding-bottom:0}
.side-list a{font-weight:700}
.badge{display:inline-block;padding:1px 5px;font-size:10px;font-weight:700;color:#fff;background:var(--blue);border:1px solid var(--blue-dark);vertical-align:middle}
.status-dot{display:inline-block;width:8px;height:8px;border:1px solid #001B40;background:#7A8A99;margin-right:5px;vertical-align:middle}
.status-dot.on{background:#2DBB4E}
.status-dot.off{background:#D64545}
/* Stats */
.stats-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.stat-box{border:1px solid var(--border-light);background:#fff;padding:8px}
.stat-label{font-size:11px;font-weight:700;color:var(--blue-dark);text-transform:uppercase;margin-bottom:3px}
.stat-value{font:700 20px/1.1 Tahoma,Verdana,sans-serif;color:var(--blue);margin-bottom:5px}
.stat-sub{font-size:11px;color:var(--muted);margin-top:4px}
.bar{height:12px;background:#DCE8F5;border:1px solid #7FA2C7;padding:1px}
.fill{height:100%;width:0;background:linear-gradient(180deg,#66B2FF,#1763C5);transition:width .25s linear}
.fill.warn{background:linear-gradient(180deg,#FFCA66,#F28A00)}
.fill.bad{background:linear-gradient(180deg,#FF8A80,#D64545)}
/* Feature/service cards */
.feature-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.feature{border:1px solid var(--border-light);background:#fff}
.feature img{display:block;width:100%;height:120px;object-fit:cover;border-bottom:1px solid var(--border-light)}
.feature .cap{padding:7px 8px}
.feature .cap strong{display:block;color:var(--blue-dark);font-size:12px;margin-bottom:2px}
.service-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}
.service{display:grid;grid-template-columns:96px 1fr;gap:8px;border:1px solid var(--border-light);background:#fff;padding:6px;align-items:start}
.service img{width:96px;height:72px;object-fit:cover;border:1px solid var(--border-light);display:block}
.service h4{margin:0 0 3px;font-size:13px;color:var(--blue-dark)}
.service p{margin:0 0 5px;font-size:11px;color:var(--muted)}
/* Buttons */
.btn{display:inline-flex;align-items:center;justify-content:center;padding:5px 12px;font:700 12px/1.2 Tahoma,Verdana,sans-serif;color:#fff;text-decoration:none;background:linear-gradient(180deg,#4E93E3 0%,#1763C5 45%,#0645A8 100%);border:1px solid #001B40;box-shadow:inset 1px 1px 0 rgba(255,255,255,.35),1px 1px 0 rgba(0,0,0,.15);cursor:pointer}
.btn:hover{background:linear-gradient(180deg,#FFB347 0%,#F28A00 50%,#D96B00 100%);color:#fff;text-decoration:none}
.btn.alt{background:linear-gradient(180deg,#F7FBFF,#D7E7F7);color:var(--blue-dark);border-color:#7FA2C7;box-shadow:inset 1px 1px 0 #fff}
.btn.alt:hover{background:linear-gradient(180deg,#FFF0D1,#FFD27A);color:var(--blue-dark)}
.btn-row{display:flex;flex-wrap:wrap;gap:6px}
/* Tables */
.table-wrap{overflow:auto}
table.data{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--border-light)}
table.data th,table.data td{padding:6px 8px;border:1px solid #C5D7E8;font-size:12px;text-align:left;vertical-align:middle}
table.data th{background:linear-gradient(180deg,#EAF2FB,#D3E3F4);color:var(--blue-dark);font-size:11px;white-space:nowrap}
table.data tr:nth-child(even){background:#F7FBFF}
.mini-btn{display:inline-flex;align-items:center;justify-content:center;padding:3px 8px;font:700 11px/1.2 Tahoma,Verdana,sans-serif;color:#fff;text-decoration:none;background:linear-gradient(180deg,#4E93E3,#0645A8);border:1px solid #001B40;cursor:pointer}
.mini-btn:hover{background:linear-gradient(180deg,#FFB347,#D96B00);text-decoration:none}
.mini-btn.danger{background:linear-gradient(180deg,#D95B5B,#A82020);border-color:#5A0000}
/* Forms */
input[type=file],input[type=text],select{font:12px/1.3 Tahoma,Verdana,sans-serif;border:1px solid #7F9DB9;padding:4px 5px;background:#fff;color:var(--text)}
.file-form{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.file-form input[type=file]{flex:1 1 260px;min-width:0}
/* Views */
.view[hidden]{display:none!important}
.paste-shell{position:relative;height:calc(100vh - 250px);min-height:540px;background:#fff;border:1px solid var(--border-light)}
.paste-shell iframe{width:100%;height:100%;border:0;background:#fff}
.paste-overlay{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(232,238,245,.92)}
.paste-overlay[hidden]{display:none!important}
.dialog{width:min(520px,100%);border:1px solid var(--border);background:#fff;box-shadow:2px 2px 0 rgba(0,27,64,.15)}
.dialog .win-title{margin:0}
.dialog-body{padding:14px;font-size:12px}
.dialog-body p{margin:0 0 10px}
/* Footer */
.footer{display:flex;flex-wrap:wrap;gap:10px;justify-content:space-between;align-items:center;padding:8px 10px;background:linear-gradient(180deg,#EDF4FC,#DCE9F7);border-top:1px solid var(--border-light);font-size:11px;color:var(--muted)}
.footer-links a{font-weight:700}
@media (max-width: 980px){.content{grid-template-columns:210px minmax(0,1fr)}.stats-grid,.feature-grid{grid-template-columns:repeat(2,1fr)}}
@media (max-width: 760px){
  .page{width:calc(100% - 8px);margin:4px auto}
  .hero-banner{grid-template-columns:1fr}
  .hero-copy{min-height:170px;border-right:0;border-bottom:1px solid #002B66}
  .hero-art{min-height:140px}
  .content{grid-template-columns:1fr}
  .sidebar{order:2}.main{order:1}
  .stats-grid,.feature-grid,.service-grid{grid-template-columns:1fr}
  .nav-btn,.nav-link{flex:1 1 calc(50% - 1px);justify-content:center}
  .paste-shell{height:calc(100vh - 220px);min-height:420px}
  .footer{flex-direction:column;align-items:flex-start}
}
</style>
</head>
<body>
<div class="page">
  <header class="site-header">
    <div class="titlebar">
      <div class="titlebar-left"><div class="win-icon"></div><div class="titlebar-title">PocketPanel Control Center - Microsoft Internet Explorer</div></div>
      <div class="win-buttons"><button class="win-btn" aria-hidden="true">_</button><button class="win-btn" aria-hidden="true">□</button><button class="win-btn close" aria-hidden="true">×</button></div>
    </div>
    <div class="hero-banner">
      <div class="hero-copy">
        <div class="site-kicker">PocketPanel Ecosystem // Private Tailscale Network</div>
        <h1 class="site-logo">POCKET<span>PANEL</span></h1>
        <p class="site-tag">Your phone. Your server. Your rules. A classic Windows-era control center for real stats, Pastebin, file hosting, and Glance.</p>
      </div>
      <div class="hero-art" aria-hidden="true"></div>
    </div>
    <nav class="navbar" aria-label="Primary">
      <button class="nav-btn active" id="tab-dashboard" data-view="dashboard" aria-selected="true">Dashboard</button>
      <button class="nav-btn" id="tab-pastebin" data-view="pastebin" aria-selected="false">Pastebin</button>
      <button class="nav-btn" id="tab-files" data-view="files" aria-selected="false">Files</button>
      <a class="nav-link" href="/glance/" target="_blank" rel="noopener">Glance</a>
      <a class="nav-link" href="/api/stats" target="_blank" rel="noopener">Stats API</a>
    </nav>
    <div class="ticker"><span class="ticker-label">NOTICE</span><div class="ticker-text" id="tickerText"><strong>ONLINE:</strong> PocketPanel is serving real Redmi stats over Tailscale. Pastebin, Files, and Glance are available from this node.</div></div>
  </header>

  <div class="content">
    <aside class="sidebar stack">
      <section class="win">
        <div class="win-title"><div class="cap">System Status</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
        <div class="win-body compact">
          <ul class="side-list">
            <li><span class="status-dot on" id="dotPanel"></span><strong>PocketPanel</strong> <span class="badge" id="sigPanel">ONLINE</span></li>
            <li><span class="status-dot" id="dotPaste"></span><strong>Pastebin</strong> <span class="badge" id="sigPaste">CHECK</span></li>
            <li><span class="status-dot" id="dotGlance"></span><strong>Glance</strong> <span class="badge" id="sigGlance">CHECK</span></li>
            <li><span class="status-dot on" id="dotFiles"></span><strong>Files</strong> <span class="badge" id="sigFiles">READY</span></li>
          </ul>
        </div>
      </section>

      <section class="win">
        <div class="win-title"><div class="cap">Quick Links</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
        <div class="win-body compact">
          <ul class="side-list">
            <li><a href="/pastebin/" target="_blank" rel="noopener">Open Pastebin</a></li>
            <li><a href="#" onclick="showView('files');return false;">Open File Hosting</a></li>
            <li><a href="/glance/" target="_blank" rel="noopener">Open Glance Portal</a></li>
            <li><a href="/api/stats" target="_blank" rel="noopener">View Stats API</a></li>
            <li><a href="https://login.tailscale.com/admin/machines" target="_blank" rel="noopener">Tailscale Admin</a></li>
          </ul>
        </div>
      </section>

      <section class="win">
        <div class="win-title"><div class="cap">Find Me Online</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
        <div class="win-body compact">
          <ul class="side-list">
            <li><a href="https://github.com/VinceSuck" target="_blank" rel="noopener noreferrer">GitHub // VinceSuck</a></li>
            <li><a href="https://www.tiktok.com/@ihardly_knower" target="_blank" rel="noopener noreferrer">TikTok // @ihardly_knower</a></li>
          </ul>
        </div>
      </section>

      <section class="win">
        <div class="win-title"><div class="cap">Node Info</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
        <div class="win-body compact small">
          <div><strong>Device:</strong> <span id="heroDevice">Redmi</span></div>
          <div><strong>Uptime:</strong> <span id="heroUptime">--</span></div>
          <div><strong>Network:</strong> <span id="heroIp">--</span></div>
          <div><strong>Access:</strong> Tailscale only</div>
          <div style="margin-top:8px;border:1px solid var(--border-light);"><img src="/static/images/technology/tech-circuit-macro.webp" alt="Circuit board" loading="lazy" decoding="async" style="display:block;width:100%;height:96px;object-fit:cover"></div>
        </div>
      </section>

      <section class="win">
        <div class="win-title"><div class="cap">Operator Notes</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
        <div class="win-body compact small">
          <ul class="side-list">
            <li><strong>Refresh:</strong> Dashboard polls every 10s while visible.</li>
            <li><strong>Storage:</strong> Files live in <code>~/server/files</code>.</li>
            <li><strong>Style:</strong> Classic Windows-era web UI.</li>
          </ul>
        </div>
      </section>
    </aside>

    <main class="main">
      <section class="view" id="view-dashboard">
        <div class="stack">
          <section>
            <div class="section-head">Server Statistics</div>
            <div class="win"><div class="win-body white">
              <div class="stats-grid">
                <div class="stat-box"><div class="stat-label">Processor</div><div class="stat-value" id="cpu">--%</div><div class="bar"><div class="fill" id="cpuBar"></div></div><div class="stat-sub" id="cpuSub">Live from /proc/stat</div></div>
                <div class="stat-box"><div class="stat-label">Memory</div><div class="stat-value" id="ram">--</div><div class="bar"><div class="fill" id="ramBar"></div></div><div class="stat-sub" id="ramDetail"></div></div>
                <div class="stat-box"><div class="stat-label">Storage</div><div class="stat-value" id="disk">--</div><div class="bar"><div class="fill" id="diskBar"></div></div><div class="stat-sub" id="diskDetail"></div></div>
                <div class="stat-box"><div class="stat-label">Uptime</div><div class="stat-value" id="uptime">--</div><div class="stat-sub">Since Android boot</div></div>
                <div class="stat-box"><div class="stat-label">Device</div><div class="stat-value" id="device">Redmi</div><div class="stat-sub" id="android"></div></div>
                <div class="stat-box"><div class="stat-label">Network</div><div class="stat-value" id="ip">--</div><div class="stat-sub">Local Wi-Fi address</div></div>
              </div>
            </div></div>
          </section>

          <section>
            <div class="section-head">Featured Services</div>
            <div class="win"><div class="win-body white">
              <div class="service-grid">
                <div class="service">
                  <img src="/static/images/technology/tech-retro-computer.webp" alt="Retro computer" loading="lazy" decoding="async">
                  <div><h4>Pastebin</h4><p>Code and text sharing behind PocketPanel, with classic styling and title support.</p><a class="btn" href="/pastebin/" target="_blank" rel="noopener">Open</a></div>
                </div>
                <div class="service">
                  <img src="/static/images/technology/tech-circuit-macro.webp" alt="Circuit board" loading="lazy" decoding="async">
                  <div><h4>File Hosting</h4><p>Private Tailscale upload/download area for files stored directly on the Redmi.</p><a class="btn" href="#" onclick="showView('files');return false;">Open</a></div>
                </div>
                <div class="service">
                  <img src="/static/images/gaming/gaming-retro-controller.webp" alt="Retro controller" loading="lazy" decoding="async">
                  <div><h4>Glance Portal</h4><p>Gaming and technology news dashboard, proxied at <code>/glance/</code>.</p><a class="btn" href="/glance/" target="_blank" rel="noopener">Open</a></div>
                </div>
                <div class="service">
                  <img src="/static/images/hero/hero-urban-skate.webp" alt="Retro culture" loading="lazy" decoding="async">
                  <div><h4>Stats API</h4><p>Machine-readable system information for scripts and monitors.</p><a class="btn alt" href="/api/stats" target="_blank" rel="noopener">View API</a></div>
                </div>
              </div>
            </div></div>
          </section>

          <section>
            <div class="section-head">Ecosystem Gallery</div>
            <div class="win"><div class="win-body white">
              <div class="feature-grid">
                <div class="feature"><img src="/static/images/gaming/gaming-arcade-claw.webp" alt="Arcade" loading="lazy" decoding="async"><div class="cap"><strong>Gaming Zone</strong><span class="small muted">Arcade energy, RSS feeds, and gaming news.</span></div></div>
                <div class="feature"><img src="/static/images/hero/hero-arcade-neon.webp" alt="Arcade neon" loading="lazy" decoding="async"><div class="cap"><strong>Retro Portal</strong><span class="small muted">Old-school web style, modern self-hosted services.</span></div></div>
                <div class="feature"><img src="/static/images/technology/tech-retro-computer.webp" alt="Retro PC" loading="lazy" decoding="async"><div class="cap"><strong>Tech Bench</strong><span class="small muted">Linux, open source, and self-hosting signals.</span></div></div>
              </div>
            </div></div>
          </section>
        </div>
      </section>

      <section class="view" id="view-pastebin" hidden>
        <div class="section-head">Pastebin</div>
        <div class="win"><div class="win-body white">
          <div class="paste-shell">
            <iframe id="pasteFrame" title="MicroBin pastebin" src="about:blank"></iframe>
            <div class="paste-overlay" id="pasteOverlay">
              <div class="dialog">
                <div class="win-title"><div class="cap">MicroBin Status</div><div class="win-controls"><span>_</span><span>□</span><span>×</span></div></div>
                <div class="dialog-body">
                  <p><strong class="paste-title">Connecting to MicroBin…</strong></p>
                  <p class="paste-detail" id="pasteDetail">Checking the local service on port 8081.</p>
                  <button class="btn" id="pasteRetry" hidden>Retry</button>
                </div>
              </div>
            </div>
          </div>
          <p class="small muted" style="margin:8px 0 0">MicroBin is proxied through PocketPanel and available only over Tailscale.</p>
        </div></div>
      </section>

      <section class="view" id="view-files" hidden>
        <div class="stack">
          <section>
            <div class="section-head">File Upload</div>
            <div class="win"><div class="win-body white">
              <p class="small muted" style="margin-top:0">Upload and download files from any device on your Tailscale network. Files are stored locally on the Redmi under <code>~/server/files</code>.</p>
              <form id="fileUploadForm" class="file-form" enctype="multipart/form-data">
                <input id="fileInput" type="file" name="file" required>
                <button class="btn" type="submit">Upload File</button>
                <button class="btn alt" type="button" id="filesRefresh">Refresh</button>
              </form>
              <div id="fileStatus" class="small muted" style="margin-top:8px">Max upload size: 512 MB (configurable via POCKETPANEL_FILES_MAX_BYTES).</div>
            </div></div>
          </section>
          <section>
            <div class="section-head">Available Files</div>
            <div class="win"><div class="win-body white">
              <div class="table-wrap">
                <table class="data">
                  <thead><tr><th>Name</th><th>Size</th><th>Modified</th><th>Actions</th></tr></thead>
                  <tbody id="filesBody"><tr><td colspan="4" class="muted">Loading…</td></tr></tbody>
                </table>
              </div>
            </div></div>
          </section>
        </div>
      </section>
    </main>
  </div>

  <footer class="footer">
    <span id="footerStatus">ONLINE // Refreshes every 10 seconds</span>
    <span>PocketPanel ecosystem: Dashboard + Pastebin + Files + Glance</span>
    <span class="footer-links"><a href="https://github.com/VinceSuck" target="_blank" rel="noopener noreferrer">GitHub</a> · <a href="https://www.tiktok.com/@ihardly_knower" target="_blank" rel="noopener noreferrer">TikTok</a></span>
  </footer>
</div>

<script>
const ui = {
  statusDotPanel: document.getElementById('dotPanel'),
  footerStatus: document.getElementById('footerStatus'),
  tickerText: document.getElementById('tickerText'),
  cpu: document.getElementById('cpu'), cpuBar: document.getElementById('cpuBar'), cpuSub: document.getElementById('cpuSub'),
  ram: document.getElementById('ram'), ramDetail: document.getElementById('ramDetail'), ramBar: document.getElementById('ramBar'),
  disk: document.getElementById('disk'), diskDetail: document.getElementById('diskDetail'), diskBar: document.getElementById('diskBar'),
  uptime: document.getElementById('uptime'), device: document.getElementById('device'), android: document.getElementById('android'), ip: document.getElementById('ip'),
  heroDevice: document.getElementById('heroDevice'), heroUptime: document.getElementById('heroUptime'), heroIp: document.getElementById('heroIp'),
  sigPanel: document.getElementById('sigPanel'), sigPaste: document.getElementById('sigPaste'), sigGlance: document.getElementById('sigGlance'), sigFiles: document.getElementById('sigFiles'),
  dotPaste: document.getElementById('dotPaste'), dotGlance: document.getElementById('dotGlance'), dotFiles: document.getElementById('dotFiles')
};
function setText(el, value) { if (el && el.textContent !== value) el.textContent = value; }
function setWidth(el, percent) { if (!el) return; const n = Math.max(0, Math.min(100, Number(percent) || 0)); el.style.width = n + '%'; el.classList.toggle('warn', n >= 70 && n < 90); el.classList.toggle('bad', n >= 90); }
function clampPercent(value) { const n = Number(value); return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0; }
function setSignal(el, dot, ok, text) { setText(el, text || (ok ? 'ONLINE' : 'DOWN')); if (dot) { dot.classList.toggle('on', !!ok); dot.classList.toggle('off', !ok); } }
function setStatus(online) {
  setSignal(ui.sigPanel, ui.statusDotPanel, online, online ? 'ONLINE' : 'OFFLINE');
  setText(ui.footerStatus, (online ? 'ONLINE' : 'OFFLINE') + ' // Refreshes every 10 seconds');
  setText(ui.tickerText, online ? 'ONLINE: PocketPanel is serving real Redmi stats over Tailscale. Pastebin, Files, and Glance are available from this node.' : 'OFFLINE: PocketPanel could not refresh stats. Check the service on the Redmi node.');
}

const tabs = document.querySelectorAll('button.nav-btn');
const pasteFrame = document.getElementById('pasteFrame');
const pasteOverlay = document.getElementById('pasteOverlay');
const pasteDetail = document.getElementById('pasteDetail');
const pasteRetry = document.getElementById('pasteRetry');

let activeView = 'dashboard';
let pastebinLoaded = false;
let pastebinChecking = false;
let pasteLoadTimer = null;
let pollTimer = null;
let pollAbort = null;
let pollRun = 0;

function showPasteOverlay(title, detail, isError) {
  pasteOverlay.hidden = false;
  pasteOverlay.querySelector('.paste-title').textContent = title;
  pasteDetail.textContent = detail;
  pasteRetry.hidden = !isError;
}

async function checkService(url, el, dot) {
  try {
    const r = await fetch(url, { cache: 'no-store' });
    const data = await r.json().catch(() => ({}));
    const ok = r.ok && data.ok;
    setSignal(el, dot, ok);
    return ok;
  } catch (e) { setSignal(el, dot, false); return false; }
}

async function loadPastebin() {
  if (pastebinChecking) return;
  pastebinChecking = true;
  if (pasteLoadTimer !== null) { clearTimeout(pasteLoadTimer); pasteLoadTimer = null; }
  showPasteOverlay('Connecting to MicroBin…', 'Checking the local service on port 8081.', false);
  try {
    const response = await fetch('/api/pastebin/status', { cache: 'no-store' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error('MicroBin is not responding');
    pasteFrame.onload = () => {
      if (!pasteFrame.src || pasteFrame.src === 'about:blank') return;
      pasteOverlay.hidden = true; pastebinLoaded = true;
      if (pasteLoadTimer !== null) { clearTimeout(pasteLoadTimer); pasteLoadTimer = null; }
    };
    pasteFrame.src = '/pastebin/?opened=' + Date.now();
    pasteLoadTimer = setTimeout(() => {
      if (!pastebinLoaded && activeView === 'pastebin') {
        showPasteOverlay('MicroBin did not finish loading', 'The service answered, but the interface did not load. Use Retry or check the dashboard log.', true);
      }
    }, 12000);
  } catch (error) {
    showPasteOverlay('MicroBin is unavailable', 'The Pastebin service is not running or did not respond. Run microbin-status on the phone, then retry.', true);
  } finally { pastebinChecking = false; }
}

function stopPolling() {
  pollRun += 1;
  if (pollTimer !== null) { clearTimeout(pollTimer); pollTimer = null; }
  if (pollAbort) { pollAbort.abort(); pollAbort = null; }
}
function schedulePoll(delay) { if (pollTimer !== null) clearTimeout(pollTimer); pollTimer = setTimeout(update, delay); }
function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + ' B';
  const units = ['KB','MB','GB','TB'];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(v >= 10 ? 1 : 2) + ' ' + units[i];
}
function fmtTime(ts) {
  const d = new Date((Number(ts)||0) * 1000);
  if (isNaN(d.getTime())) return '--';
  return d.toLocaleString();
}
function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function escapeHtmlAttr(s) { return escapeHtml(s).replace(/"/g,'&quot;'); }

async function loadFiles() {
  const body = document.getElementById('filesBody');
  const status = document.getElementById('fileStatus');
  try {
    const r = await fetch('/api/files', { cache: 'no-store' });
    const data = await r.json();
    if (!r.ok || !data.ok) throw new Error(data.error || 'Failed');
    status.textContent = `Max upload size: ${fmtBytes(data.max_bytes)}. Files stored on Redmi.`;
    setSignal(ui.sigFiles, ui.dotFiles, true, 'ONLINE');
    const files = data.files || [];
    if (!files.length) {
      body.innerHTML = '<tr><td colspan="4" class="muted">No files uploaded yet.</td></tr>';
      return;
    }
    body.innerHTML = files.map(f => `
      <tr>
        <td>${escapeHtml(f.name)}</td>
        <td>${fmtBytes(f.size)}</td>
        <td>${fmtTime(f.mtime)}</td>
        <td><div class="btn-row">
          <a class="mini-btn" href="${f.url}" download>Download</a>
          <button class="mini-btn danger" data-delete="${escapeHtmlAttr(f.name)}">Delete</button>
        </div></td>
      </tr>`).join('');
  } catch (e) {
    body.innerHTML = '<tr><td colspan="4" class="muted">Could not load files.</td></tr>';
    status.textContent = 'Could not load files: ' + (e.message || 'error');
    setSignal(ui.sigFiles, ui.dotFiles, false, 'DOWN');
  }
}

document.getElementById('fileUploadForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.getElementById('fileInput');
  const status = document.getElementById('fileStatus');
  if (!input.files || !input.files[0]) return;
  const fd = new FormData();
  fd.append('file', input.files[0]);
  status.textContent = 'Uploading ' + input.files[0].name + '…';
  try {
    const r = await fetch('/api/files/upload', { method: 'POST', body: fd });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw new Error(data.error || 'Upload failed');
    status.textContent = 'Uploaded: ' + data.file.name;
    input.value = '';
    loadFiles();
  } catch (err) {
    status.textContent = 'Upload failed: ' + (err.message || 'error');
  }
});
document.getElementById('filesRefresh').addEventListener('click', loadFiles);
document.getElementById('filesBody').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-delete]');
  if (!btn) return;
  const name = btn.getAttribute('data-delete');
  if (!confirm('Delete "' + name + '"?')) return;
  const status = document.getElementById('fileStatus');
  try {
    const r = await fetch('/api/files/delete', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw new Error(data.error || 'Delete failed');
    status.textContent = 'Deleted: ' + name;
    loadFiles();
  } catch (err) {
    status.textContent = 'Delete failed: ' + (err.message || 'error');
  }
});

function showView(name) {
  activeView = name;
  ['dashboard', 'pastebin', 'files'].forEach((view) => { document.getElementById('view-' + view).hidden = view !== name; });
  tabs.forEach((tab) => { const active = tab.dataset.view === name; tab.classList.toggle('active', active); tab.setAttribute('aria-selected', String(active)); });
  if (name === 'pastebin') { stopPolling(); if (!pastebinLoaded) loadPastebin(); }
  else if (name === 'files') { stopPolling(); loadFiles(); }
  else { update(); }
}

async function update() {
  if (document.hidden || activeView !== 'dashboard') { stopPolling(); return; }
  const run = ++pollRun;
  if (pollAbort) pollAbort.abort();
  const controller = new AbortController();
  pollAbort = controller;
  const timeout = setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch('/api/stats', { cache: 'no-store', signal: controller.signal });
    const stats = await response.json();
    if (run !== pollRun) return;
    if (!response.ok) throw new Error('Failed to fetch stats');

    const hasCpu = stats.cpu !== null && stats.cpu !== undefined;
    setText(ui.cpu, hasCpu ? stats.cpu + '%' : '--');
    setWidth(ui.cpuBar, hasCpu ? clampPercent(stats.cpu) : 0);
    setText(ui.cpuSub, hasCpu ? 'Live from /proc/stat' : 'Unavailable');

    const memory = stats.memory;
    const ramPercent = clampPercent(memory && memory.percent);
    setText(ui.ram, ramPercent ? ramPercent.toFixed(0) + '%' : '--');
    setText(ui.ramDetail, memory ? `${memory.used} / ${memory.total} MiB` : 'Unavailable');
    setWidth(ui.ramBar, memory ? ramPercent : 0);

    const disk = stats.disk;
    const diskPercent = clampPercent(disk && disk.percent);
    setText(ui.disk, diskPercent ? diskPercent.toFixed(0) + '%' : '--');
    setText(ui.diskDetail, disk ? `${disk.used} / ${disk.total}` : 'Unavailable');
    setWidth(ui.diskBar, disk ? diskPercent : 0);

    setText(ui.uptime, stats.uptime || 'Unavailable');
    setText(ui.device, stats.device || 'Android');
    setText(ui.android, stats.android || 'Unavailable');
    setText(ui.ip, stats.ip || 'Unavailable');
    setText(ui.heroDevice, stats.device || 'Android');
    setText(ui.heroUptime, stats.uptime || 'Unavailable');
    setText(ui.heroIp, stats.ip || 'Unavailable');
    setStatus(true);
    checkService('/api/pastebin/status', ui.sigPaste, ui.dotPaste);
    checkService('/api/glance/status', ui.sigGlance, ui.dotGlance);
    schedulePoll(10000);
  } catch (error) {
    if (run !== pollRun) return;
    setStatus(false);
    schedulePoll(5000);
  } finally {
    clearTimeout(timeout);
    if (pollAbort === controller) pollAbort = null;
  }
}

tabs.forEach((tab) => tab.addEventListener('click', () => showView(tab.dataset.view)));
pasteRetry.addEventListener('click', () => { pastebinLoaded = false; loadPastebin(); });
document.addEventListener('visibilitychange', () => { if (document.hidden) stopPolling(); else if (activeView === 'dashboard') update(); });
window.addEventListener('pagehide', stopPolling);
update();
</script>
</body>
</html>
"""

@app.route("/api/stats")
def stats():
    errors = []

    cpu = get_cpu()
    if cpu is None:
        errors.append("cpu")

    memory = get_memory()
    if memory is None:
        errors.append("memory")

    disk = get_disk()
    if disk is None:
        errors.append("disk")

    device = get_device_info()

    return jsonify({
        "cpu": cpu,
        "memory": memory,
        "disk": disk,
        "uptime": get_uptime(),
        "device": device["device"],
        "android": device["android"],
        "ip": get_ip(),
        "errors": errors,
    })


if __name__ == "__main__":
    _ensure_cpu_sampler()
    app.run(host="0.0.0.0", port=8080, threaded=True)
