//! PocketPanel 2 — a small Rust dashboard for a private Tailscale-only host.
//! It serves live system telemetry, a Windows-era UI and file hosting on the
//! host device. Pastebin and Glance are no longer part of the stack.

mod files;
mod stats;

use axum::extract::{ConnectInfo, DefaultBodyLimit, Multipart, Path, Request, State};
use axum::http::{header, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use files::FileStore;
use std::net::{IpAddr, SocketAddr};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tokio::net::TcpListener;

const INDEX_HTML: &str = include_str!("../assets/index.html");
const APP_CSS: &str = include_str!("../assets/app.css");
const APP_JS: &str = include_str!("../assets/app.js");

struct AppState {
    static_dir: PathBuf,
    allow_all: bool,
    cpu: Mutex<stats::CpuTimes>,
    started: Instant,
    files: FileStore,
}

/// Load `KEY=VALUE` pairs from `~/server/pocketpanel.env` without overwriting
/// variables that are already present in the environment.
fn load_env_file() {
    let home = std::env::var("HOME").unwrap_or_default();
    let path = PathBuf::from(home).join("server").join("pocketpanel.env");
    let Ok(raw) = std::fs::read_to_string(path) else {
        return;
    };
    for line in raw.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((key, value)) = line.split_once('=') {
            let key = key.trim();
            let value = value.trim().trim_matches('"').trim_matches('\'');
            if std::env::var_os(key).is_none() {
                std::env::set_var(key, value);
            }
        }
    }
}

fn is_allowed(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let octets = v4.octets();
            v4.is_loopback() || (octets[0] == 100 && (64..=127).contains(&octets[1]))
        }
        IpAddr::V6(v6) => {
            let segments = v6.segments();
            v6.is_loopback()
                || (segments[0] == 0xfd7a && segments[1] == 0x115c && segments[2] == 0xa1e0)
        }
    }
}

async fn gate(
    State(state): State<Arc<AppState>>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    request: Request,
    next: Next,
) -> Response {
    if state.allow_all || is_allowed(addr.ip()) {
        return next.run(request).await;
    }
    eprintln!("blocked request from {}", addr.ip());
    (
        StatusCode::FORBIDDEN,
        "PocketPanel is only reachable from loopback or the Tailscale network.",
    )
        .into_response()
}

fn not_found() -> Response {
    (StatusCode::NOT_FOUND, "Not found").into_response()
}

async fn fallback() -> Response {
    not_found()
}

fn with_cache(body: impl IntoResponse, mime: &'static str, cache: &'static str) -> Response {
    (
        [
            (header::CONTENT_TYPE, mime),
            (header::CACHE_CONTROL, cache),
        ],
        body,
    )
        .into_response()
}

async fn index() -> Response {
    with_cache(Html(INDEX_HTML), "text/html; charset=utf-8", "no-cache")
}

async fn asset(Path(file): Path<String>) -> Response {
    match file.as_str() {
        "app.css" => with_cache(APP_CSS, "text/css; charset=utf-8", "public, max-age=3600"),
        "app.js" => with_cache(
            APP_JS,
            "application/javascript; charset=utf-8",
            "public, max-age=3600",
        ),
        _ => not_found(),
    }
}

fn image_mime(path: &std::path::Path) -> &'static str {
    match path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "webp" => "image/webp",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        _ => "application/octet-stream",
    }
}

async fn image(State(state): State<Arc<AppState>>, Path(rest): Path<String>) -> Response {
    if rest.contains("..") || rest.contains('\\') || rest.starts_with('/') {
        return not_found();
    }
    let root = state.static_dir.join("images");
    let Ok(root) = tokio::fs::canonicalize(&root).await else {
        return not_found();
    };
    let Ok(full) = tokio::fs::canonicalize(root.join(&rest)).await else {
        return not_found();
    };
    if !full.starts_with(&root) {
        return not_found();
    }
    let Ok(bytes) = tokio::fs::read(&full).await else {
        return not_found();
    };
    let mime = image_mime(&full);
    (
        [
            (header::CONTENT_TYPE, mime),
            (
                header::CACHE_CONTROL,
                "public, max-age=604800, immutable",
            ),
        ],
        bytes,
    )
        .into_response()
}

