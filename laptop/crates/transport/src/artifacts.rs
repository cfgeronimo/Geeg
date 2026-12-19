//! Artifacts over HTTPS on the listener's port (`docs/PROTOCOL.md`, section 11):
//!
//! - `HEAD /v1/artifacts/{sha256}`: how many bytes the laptop holds, in the headers
//!   `x-geeg-received-bytes` and `x-geeg-complete`.
//! - `PUT /v1/artifacts/{sha256}?task_id={uuid}`, with `Content-Range: bytes start-end/total`
//!   (or none, for the whole artifact at once): the next part. The answer's body is the status.
//! - `GET /v1/artifacts/{sha256}` with `Range: bytes=start-end`: a part, at most 4 MiB.
//!
//! Every request carries the session token as `Authorization: Bearer {base64}`. The core says
//! who may do what; this module only moves bytes between the connection and the store.

use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::extract::{Path, State};
use axum::http::{HeaderMap, HeaderValue, StatusCode, Uri, header};
use axum::response::Response;
use geeg_core::{ArtifactGrant, ArtifactOp, CoreError, Runtime};
use geeg_protocol::messages::{ArtifactStatus, decode_base64};
use geeg_protocol::types::{DeviceId, ErrorCode, ProtocolError, TaskId};
use geeg_storage::{ArtifactError, ArtifactStore, Held, MAX_READ};
use http_body_util::BodyExt;
use uuid::Uuid;

use crate::listener::Shared;

/// Where artifacts are served.
pub const ARTIFACT_PATH: &str = "/v1/artifacts/{sha256}";

pub(crate) const RECEIVED: &str = "x-geeg-received-bytes";
pub(crate) const COMPLETE: &str = "x-geeg-complete";

fn json_response(status: StatusCode, body: String) -> Response {
    let mut response = Response::new(Body::from(body));
    *response.status_mut() = status;
    response.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json"),
    );
    response
}

fn error_response(status: StatusCode, code: ErrorCode, message: &str) -> Response {
    let error = ProtocolError::new(code, message);
    json_response(status, serde_json::to_string(&error).unwrap_or_default())
}

fn status_response(status: StatusCode, held: &Held) -> Response {
    let body = ArtifactStatus {
        sha256: held.sha256.clone(),
        received_bytes: held.received_bytes,
        complete: held.complete,
    };
    let mut response = json_response(status, serde_json::to_string(&body).unwrap_or_default());
    with_status_headers(&mut response, held);
    response
}

fn with_status_headers(response: &mut Response, held: &Held) {
    let headers = response.headers_mut();
    if let Ok(value) = HeaderValue::from_str(&held.received_bytes.to_string()) {
        headers.insert(RECEIVED, value);
    }
    headers.insert(
        COMPLETE,
        HeaderValue::from_static(if held.complete { "true" } else { "false" }),
    );
}

/// The answer for a refusal by the core.
fn refused(error: CoreError) -> Response {
    match error {
        CoreError::Refused(error) if error.code == ErrorCode::NotPaired => {
            error_response(StatusCode::UNAUTHORIZED, error.code, &error.message)
        }
        CoreError::Refused(error) if error.code == ErrorCode::BadMessage => {
            error_response(StatusCode::BAD_REQUEST, error.code, &error.message)
        }
        // The laptop holds too much now: the same request may go through later.
        CoreError::Refused(error) if error.retryable => {
            let mut response =
                error_response(StatusCode::SERVICE_UNAVAILABLE, error.code, &error.message);
            response
                .headers_mut()
                .insert(header::RETRY_AFTER, HeaderValue::from_static("60"));
            response
        }
        CoreError::Refused(error) => {
            error_response(StatusCode::FORBIDDEN, error.code, &error.message)
        }
        _ => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            ErrorCode::Internal,
            "The laptop could not answer.",
        ),
    }
}

