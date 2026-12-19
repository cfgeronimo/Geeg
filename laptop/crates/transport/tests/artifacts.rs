//! Artifacts over HTTPS on the listener's port, with a worker phone that holds a lease
//! (`docs/TEST_PLAN.md`, section 5, Gate 4: "Artifact integrity"): sending in parts, going on
//! after a break, a wrong hash refused and audited, a size limit, a fetch checked.

mod common;

use common::{Laptop, Phone, Wire, client_config, run};
use geeg_core::NewTask;
use geeg_protocol::messages::{Kind, TaskOffer, encode_base64};
use geeg_protocol::types::{State, TaskId};
use geeg_storage::sha256_hex;
use rustls::pki_types::ServerName;
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use uuid::Uuid;

/// One HTTPS request on its own connection; the answer's status, headers and body.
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

    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap_or(Value::Null)
    }
}

async fn request(laptop: &Laptop, head: &str, body: &[u8]) -> Answer {
    let tcp = tokio::net::TcpStream::connect(laptop.address())
        .await
        .unwrap();
    let connector = tokio_rustls::TlsConnector::from(client_config(laptop.pin()));
    let name = ServerName::try_from("127.0.0.1").unwrap();
    let mut tls = connector.connect(name, tcp).await.unwrap();
    tls.write_all(head.as_bytes()).await.unwrap();
    tls.write_all(body).await.unwrap();
    let mut raw = Vec::new();
    let _ = tls.read_to_end(&mut raw).await;
    let split = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .expect("an HTTP answer");
    let text = String::from_utf8_lossy(&raw[..split]).to_string();
    let mut lines = text.lines();
    let status: u16 = lines
        .next()
        .unwrap()
        .split(' ')
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    let headers = lines
        .filter_map(|line| line.split_once(':'))
        .map(|(key, value)| (key.trim().to_string(), value.trim().to_string()))
        .collect();
    Answer {
        status,
        headers,
        body: raw[split + 4..].to_vec(),
    }
}

fn auth(token: &[u8]) -> String {
    format!("Authorization: Bearer {}\r\n", encode_base64(token))
}

async fn put(
    laptop: &Laptop,
    token: Option<&[u8]>,
    sha: &str,
    task: Option<TaskId>,
    part: &[u8],
    start: u64,
    total: u64,
) -> Answer {
    let query = task.map_or(String::new(), |id| format!("?task_id={id}"));
    let head = format!(
        "PUT /v1/artifacts/{sha}{query} HTTP/1.1\r\nHost: laptop\r\n{}Content-Type: text/plain\r\nContent-Range: bytes {start}-{}/{total}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        token.map(auth).unwrap_or_default(),
        start + part.len() as u64 - 1,
        part.len()
    );
    request(laptop, &head, part).await
}

async fn head(laptop: &Laptop, token: &[u8], sha: &str, task: TaskId) -> Answer {
    let head = format!(
        "HEAD /v1/artifacts/{sha}?task_id={task} HTTP/1.1\r\nHost: laptop\r\n{}Connection: close\r\n\r\n",
        auth(token)
    );
    request(laptop, &head, b"").await
}

async fn get(laptop: &Laptop, token: &[u8], sha: &str, range: Option<&str>) -> Answer {
    let range = range.map_or(String::new(), |r| format!("Range: bytes={r}\r\n"));
    let head = format!(
        "GET /v1/artifacts/{sha} HTTP/1.1\r\nHost: laptop\r\n{}{range}Connection: close\r\n\r\n",
        auth(token)
    );
    request(laptop, &head, b"").await
}

