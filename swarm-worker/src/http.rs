//! Sending and fetching artifacts over HTTPS on the laptop's port (`docs/PROTOCOL.md`,
//! section 11). Each request is one connection, trusting only the pinned certificate, and
//! carries the session token. A transfer that breaks goes on from the byte count the laptop
//! reports.

use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use geeg_protocol::messages::encode_base64;
use geeg_protocol::types::TaskId;
use rustls::ClientConfig;
use rustls::pki_types::ServerName;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio_rustls::TlsConnector;

use crate::runner::hash_file;

/// The size of one part of an upload.
pub const PART: u64 = 1024 * 1024;

/// How long one request may take.
const REQUEST_TIME: Duration = Duration::from_secs(120);

/// Why a transfer did not finish.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TransferError {
    /// The laptop refused it for good: too large, not allowed, or the content is not its name.
    Refused { status: u16, code: String },
    /// The network or the laptop failed. Try again later.
    Failed(String),
}

impl std::fmt::Display for TransferError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            TransferError::Refused { status, code } => {
                write!(f, "the laptop refused the artifact ({status} {code})")
            }
            TransferError::Failed(why) => write!(f, "the transfer failed: {why}"),
        }
    }
}

struct Answer {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Answer {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(key, _)| key.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
    }

    fn code(&self) -> String {
        serde_json::from_slice::<serde_json::Value>(&self.body)
            .ok()
            .and_then(|value| value["code"].as_str().map(str::to_string))
            .unwrap_or_default()
    }
}

/// The laptop, for artifacts.
#[derive(Clone)]
pub struct Artifacts {
    address: String,
    tls: Arc<ClientConfig>,
    token: Vec<u8>,
}

impl Artifacts {
    pub fn new(address: &str, tls: Arc<ClientConfig>, token: Vec<u8>) -> Artifacts {
        Artifacts {
            address: address.to_string(),
            tls,
            token,
        }
    }

    async fn request(&self, head: String, body: &[u8]) -> Result<Answer, TransferError> {
        let failed = |what: &str| TransferError::Failed(what.to_string());
        let exchange = async {
            let tcp = TcpStream::connect(&self.address)
                .await
                .map_err(|_| failed("no connection to the laptop"))?;
            let host = self
                .address
                .rsplit_once(':')
                .map_or(self.address.as_str(), |(host, _)| host)
                .to_string();
            let name = ServerName::try_from(host.clone())
                .or_else(|_| ServerName::try_from("laptop".to_string()))
                .map_err(|_| failed("the laptop's address is not usable"))?;
            let mut tls = TlsConnector::from(self.tls.clone())
                .connect(name, tcp)
                .await
                .map_err(|_| failed("the secure connection failed"))?;
            tls.write_all(head.as_bytes())
                .await
                .map_err(|_| failed("the request could not be sent"))?;
            tls.write_all(body)
                .await
                .map_err(|_| failed("the request could not be sent"))?;
            let mut raw = Vec::new();
            let _ = tls.read_to_end(&mut raw).await;
            parse(&raw).ok_or_else(|| failed("the laptop's answer could not be read"))
        };
        tokio::time::timeout(REQUEST_TIME, exchange)
            .await
            .map_err(|_| failed("the laptop took too long"))?
    }

    fn auth(&self) -> String {
        format!("Authorization: Bearer {}\r\n", encode_base64(&self.token))
    }

    /// How many bytes of the artifact the laptop holds, and whether it is complete.
    pub async fn held(&self, task_id: TaskId, sha256: &str) -> Result<(u64, bool), TransferError> {
        let head = format!(
            "HEAD /v1/artifacts/{sha256}?task_id={task_id} HTTP/1.1\r\nHost: laptop\r\n{}Connection: close\r\n\r\n",
            self.auth()
        );
        let answer = self.request(head, b"").await?;
        if answer.status != 200 {
            return Err(refused_or_failed(&answer));
        }
        let received = answer
            .header("x-geeg-received-bytes")
            .and_then(|value| value.parse().ok())
            .unwrap_or(0);
        Ok((received, answer.header("x-geeg-complete") == Some("true")))
    }