async fn api_stats(State(state): State<Arc<AppState>>) -> Response {
    let previous = *state.cpu.lock().expect("cpu mutex poisoned");
    let (snapshot, current) = stats::snapshot(previous);
    *state.cpu.lock().expect("cpu mutex poisoned") = current;
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(snapshot),
    )
        .into_response()
}

async fn api_health(State(state): State<Arc<AppState>>) -> Response {
    let body = serde_json::json!({
        "status": "ok",
        "service": "pocketpanel",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_secs": state.started.elapsed().as_secs(),
        "files_max_bytes": state.files.max_bytes
    });
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(body),
    )
        .into_response()
}

async fn api_files(State(state): State<Arc<AppState>>) -> Response {
    let files = state.files.list().await;
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(serde_json::json!({
            "ok": true,
            "files": files,
            "max_bytes": state.files.max_bytes
        })),
    )
        .into_response()
}

async fn api_files_upload(State(state): State<Arc<AppState>>, multipart: Multipart) -> Response {
    state.files.save(multipart).await
}

async fn api_files_delete(
    State(state): State<Arc<AppState>>,
    Json(body): Json<serde_json::Value>,
) -> Response {
    match body.get("name").and_then(|value| value.as_str()) {
        Some(name) => state.files.delete(name).await,
        None => (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({ "ok": false, "error": "invalid filename" })),
        )
            .into_response(),
    }
}

async fn files_download(
    State(state): State<Arc<AppState>>,
    Path(name): Path<String>,
) -> Response {
    state.files.download(&name).await
}

#[tokio::main]
async fn main() {
    load_env_file();

    let port: u16 = std::env::var("POCKETPANEL_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(8080);
    let bind = std::env::var("POCKETPANEL_BIND").unwrap_or_else(|_| "0.0.0.0".to_string());
    let static_dir =
        std::env::var("POCKETPANEL_STATIC_DIR").unwrap_or_else(|_| "static".to_string());
    let allow_all = std::env::var("POCKETPANEL_ALLOW_ALL")
        .map(|value| value == "1" || value.eq_ignore_ascii_case("true"))
        .unwrap_or(false);

    let home = std::env::var("HOME").unwrap_or_else(|_| ".".to_string());
    let files_dir = std::env::var("POCKETPANEL_FILES_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(home).join("server").join("files"));
    let max_bytes: u64 = std::env::var("POCKETPANEL_FILES_MAX_BYTES")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(512 * 1024 * 1024);
    let files = FileStore::new(files_dir.clone(), max_bytes);

    let state = Arc::new(AppState {
        static_dir: PathBuf::from(static_dir),
        allow_all,
        cpu: Mutex::new(stats::CpuTimes::read()),
        started: Instant::now(),
        files,
    });

    let body_limit = max_bytes.saturating_add(1024 * 1024) as usize;
    let app = Router::new()
        .route("/", get(index))
        .route("/assets/{*file}", get(asset))
        .route("/static/images/{*path}", get(image))
        .route("/api/stats", get(api_stats))
        .route("/api/health", get(api_health))
        .route("/api/files", get(api_files))
        .route("/api/files/upload", post(api_files_upload))
        .route("/api/files/delete", post(api_files_delete))
        .route("/files/download/{name}", get(files_download))
        .fallback(fallback)
        .layer(DefaultBodyLimit::max(body_limit))
        .layer(middleware::from_fn_with_state(state.clone(), gate))
        .with_state(state);

    let address = format!("{bind}:{port}");
    let listener = match TcpListener::bind(&address).await {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("failed to bind {address}: {error}");
            std::process::exit(1);
        }
    };

    println!(
        "PocketPanel listening on {address} (files: {}, max {} bytes)",
        files_dir.display(),
        max_bytes
    );

    if let Err(error) = axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .await
    {
        eprintln!("server error: {error}");
        std::process::exit(1);
    }
}
