//! Shared by the listener's tests: a laptop on the loopback address with a throwaway data
//! folder, and a phone that speaks to it over a real TLS connection, trusting one fingerprint.
#![allow(dead_code)]

use std::fs;
use std::future::Future;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use futures_util::{SinkExt, StreamExt};
use geeg_core::{Engine, Options, Paths, Runtime};
use geeg_device_registry::proof_message;
use geeg_protocol::messages::{
    Challenge, Frame, Kind, PairDone, PairReady, Welcome, WireTier, decode_base64, encode_base64,
};
use geeg_protocol::pairing;
use geeg_protocol::types::DeviceId;
use geeg_secrets::InMemoryProtector;
use geeg_transport::{Bind, Identity, Limits, Listener, SESSION_PATH};
use p256::ecdsa::signature::Signer;
use p256::ecdsa::{Signature, SigningKey};
use p256::pkcs8::EncodePublicKey;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{DigitallySignedStruct, SignatureScheme};
use serde_json::{Value, json};
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{Connector, MaybeTlsStream, WebSocketStream};
use uuid::Uuid;

pub fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-transport-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis() as i64)
}

#[allow(deprecated)]
pub fn provider() -> Arc<CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

/// A laptop: the core on the real clock with the fake device, and its listener on a free port
/// of the loopback address.
pub struct Laptop {
    pub dir: PathBuf,
    pub core: Arc<Runtime>,
    pub listener: Listener,
    pub protector: Arc<InMemoryProtector>,
}

impl Laptop {
    pub fn start() -> Laptop {
        Laptop::start_in(temp_dir(), Arc::new(InMemoryProtector::new()))
    }

    /// With other limits than the listener's own, so a test need not wait ten seconds.
    pub fn start_with(limits: Limits) -> Laptop {
        Laptop::start_limited(temp_dir(), Arc::new(InMemoryProtector::new()), limits, true)
    }

    pub fn start_in(dir: PathBuf, protector: Arc<InMemoryProtector>) -> Laptop {
        Laptop::start_limited(dir, protector, Limits::default(), true)
    }

    /// Without the built-in fake device, so that only phones run tasks.
    pub fn start_bare() -> Laptop {
        Laptop::start_limited(
            temp_dir(),
            Arc::new(InMemoryProtector::new()),
            Limits::default(),
            false,
        )
    }

    fn start_limited(
        dir: PathBuf,
        protector: Arc<InMemoryProtector>,
        limits: Limits,
        fake_device: bool,
    ) -> Laptop {
        let engine = Engine::open(
            &Paths::in_dir(&dir),
            protector.as_ref(),
            Options {
                fake_device,
                ..Options::default()
            },
            now_ms(),
        )
        .unwrap();
        let core = Arc::new(Runtime::new(engine, now_ms));
        core.start_ticker(Duration::from_millis(50));
        let identity = Identity::load_or_create(&dir, protector.as_ref()).unwrap();
        let listener =
            Listener::start_with(core.clone(), &identity, Bind::Loopback(0), limits).unwrap();
        Laptop {
            dir,
            core,
            listener,
            protector,
        }
    }

    pub fn address(&self) -> SocketAddr {
        self.listener.local_addr()
    }

    pub fn pin(&self) -> [u8; 32] {
        self.listener.fingerprint()
    }

    /// Stops the listener and the core, and gives back what a restart needs.
    pub fn stop(self) -> (PathBuf, Arc<InMemoryProtector>) {
        let Laptop {
            dir,
            core,
            listener,
            protector,
        } = self;
        listener.stop();
        core.shutdown();
        drop(core);
        (dir, protector)
    }
}

/// Runs a test's own side on a small runtime. The laptop's listener has its own, and must be
/// started and stopped outside this.
pub fn run<F: Future>(test: F) -> F::Output {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(test)
}

/// Trusts exactly one certificate: the one with this fingerprint. This is what the bridge does.
#[derive(Debug)]
struct Pinned {
    pin: [u8; 32],
    provider: Arc<CryptoProvider>,
}