/// A worker that is paired, signed in, and holds the lease of a task that must produce
/// `report.txt`. Returns its connection, its token and the offer it claimed.
async fn worker_with_a_lease(laptop: &Laptop) -> (Wire, Vec<u8>, TaskOffer) {
    let worker = Phone::worker(0x44);
    worker.pair(laptop).await;
    let (mut wire, welcome) = worker.sign_in(laptop).await;
    assert_eq!(welcome.limits.max_artifact_bytes, 1_000_000);
    let token = geeg_protocol::messages::decode_base64(&welcome.session_token).unwrap();
    laptop
        .core
        .call(|engine, now| {
            engine.create_task(
                now,
                NewTask {
                    goal: "write a report".to_string(),
                    idempotency_key: Uuid::new_v4().to_string(),
                    worker: true,
                    command: Some("uname -a > report.txt".to_string()),
                    collect: vec!["report.txt".to_string()],
                    ..NewTask::default()
                },
            )
        })
        .unwrap();
    let offer: TaskOffer = wire.until(Kind::TaskOffer).await.0.body_as().unwrap();
    wire.send(
        "task.claim",
        json!({ "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id }),
    )
    .await;
    (wire, token, offer)
}

fn state_of(laptop: &Laptop, id: TaskId) -> State {
    laptop
        .core
        .call(|engine, _| engine.task(id))
        .map(|task| task.state)
        .unwrap()
}

#[test]
fn an_artifact_goes_up_in_parts_goes_on_after_a_break_and_comes_back_whole() {
    let laptop = Laptop::start_bare();
    run(async {
        let (mut wire, token, offer) = worker_with_a_lease(&laptop).await;
        let content = b"Linux localhost 6.1.0 aarch64 Android\n";
        let sha = sha256_hex(content);
        let total = content.len() as u64;
        let task = Some(offer.task_id);
        // Wait for the claim to land before sending.
        for _ in 0..50 {
            if state_of(&laptop, offer.task_id) == State::Running {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }

        let first = put(&laptop, Some(&token), &sha, task, &content[..10], 0, total).await;
        assert_eq!(
            first.status,
            200,
            "{}",
            String::from_utf8_lossy(&first.body)
        );
        assert_eq!(first.json()["received_bytes"], 10);
        assert_eq!(first.json()["complete"], false);

        // The connection broke here. The worker asks where to go on.
        let held = head(&laptop, &token, &sha, offer.task_id).await;
        assert_eq!(held.status, 200);
        assert_eq!(held.header("x-geeg-received-bytes"), Some("10"));
        assert_eq!(held.header("x-geeg-complete"), Some("false"));

        // A part that does not follow is refused, with where to go on.
        let skipped = put(&laptop, Some(&token), &sha, task, &content[20..], 20, total).await;
        assert_eq!(skipped.status, 416);
        assert_eq!(skipped.json()["received_bytes"], 10);

        let rest = put(&laptop, Some(&token), &sha, task, &content[10..], 10, total).await;
        assert_eq!(rest.status, 200);
        assert_eq!(rest.json()["complete"], true);

        let whole = get(&laptop, &token, &sha, None).await;
        assert_eq!(
            whole.status, 403,
            "a worker fetches only the inputs of its tasks"
        );

        // The result names the artifact, and settles the task.
        let id = wire
            .send(
                "task.result",
                json!({
                    "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id,
                    "outcome": "succeeded", "exit_code": 0, "summary": "done", "run_ms": 12,
                    "artifacts": [{ "name": "report.txt", "sha256": sha, "size_bytes": total, "media_type": "text/plain" }]
                }),
            )
            .await;
        let (ack, _) = wire.until(Kind::Ack).await;
        assert_eq!(ack.re, Some(id));
        assert_eq!(state_of(&laptop, offer.task_id), State::Succeeded);
        let artifacts = laptop
            .core
            .call(|engine, _| engine.task_artifacts(offer.task_id))
            .unwrap();
        assert_eq!(artifacts.len(), 1);
        assert_eq!(artifacts[0].sha256, sha);
        assert_eq!(artifacts[0].media_type.as_deref(), Some("text/plain"));
        let audited = laptop.core.call(|engine, _| {
            engine
                .database()
                .audit_after(0, 10_000)
                .unwrap()
                .into_iter()
                .filter(|row| row.action == "artifact.received")
                .count()
        });
        assert_eq!(audited, 1);
    });
}

#[test]
fn an_artifact_whose_content_is_not_its_name_is_refused_deleted_and_audited() {
    let laptop = Laptop::start_bare();
    run(async {
        let (_wire, token, offer) = worker_with_a_lease(&laptop).await;
        for _ in 0..50 {
            if state_of(&laptop, offer.task_id) == State::Running {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }
        let promised = sha256_hex(b"the report as it should be");
        let sent = b"something else entirely!!!";
        let answer = put(
            &laptop,
            Some(&token),
            &promised,
            Some(offer.task_id),
            sent,
            0,
            sent.len() as u64,
        )
        .await;
        assert_eq!(answer.status, 409);
        assert_eq!(answer.json()["code"], "artifact_hash_mismatch");
        let held = head(&laptop, &token, &promised, offer.task_id).await;
        assert_eq!(held.header("x-geeg-received-bytes"), Some("0"));
        let refusals = laptop.core.call(|engine, _| {
            engine
                .database()
                .audit_after(0, 10_000)
                .unwrap()
                .into_iter()
                .filter(|row| row.action == "artifact.refused")
                .count()
        });
        assert_eq!(refusals, 1);
    });
}

#[test]
fn an_artifact_larger_than_the_phone_may_send_is_refused_before_a_byte_is_kept() {
    let laptop = Laptop::start_bare();
    run(async {
        let (_wire, token, offer) = worker_with_a_lease(&laptop).await;
        for _ in 0..50 {
            if state_of(&laptop, offer.task_id) == State::Running {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }
        let sha = sha256_hex(b"x");
        let answer = put(
            &laptop,
            Some(&token),
            &sha,
            Some(offer.task_id),
            b"x",
            0,
            2_000_000,
        )
        .await;
        assert_eq!(answer.status, 413);
        assert_eq!(answer.json()["code"], "artifact_too_large");
        assert_eq!(
            head(&laptop, &token, &sha, offer.task_id)
                .await
                .header("x-geeg-received-bytes"),
            Some("0")
        );
    });
}

#[test]
fn a_request_without_the_session_token_or_with_another_is_refused() {
    let laptop = Laptop::start_bare();
    run(async {
        let sha = sha256_hex(b"x");
        let none = put(&laptop, None, &sha, None, b"x", 0, 1).await;
        assert_eq!(none.status, 401);
        assert_eq!(none.json()["code"], "not_paired");
        let stranger = put(&laptop, Some(&[7u8; 32]), &sha, None, b"x", 0, 1).await;
        assert_eq!(stranger.status, 401);

        // A worker with no lease may send nothing.
        let worker = Phone::worker(0x45);
        worker.pair(&laptop).await;
        let (_wire, welcome) = worker.sign_in(&laptop).await;
        let token = geeg_protocol::messages::decode_base64(&welcome.session_token).unwrap();
        let idle = put(
            &laptop,
            Some(&token),
            &sha,
            Some(TaskId(Uuid::new_v4())),
            b"x",
            0,
            1,
        )
        .await;
        assert_eq!(idle.status, 403);
        assert_eq!(idle.json()["code"], "policy_blocked");
        // An upload names its task.
        let anonymous = put(&laptop, Some(&token), &sha, None, b"x", 0, 1).await;
        assert_eq!(anonymous.status, 400);
        assert_eq!(anonymous.json()["code"], "bad_message");
        // And a name that is not a hash names no file.
        let bad = put(
            &laptop,
            Some(&token),
            "..%2Fgeeg-harness.db",
            None,
            b"x",
            0,
            1,
        )
        .await;
        assert!(
            bad.status == 400 || bad.status == 403 || bad.status == 404,
            "{}",
            bad.status
        );
    });
}