    /// Sends a file the task made, from where the laptop's copy ends, in parts.
    pub async fn upload(
        &self,
        task_id: TaskId,
        path: &Path,
        sha256: &str,
        size: u64,
    ) -> Result<(), TransferError> {
        // The file must still be what was hashed. Hashing waits on the disk, so it runs on a
        // thread of its own and the worker's heartbeats go on meanwhile.
        let file = path.to_path_buf();
        let hashed = tokio::task::spawn_blocking(move || hash_file(&file))
            .await
            .unwrap_or_else(|_| Err(std::io::Error::other("hashing stopped")));
        match hashed {
            Ok((hash, length)) if hash == sha256 && length == size => {}
            _ => {
                return Err(TransferError::Refused {
                    status: 0,
                    code: "changed".to_string(),
                });
            }
        }
        let (mut offset, complete) = self.held(task_id, sha256).await?;
        if complete {
            // The laptop holds it. An empty request has it recorded for this task as well, in
            // case an earlier upload stored the file and the laptop could not record it.
            return self.put(task_id, sha256, 0, 0, &[]).await.map(|_| ());
        }
        if size == 0 {
            // An empty file has no part to send; it is sent as itself.
            return self.put(task_id, sha256, 0, 0, &[]).await.map(|_| ());
        }
        while offset < size {
            let part = read_part(path, offset, PART.min(size - offset))
                .map_err(|_| TransferError::Failed("the file could not be read".to_string()))?;
            match self.put(task_id, sha256, offset, size, &part).await? {
                Some(received) => offset = received,
                None => return Ok(()),
            }
        }
        Ok(())
    }

    /// Sends one part. The laptop's byte count after it, or `None` once it is complete.
    async fn put(
        &self,
        task_id: TaskId,
        sha256: &str,
        start: u64,
        total: u64,
        part: &[u8],
    ) -> Result<Option<u64>, TransferError> {
        let range = if total == 0 {
            String::new()
        } else {
            format!(
                "Content-Range: bytes {start}-{}/{total}\r\n",
                start + part.len() as u64 - 1
            )
        };
        let head = format!(
            "PUT /v1/artifacts/{sha256}?task_id={task_id} HTTP/1.1\r\nHost: laptop\r\n{}{range}Content-Type: application/octet-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            self.auth(),
            part.len()
        );
        let answer = self.request(head, part).await?;
        let status: serde_json::Value = serde_json::from_slice(&answer.body).unwrap_or_default();
        match answer.status {
            200 if status["complete"] == true => Ok(None),
            200 | 416 => Ok(Some(status["received_bytes"].as_u64().unwrap_or(start))),
            _ => Err(refused_or_failed(&answer)),
        }
    }

    /// Fetches an artifact into `to`, in parts, and checks that its content is its name.
    pub async fn download(&self, sha256: &str, size: u64, to: &Path) -> Result<(), TransferError> {
        let mut file = File::create(to)
            .map_err(|_| TransferError::Failed("the file could not be made".to_string()))?;
        let mut offset = 0u64;
        while offset < size {
            let end = (offset + PART).min(size) - 1;
            let head = format!(
                "GET /v1/artifacts/{sha256} HTTP/1.1\r\nHost: laptop\r\n{}Range: bytes={offset}-{end}\r\nConnection: close\r\n\r\n",
                self.auth()
            );
            let answer = self.request(head, b"").await?;
            if answer.status != 200 && answer.status != 206 {
                return Err(refused_or_failed(&answer));
            }
            if answer.body.is_empty() {
                return Err(TransferError::Failed("the laptop sent nothing".to_string()));
            }
            file.write_all(&answer.body)
                .map_err(|_| TransferError::Failed("the file could not be written".to_string()))?;
            offset += answer.body.len() as u64;
        }
        drop(file);
        match hash_file(to) {
            Ok((hash, length)) if hash == sha256 && length == size => Ok(()),
            _ => {
                let _ = std::fs::remove_file(to);
                Err(TransferError::Refused {
                    status: 0,
                    code: "artifact_hash_mismatch".to_string(),
                })
            }
        }
    }
}

fn refused_or_failed(answer: &Answer) -> TransferError {
    match answer.status {
        401 | 403 | 404 | 409 | 413 | 400 => TransferError::Refused {
            status: answer.status,
            code: answer.code(),
        },
        status => TransferError::Failed(format!("the laptop answered {status}")),
    }
}

fn read_part(path: &Path, offset: u64, length: u64) -> io::Result<Vec<u8>> {
    let mut file = File::open(path)?;
    file.seek(SeekFrom::Start(offset))?;
    let mut part = Vec::with_capacity(length as usize);
    file.take(length).read_to_end(&mut part)?;
    Ok(part)
}

fn parse(raw: &[u8]) -> Option<Answer> {
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n")?;
    let text = String::from_utf8_lossy(&raw[..split]).to_string();
    let mut lines = text.lines();
    let status = lines.next()?.split(' ').nth(1)?.parse().ok()?;
    let headers = lines
        .filter_map(|line| line.split_once(':'))
        .map(|(key, value)| (key.trim().to_string(), value.trim().to_string()))
        .collect();
    Some(Answer {
        status,
        headers,
        body: raw[split + 4..].to_vec(),
    })
}