impl ServerCertVerifier for Pinned {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        if pairing::fingerprint(end_entity.as_ref()) == self.pin {
            Ok(ServerCertVerified::assertion())
        } else {
            Err(rustls::Error::General(
                "the certificate does not match the pin".to_string(),
            ))
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

pub fn client_config(pin: [u8; 32]) -> Arc<rustls::ClientConfig> {
    let provider = provider();
    let config = rustls::ClientConfig::builder_with_provider(provider.clone())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .unwrap()
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(Pinned { pin, provider }))
        .with_no_client_auth();
    Arc::new(config)
}

/// One WebSocket connection of a phone.
pub struct Wire {
    socket: WebSocketStream<MaybeTlsStream<TcpStream>>,
}

impl Wire {
    /// Connects, trusting only the certificate with this fingerprint.
    pub async fn connect(address: SocketAddr, pin: [u8; 32]) -> Result<Wire, String> {
        let url = format!("wss://{address}{SESSION_PATH}");
        let connected = tokio_tungstenite::connect_async_tls_with_config(
            url,
            None,
            false,
            Some(Connector::Rustls(client_config(pin))),
        );
        match tokio::time::timeout(Duration::from_secs(10), connected).await {
            Ok(Ok((socket, _))) => Ok(Wire { socket }),
            Ok(Err(error)) => Err(error.to_string()),
            Err(_) => Err("no connection within 10 seconds".to_string()),
        }
    }

    pub async fn send(&mut self, kind: &str, body: Value) -> Uuid {
        let id = Uuid::new_v4();
        self.send_text(
            json!({ "v": 1, "type": kind, "msg_id": id.to_string(), "body": body }).to_string(),
        )
        .await;
        id
    }

    pub async fn send_text(&mut self, text: String) {
        self.socket.send(Message::Text(text.into())).await.unwrap();
    }

    /// Sends, and says whether the laptop took all of it.
    pub async fn try_send_text(&mut self, text: String) -> bool {
        self.socket.send(Message::Text(text.into())).await.is_ok()
    }

    pub async fn ack(&mut self, frame: &Frame) {
        let text = json!({ "v": 1, "type": "ack", "msg_id": Uuid::new_v4().to_string(), "re": frame.msg_id.to_string(), "body": {} });
        self.send_text(text.to_string()).await;
    }

    /// The next frame, or `None` when the laptop closed the connection.
    pub async fn next(&mut self) -> Option<Frame> {
        loop {
            let message = tokio::time::timeout(Duration::from_secs(15), self.socket.next())
                .await
                .expect("the laptop said nothing for 15 seconds");
            match message {
                Some(Ok(Message::Text(text))) => {
                    return Some(
                        Frame::parse(text.as_str()).expect("the laptop sent a valid frame"),
                    );
                }
                Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
                Some(Ok(Message::Close(_))) | Some(Err(_)) | None => return None,
                Some(Ok(other)) => panic!("unexpected message: {other:?}"),
            }
        }
    }

    /// The next frame of this kind. Frames of other kinds on the way are returned as well.
    pub async fn until(&mut self, kind: Kind) -> (Frame, Vec<Frame>) {
        let mut others = Vec::new();
        loop {
            let frame = self
                .next()
                .await
                .unwrap_or_else(|| panic!("the connection closed before {kind}; got {others:?}"));
            if frame.kind() == Some(kind) {
                return (frame, others);
            }
            others.push(frame);
        }
    }

    /// True when the laptop closes the connection without sending another frame.
    pub async fn closes(&mut self) -> bool {
        self.next().await.is_none()
    }
}

/// A phone's identity, and the program it runs: the bridge, or a worker.
pub struct Phone {
    pub key: SigningKey,
    pub public_key: Vec<u8>,
    pub id: DeviceId,
    pub program: &'static str,
}

impl Phone {
    pub fn new(seed: u8) -> Phone {
        let key = SigningKey::from_slice(&[seed; 32]).unwrap();
        let public_key = key
            .verifying_key()
            .to_public_key_der()
            .unwrap()
            .as_bytes()
            .to_vec();
        let id = DeviceId::from_public_key(&public_key);
        Phone {
            key,
            public_key,
            id,
            program: "bridge",
        }
    }