fn store_failed(error: &ArtifactError) -> Response {
    match error {
        ArtifactError::BadName => error_response(
            StatusCode::BAD_REQUEST,
            ErrorCode::BadMessage,
            "An artifact's name is its SHA-256 in lowercase.",
        ),
        ArtifactError::TooLarge { .. } => error_response(
            StatusCode::PAYLOAD_TOO_LARGE,
            ErrorCode::ArtifactTooLarge,
            "The artifact is larger than this laptop takes from this phone for this task.",
        ),
        ArtifactError::WrongOffset(held) => {
            status_response(StatusCode::RANGE_NOT_SATISFIABLE, held)
        }
        ArtifactError::BadRange => error_response(
            StatusCode::BAD_REQUEST,
            ErrorCode::BadMessage,
            "The part does not fit the artifact's size.",
        ),
        ArtifactError::HashMismatch => error_response(
            StatusCode::CONFLICT,
            ErrorCode::ArtifactHashMismatch,
            "The artifact's content is not its name. It was deleted; send it again.",
        ),
        ArtifactError::Busy => {
            let mut response = error_response(
                StatusCode::SERVICE_UNAVAILABLE,
                ErrorCode::Internal,
                "Another part of this artifact is being written. Try again.",
            );
            response
                .headers_mut()
                .insert(header::RETRY_AFTER, HeaderValue::from_static("1"));
            response
        }
        ArtifactError::NotFound => error_response(
            StatusCode::NOT_FOUND,
            ErrorCode::BadMessage,
            "There is no such artifact.",
        ),
        ArtifactError::Io { .. } => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            ErrorCode::Internal,
            "The laptop could not store the artifact.",
        ),
    }
}

/// The session token from `Authorization: Bearer {base64}`.
fn token_of(headers: &HeaderMap) -> Option<Vec<u8>> {
    let value = headers.get(header::AUTHORIZATION)?.to_str().ok()?;
    let token = value.strip_prefix("Bearer ")?;
    decode_base64(token.trim())
}

/// The task named by `?task_id=`, if one is.
fn task_of(uri: &Uri) -> Option<TaskId> {
    uri.query()?
        .split('&')
        .find_map(|pair| pair.strip_prefix("task_id="))
        .and_then(|id| Uuid::parse_str(id).ok())
        .map(TaskId)
}

/// Asks the core whether this request may go on.
fn grant(
    core: &Runtime,
    headers: &HeaderMap,
    sha256: &str,
    op: ArtifactOp,
    task: Option<TaskId>,
) -> Result<ArtifactGrant, Response> {
    let Some(token) = token_of(headers) else {
        return Err(error_response(
            StatusCode::UNAUTHORIZED,
            ErrorCode::NotPaired,
            "A request for an artifact carries the session token.",
        ));
    };
    tokio::task::block_in_place(|| core.artifact_access(&token, sha256, op, task)).map_err(refused)
}

pub(crate) async fn head(
    State(shared): State<Shared>,
    Path(sha256): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    let task = task_of(&uri);
    if let Err(response) = grant(&shared.core, &headers, &sha256, ArtifactOp::Head, task) {
        return response;
    }
    let store = shared.core.artifact_store();
    match tokio::task::block_in_place(|| store.status(&sha256)) {
        Ok(held) => {
            let mut response = Response::new(Body::empty());
            with_status_headers(&mut response, &held);
            response
        }
        Err(error) => store_failed(&error),
    }
}

/// `bytes start-end/total`.
fn content_range(headers: &HeaderMap) -> Option<Result<(u64, u64, u64), ()>> {
    let value = headers.get(header::CONTENT_RANGE)?;
    let parse = || -> Option<(u64, u64, u64)> {
        let text = value.to_str().ok()?.strip_prefix("bytes ")?;
        let (range, total) = text.split_once('/')?;
        let (start, end) = range.split_once('-')?;
        let (start, end, total) = (start.parse().ok()?, end.parse().ok()?, total.parse().ok()?);
        (start <= end && end < total).then_some((start, end, total))
    };
    Some(parse().ok_or(()))
}

