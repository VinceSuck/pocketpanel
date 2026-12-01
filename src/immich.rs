//! Lightweight Immich health probe.
//!
//! Immich is served at the root of its own hostname, so PocketPanel only links
//! to it. This module performs a plain HTTP request against
//! `/api/server/ping` over the Tailscale network. HTTPS is intentionally not
//! supported: add a separate reverse proxy if you need it, because Tailscale
//! already encrypts traffic in transit.

use serde_json::{json, Value};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::time::timeout;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);
const READ_TIMEOUT: Duration = Duration::from_secs(3);

fn parse_http_url(raw: &str) -> Option<(String, u16, String)> {
    let rest = raw.strip_prefix("http://")?;
    let (authority, path) = match rest.find('/') {
        Some(index) => (&rest[..index], &rest[index..]),
        None => (rest, "/"),
    };
    if authority.is_empty() {
        return None;
    }
    let (host, port) = match authority.rsplit_once(':') {
        Some((host, port)) if !host.is_empty() => (host, port.parse().ok()?),
        _ => (authority, 80),
    };
    let host = host.trim_start_matches('[').trim_end_matches(']').to_string();
    if host.is_empty() {
        return None;
    }
    Some((host, port, path.trim_end_matches('/').to_string()))
}

async fn probe(url: &str) -> (&'static str, bool, u64) {
    let Some((host, port, base)) = parse_http_url(url) else {
        return ("invalid-url", false, 0);
    };
    let target = if host.contains(':') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    };
    let started = Instant::now();

    let mut stream = match timeout(CONNECT_TIMEOUT, TcpStream::connect(&target)).await {
        Ok(Ok(stream)) => stream,
        Ok(Err(_)) => return ("connect-failed", false, 0),
        Err(_) => return ("timeout", false, 0),
    };

    let path = format!("{base}/api/server/ping");
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).await.is_err() {
        return ("write-failed", false, 0);
    }

    let mut buffer = [0u8; 256];
    let read = match timeout(READ_TIMEOUT, stream.read(&mut buffer)).await {
        Ok(Ok(0)) => return ("empty-response", false, 0),
        Ok(Ok(read)) => read,
        Ok(Err(_)) => return ("read-failed", false, 0),
        Err(_) => return ("timeout", false, 0),
    };

    let latency = started.elapsed().as_millis() as u64;
    let head = String::from_utf8_lossy(&buffer[..read]);
    let Some(line) = head.lines().next() else {
        return ("empty-response", false, latency);
    };
    let code = line
        .split_whitespace()
        .nth(1)
        .and_then(|v| v.parse::<u16>().ok());

    match code {
        // A reachable Immich answers 200; 401/403 still prove the service is up.
        Some(code) if code < 500 => ("online", true, latency),
        Some(_) => ("server-error", false, latency),
        None => ("invalid-response", false, latency),
    }
}

/// Returns the JSON body exposed by `GET /api/immich/status`.
pub async fn check(configured_url: &str) -> Value {
    let url = configured_url.trim();
    if url.is_empty() {
        return json!({
            "configured": false,
            "online": false,
            "status": "unconfigured",
            "url": "",
            "latency_ms": null
        });
    }
    if url.starts_with("https://") {
        return json!({
            "configured": true,
            "online": false,
            "status": "https-unsupported",
            "url": url,
            "latency_ms": null
        });
    }
    if !url.starts_with("http://") {
        return json!({
            "configured": true,
            "online": false,
            "status": "invalid-url",
            "url": url,
            "latency_ms": null
        });
    }

    let (status, online, latency) = probe(url).await;
    json!({
        "configured": true,
        "online": online,
        "status": status,
        "url": url,
        "latency_ms": if latency == 0 { Value::Null } else { json!(latency) }
    })
}

#[cfg(test)]
mod tests {
    use super::parse_http_url;

    #[test]
    fn parses_host_port_and_path() {
        assert_eq!(
            parse_http_url("http://100.64.0.10:2283"),
            Some(("100.64.0.10".into(), 2283, String::new()))
        );
        assert_eq!(
            parse_http_url("http://immich.local/"),
            Some(("immich.local".into(), 80, String::new()))
        );
        assert_eq!(parse_http_url("https://example.com"), None);
        assert_eq!(parse_http_url("not a url"), None);
    }
}
