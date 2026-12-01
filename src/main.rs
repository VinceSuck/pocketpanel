//! PocketPanel 2.0 — a small, dependency-light Rust dashboard for a private
//! Tailscale-only host. It replaces the previous Flask app and the bundled
//! Pastebin/Glance/file-storage features with a single mobile-first UI and an
//! Immich service card.

mod immich;
mod stats;

use axum::extract::{ConnectInfo, Path, Request, State};
use axum::http::{header, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use std::net::{IpAddr, SocketAddr};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tokio::net::TcpListener;

const INDEX_HTML: &str = include_str!("../assets/index.html");
const APP_CSS: &str = include_str!("../assets/app.css");
const APP_JS: &str = include_str!("../assets/app.js");

struct AppState {
    immich_url: String,
    static_dir: PathBuf,
    allow_all: bool,
    cpu: Mutex<stats::CpuTimes>,
    started: Instant,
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

async fn api_immich(State(state): State<Arc<AppState>>) -> Response {
    let body = immich::check(&state.immich_url).await;
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(body),
    )
        .into_response()
}

async fn api_health(State(state): State<Arc<AppState>>) -> Response {
    let body = serde_json::json!({
        "status": "ok",
        "service": "pocketpanel",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_secs": state.started.elapsed().as_secs(),
        "immich_configured": !state.immich_url.trim().is_empty()
    });
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(body),
    )
        .into_response()
}

#[tokio::main]
async fn main() {
    load_env_file();

    let port: u16 = std::env::var("POCKETPANEL_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(8080);
    let bind = std::env::var("POCKETPANEL_BIND").unwrap_or_else(|_| "0.0.0.0".to_string());
    let immich_url = std::env::var("IMMICH_URL").unwrap_or_default();
    let static_dir = std::env::var("POCKETPANEL_STATIC_DIR")
        .unwrap_or_else(|_| "static".to_string());
    let allow_all = std::env::var("POCKETPANEL_ALLOW_ALL")
        .map(|value| value == "1" || value.eq_ignore_ascii_case("true"))
        .unwrap_or(false);

    let state = Arc::new(AppState {
        immich_url: immich_url.clone(),
        static_dir: PathBuf::from(static_dir),
        allow_all,
        cpu: Mutex::new(stats::CpuTimes::read()),
        started: Instant::now(),
    });

    let app = Router::new()
        .route("/", get(index))
        .route("/assets/{*file}", get(asset))
        .route("/static/images/{*path}", get(image))
        .route("/api/stats", get(api_stats))
        .route("/api/immich/status", get(api_immich))
        .route("/api/health", get(api_health))
        .fallback(fallback)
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

    if immich_url.trim().is_empty() {
        println!("PocketPanel listening on {address} (Immich not configured)");
    } else {
        println!("PocketPanel listening on {address} (Immich: {immich_url})");
    }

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