pub(crate) async fn put(
    State(shared): State<Shared>,
    Path(sha256): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    body: Body,
) -> Response {
    let task = task_of(&uri);
    let granted = match grant(&shared.core, &headers, &sha256, ArtifactOp::Put, task) {
        Ok(granted) => granted,
        Err(response) => return response,
    };
    let store = shared.core.artifact_store();
    let media_type = headers
        .get(header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .map(str::to_string);
    // The same content is held already: there is nothing to send, whatever the request says.
    // Its record is made if an earlier upload stored the file and could not record it.
    match tokio::task::block_in_place(|| store.status(&sha256)) {
        Ok(held) if held.complete => {
            return record(
                &shared,
                &granted.device_id,
                &sha256,
                media_type.as_deref(),
                &held,
            );
        }
        Ok(_) => {}
        Err(error) => return store_failed(&error),
    }
    let length: Option<u64> = headers
        .get(header::CONTENT_LENGTH)
        .and_then(|value| value.to_str().ok())
        .and_then(|text| text.parse().ok());
    let (start, end, total) = match content_range(&headers) {
        Some(Ok(range)) => range,
        Some(Err(())) => {
            return error_response(
                StatusCode::BAD_REQUEST,
                ErrorCode::BadMessage,
                "Content-Range is written: bytes start-end/total.",
            );
        }
        // No range: the whole artifact in this request. An empty one has no bytes at all.
        None => match length {
            Some(0) => (0, 0, 0),
            None => {
                return error_response(
                    StatusCode::BAD_REQUEST,
                    ErrorCode::BadMessage,
                    "A part needs its length, and a range unless it is the whole artifact.",
                );
            }
            Some(length) => (0, length - 1, length),
        },
    };
    if total > 0 && length.is_some_and(|length| length != end - start + 1) {
        return error_response(
            StatusCode::BAD_REQUEST,
            ErrorCode::BadMessage,
            "The part's length does not match its range.",
        );
    }
    let limit = granted.limit_bytes;
    // Refuse an artifact that is too large before its first byte, and a part that does not
    // follow what the laptop holds, before reading the body.
    if total > limit {
        return store_failed(&ArtifactError::TooLarge { limit });
    }
    match tokio::task::block_in_place(|| store.status(&sha256)) {
        Ok(held) if held.complete => {
            return record(
                &shared,
                &granted.device_id,
                &sha256,
                media_type.as_deref(),
                &held,
            );
        }
        Ok(held) if held.received_bytes != start => {
            return status_response(StatusCode::RANGE_NOT_SATISFIABLE, &held);
        }
        Ok(_) => {}
        Err(error) => return store_failed(&error),
    }

    let mut body = body;
    let mut offset = start;
    let mut held = None;
    if total == 0 {
        match tokio::task::block_in_place(|| store.write(&sha256, 0, 0, limit, &[])) {
            Ok(now_held) => held = Some(now_held),
            Err(ArtifactError::HashMismatch) => {
                let device = granted.device_id.clone();
                let _ = tokio::task::block_in_place(|| {
                    shared
                        .core
                        .artifact_refused(&device, &sha256, "hash_mismatch")
                });
                return store_failed(&ArtifactError::HashMismatch);
            }
            Err(error) => return store_failed(&error),
        }
    }
    loop {
        let frame = match tokio::time::timeout(shared.slow, body.frame()).await {
            Ok(Some(Ok(frame))) => frame,
            Ok(None) => break,
            // The phone stopped sending or the connection broke: keep what came.
            Ok(Some(Err(_))) | Err(_) => break,
        };
        let Ok(chunk) = frame.into_data() else {
            continue;
        };
        if chunk.is_empty() {
            continue;
        }
        let written =
            tokio::task::block_in_place(|| store.write(&sha256, offset, total, limit, &chunk));
        match written {
            Ok(now_held) => {
                offset = now_held.received_bytes;
                held = Some(now_held);
            }
            Err(ArtifactError::HashMismatch) => {
                let device = granted.device_id.clone();
                let _ = tokio::task::block_in_place(|| {
                    shared
                        .core
                        .artifact_refused(&device, &sha256, "hash_mismatch")
                });
                return store_failed(&ArtifactError::HashMismatch);
            }
            Err(error) => return store_failed(&error),
        }
    }
    let held = match held {
        Some(held) => held,
        None => match tokio::task::block_in_place(|| store.status(&sha256)) {
            Ok(held) => held,
            Err(error) => return store_failed(&error),
        },
    };
    if held.complete {
        return record(
            &shared,
            &granted.device_id,
            &sha256,
            media_type.as_deref(),
            &held,
        );
    }
    status_response(StatusCode::OK, &held)
}

/// Records a complete artifact with the core, and answers with its status. Recording the same
/// artifact again changes nothing.
fn record(
    shared: &Shared,
    device: &DeviceId,
    sha256: &str,
    media_type: Option<&str>,
    held: &Held,
) -> Response {
    let stored =
        tokio::task::block_in_place(|| shared.core.artifact_stored(device, sha256, media_type));
    match stored {
        Ok(()) => status_response(StatusCode::OK, held),
        Err(error @ CoreError::Refused(_)) => refused(error),
        Err(_) => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            ErrorCode::Internal,
            "The laptop could not record the artifact. Send it again later.",
        ),
    }
}

