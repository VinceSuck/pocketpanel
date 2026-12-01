//! File hosting: upload, list, download and delete, stored on the host.
//!
//! This mirrors the original Flask implementation: a single flat directory,
//! collision-free filenames (`name-1.ext`), a 512 MiB default limit, and the
//! same JSON shapes so the restored UI can use them unchanged.

use axum::body::Body;
use axum::extract::Multipart;
use axum::http::{header, StatusCode};
use axum::response::{IntoResponse, Response};
use serde::Serialize;
use serde_json::json;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::io::AsyncWriteExt;
use tokio_util::io::ReaderStream;

#[derive(Serialize, Clone)]
pub struct FileRecord {
    pub name: String,
    pub size: u64,
    pub mtime: u64,
    pub url: String,
}

pub struct FileStore {
    pub dir: PathBuf,
    pub max_bytes: u64,
}

fn error(status: StatusCode, message: &str) -> Response {
    (status, axum::Json(json!({ "ok": false, "error": message }))).into_response()
}

/// Percent-encode a filename for use in a URL path.
fn encode(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    for byte in name.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~') {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

impl FileStore {
    pub fn new(dir: PathBuf, max_bytes: u64) -> Self {
        Self { dir, max_bytes }
    }

    /// Equivalent of the old `secure_filename`: single component, ASCII-safe,
    /// no leading dots, at most 180 characters.
    pub fn safe_name(raw: &str) -> Option<String> {
        let base = raw.replace('\\', "/");
        let base = base.rsplit('/').next().unwrap_or("");
        let mut name = String::with_capacity(base.len());
        for ch in base.chars() {
            if ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '-') {
                name.push(ch);
            } else if ch.is_ascii() && !ch.is_ascii_control() {
                name.push('_');
            } else {
                name.push('_');
            }
        }
        let name = name.trim_matches('.').trim().to_string();
        if name.is_empty() || name == "." || name == ".." {
            return None;
        }
        Some(name.chars().take(180).collect())
    }

    fn record(&self, name: &str) -> Option<FileRecord> {
        let path = self.dir.join(name);
        let meta = std::fs::metadata(&path).ok()?;
        if !meta.is_file() {
            return None;
        }
        let mtime = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_secs())
            .unwrap_or(0);
        Some(FileRecord {
            name: name.to_string(),
            size: meta.len(),
            mtime,
            url: format!("/files/download/{}", encode(name)),
        })
    }

    async fn unique_path(&self, name: &str) -> (String, PathBuf) {
        let path = Path::new(name);
        let stem = path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("file");
        let ext = path.extension().and_then(|s| s.to_str()).unwrap_or("");
        let mut candidate = name.to_string();
        let mut counter = 1;
        while tokio::fs::try_exists(self.dir.join(&candidate))
            .await
            .unwrap_or(false)
        {
            candidate = if ext.is_empty() {
                format!("{stem}-{counter}")
            } else {
                format!("{stem}-{counter}.{ext}")
            };
            counter += 1;
        }
        let full = self.dir.join(&candidate);
        (candidate, full)
    }

    pub async fn list(&self) -> Vec<FileRecord> {
        let _ = tokio::fs::create_dir_all(&self.dir).await;
        let mut items = Vec::new();
        let Ok(mut dir) = tokio::fs::read_dir(&self.dir).await else {
            return items;
        };
        while let Ok(Some(entry)) = dir.next_entry().await {
            let Ok(file_type) = entry.file_type().await else {
                continue;
            };
            if !file_type.is_file() {
                continue;
            }
            let original = entry.file_name().to_string_lossy().to_string();
            // Hide partial uploads and anything the old code would have skipped.
            if Self::safe_name(&original).as_deref() != Some(original.as_str()) {
                continue;
            }
            if let Some(record) = self.record(&original) {
                items.push(record);
            }
        }
        items.sort_by(|a, b| b.mtime.cmp(&a.mtime).then_with(|| a.name.cmp(&b.name)));
        items
    }

    pub async fn save(&self, mut multipart: Multipart) -> Response {
        let mut field = match multipart.next_field().await {
            Ok(Some(field)) if field.name() == Some("file") => field,
            Ok(Some(_)) => return error(StatusCode::BAD_REQUEST, "missing file"),
            Ok(None) => return error(StatusCode::BAD_REQUEST, "missing file"),
            Err(_) => return error(StatusCode::BAD_REQUEST, "invalid upload"),
        };

        let raw_name = field.file_name().unwrap_or_default().to_string();
        let Some(name) = Self::safe_name(&raw_name) else {
            return error(StatusCode::BAD_REQUEST, "invalid filename");
        };

        if tokio::fs::create_dir_all(&self.dir).await.is_err() {
            return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed");
        }

        let (candidate, destination) = self.unique_path(&name).await;
        let partial = self.dir.join(format!(
            ".{}.part-{}",
            candidate,
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));

        let mut file = match tokio::fs::File::create(&partial).await {
            Ok(file) => file,
            Err(_) => return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed"),
        };

        let mut size: u64 = 0;
        loop {
            match field.chunk().await {
                Ok(Some(chunk)) => {
                    size += chunk.len() as u64;
                    if size > self.max_bytes {
                        drop(file);
                        let _ = tokio::fs::remove_file(&partial).await;
                        return error(
                            StatusCode::PAYLOAD_TOO_LARGE,
                            &format!("file too large (max {} bytes)", self.max_bytes),
                        );
                    }
                    if file.write_all(&chunk).await.is_err() {
                        drop(file);
                        let _ = tokio::fs::remove_file(&partial).await;
                        return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed");
                    }
                }
                Ok(None) => break,
                Err(_) => {
                    drop(file);
                    let _ = tokio::fs::remove_file(&partial).await;
                    return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed");
                }
            }
        }

        if file.flush().await.is_err() {
            drop(file);
            let _ = tokio::fs::remove_file(&partial).await;
            return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed");
        }
        drop(file);

        if tokio::fs::rename(&partial, &destination).await.is_err() {
            let _ = tokio::fs::remove_file(&partial).await;
            return error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed");
        }

        match self.record(&candidate) {
            Some(record) => axum::Json(json!({ "ok": true, "file": record })).into_response(),
            None => error(StatusCode::INTERNAL_SERVER_ERROR, "upload failed"),
        }
    }

    pub async fn download(&self, raw_name: &str) -> Response {
        if raw_name.contains('/') || raw_name.contains('\\') {
            return (StatusCode::NOT_FOUND, "Not found").into_response();
        }
        let Some(name) = Self::safe_name(raw_name) else {
            return (StatusCode::NOT_FOUND, "Not found").into_response();
        };
        let path = self.dir.join(&name);
        let meta = match tokio::fs::metadata(&path).await {
            Ok(meta) if meta.is_file() => meta,
            _ => return (StatusCode::NOT_FOUND, "Not found").into_response(),
        };
        let file = match tokio::fs::File::open(&path).await {
            Ok(file) => file,
            Err(_) => return (StatusCode::NOT_FOUND, "Not found").into_response(),
        };

        let body = Body::from_stream(ReaderStream::new(file));
        let disposition = format!("attachment; filename*=UTF-8''{}", encode(&name));
        match Response::builder()
            .header(header::CONTENT_TYPE, "application/octet-stream")
            .header(header::CONTENT_DISPOSITION, disposition)
            .header(header::CONTENT_LENGTH, meta.len())
            .body(body)
        {
            Ok(response) => response,
            Err(_) => (StatusCode::INTERNAL_SERVER_ERROR, "download failed").into_response(),
        }
    }

    pub async fn delete(&self, raw_name: &str) -> Response {
        let Some(name) = Self::safe_name(raw_name) else {
            return error(StatusCode::BAD_REQUEST, "invalid filename");
        };
        match tokio::fs::remove_file(self.dir.join(&name)).await {
            Ok(()) => axum::Json(json!({ "ok": true, "name": name })).into_response(),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                error(StatusCode::NOT_FOUND, "not found")
            }
            Err(_) => error(StatusCode::INTERNAL_SERVER_ERROR, "delete failed"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::FileStore;

    #[test]
    fn sanitizes_names() {
        assert_eq!(FileStore::safe_name("/etc/passwd"), Some("passwd".into()));
        assert_eq!(
            FileStore::safe_name("../my file (1).txt"),
            Some("my_file__1_.txt".into())
        );
        assert_eq!(FileStore::safe_name("..."), None);
        assert_eq!(FileStore::safe_name(""), None);
    }
}