    /// A worker phone, paired as a worker.
    pub fn worker(seed: u8) -> Phone {
        Phone {
            program: "worker",
            ..Phone::new(seed)
        }
    }

    fn tier(&self) -> WireTier {
        if self.program == "worker" {
            WireTier::Worker
        } else {
            WireTier::Personal
        }
    }

    pub fn manifest(&self) -> Value {
        json!({
            "device_id": self.id.as_str(),
            "display_name": "N30",
            "model": "CPH2513",
            "android_version": "14",
            "sdk_int": 34,
            "program": self.program,
            "app_version": "0.1.0",
            "key_storage": "keystore",
            "capabilities": { "shell": self.program == "worker", "display": { "present": true }, "network": ["wifi"] },
            "limits": { "concurrent_tasks": if self.program == "worker" { 1 } else { 0 }, "max_artifact_bytes": 1000000 }
        })
    }

    /// Pairs with the laptop over the wire, with the owner confirming on both sides.
    pub async fn pair(&self, laptop: &Laptop) -> PairDone {
        let pin = laptop.pin();
        let code = laptop
            .core
            .call(|engine, now| engine.open_pairing(now, self.tier()))
            .unwrap()
            .code;
        let mut wire = Wire::connect(laptop.address(), pin).await.unwrap();
        wire.send(
            "pair.start",
            json!({ "public_key": encode_base64(&self.public_key), "manifest": self.manifest() }),
        )
        .await;
        let ready: PairReady = wire.until(Kind::PairReady).await.0.body_as().unwrap();
        let shown = laptop
            .core
            .call(|engine, now| engine.pairing(now))
            .unwrap()
            .check_string
            .unwrap();
        assert_eq!(
            shown,
            pairing::check_string(&pin, &self.public_key, &code),
            "both screens show the same six digits"
        );
        laptop
            .core
            .call(|engine, now| engine.confirm_pairing(now))
            .unwrap();
        wire.until(Kind::PairLaptopConfirmed).await;
        let hash =
            pairing::keyed_hash(&pin, &self.public_key, &code, &ready.pairing_id.to_string());
        let hash: String = hash.iter().map(|byte| format!("{byte:02x}")).collect();
        wire.send(
            "pair.confirm",
            json!({ "pairing_id": ready.pairing_id, "keyed_hash": hash }),
        )
        .await;
        let done: PairDone = wire.until(Kind::PairDone).await.0.body_as().unwrap();
        assert!(
            wire.closes().await,
            "the laptop closes the pairing connection"
        );
        done
    }

    /// Opens a session over the wire.
    pub async fn sign_in(&self, laptop: &Laptop) -> (Wire, Welcome) {
        let pin = laptop.pin();
        let mut wire = Wire::connect(laptop.address(), pin).await.unwrap();
        wire.send(
            "hello",
            json!({ "device_id": self.id.as_str(), "versions": [1], "program": self.program, "program_version": "0.1.0" }),
        )
        .await;
        let challenge: Challenge = wire.until(Kind::Challenge).await.0.body_as().unwrap();
        let nonce: [u8; 32] = decode_base64(&challenge.nonce).unwrap().try_into().unwrap();
        let signature: Signature =
            self.key
                .sign(&proof_message(&nonce, &pin, &self.id, challenge.version));
        wire.send(
            "proof",
            json!({ "signature": encode_base64(signature.to_der().as_bytes()), "manifest": self.manifest() }),
        )
        .await;
        let welcome: Welcome = wire.until(Kind::Welcome).await.0.body_as().unwrap();
        (wire, welcome)
    }
}

pub fn submission(key: &str, goal: &str) -> Value {
    json!({
        "idempotency_key": key,
        "kind": "work",
        "task_class": "probe.test",
        "sensitivity": "personal",
        "goal": goal,
        "inputs": { "action": "probe", "input_artifacts": [] },
        "required_capabilities": [{ "name": "shell" }]
    })
}