/// `bytes=start-end` or `bytes=start-`.
fn range(headers: &HeaderMap) -> Option<(u64, Option<u64>)> {
    let text = headers
        .get(header::RANGE)?
        .to_str()
        .ok()?
        .strip_prefix("bytes=")?;
    let (start, end) = text.split_once('-')?;
    let start = start.parse().ok()?;
    let end = if end.is_empty() {
        None
    } else {
        Some(end.parse().ok()?)
    };
    Some((start, end))
}

pub(crate) async fn get(
    State(shared): State<Shared>,
    Path(sha256): Path<String>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = grant(&shared.core, &headers, &sha256, ArtifactOp::Get, None) {
        return response;
    }
    let store: Arc<ArtifactStore> = shared.core.artifact_store();
    let Some(total) = tokio::task::block_in_place(|| store.size(&sha256)) else {
        return store_failed(&ArtifactError::NotFound);
    };
    let asked = range(&headers);
    let start = asked.map_or(0, |(start, _)| start);
    if total > 0 && start >= total {
        return error_response(
            StatusCode::RANGE_NOT_SATISFIABLE,
            ErrorCode::BadMessage,
            "The range starts past the end of the artifact.",
        );
    }
    let wanted_end = asked
        .and_then(|(_, end)| end)
        .unwrap_or(total.saturating_sub(1))
        .min(total.saturating_sub(1));
    let len = (wanted_end + 1).saturating_sub(start).min(MAX_READ);
    let bytes = match tokio::task::block_in_place(|| store.read(&sha256, start, len)) {
        Ok(bytes) => bytes,
        Err(error) => return store_failed(&error),
    };
    let whole = start == 0 && bytes.len() as u64 == total;
    let last = start + bytes.len() as u64;
    let mut response = Response::new(Body::from(bytes));
    if !whole {
        *response.status_mut() = StatusCode::PARTIAL_CONTENT;
        let content_range = format!("bytes {start}-{}/{total}", last.saturating_sub(1));
        if let Ok(value) = HeaderValue::from_str(&content_range) {
            response.headers_mut().insert(header::CONTENT_RANGE, value);
        }
    }
    response.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/octet-stream"),
    );
    response
}

/// How long a request may take before the laptop gives it up, whatever it is doing.
pub const REQUEST_MAX: Duration = Duration::from_secs(15 * 60);
