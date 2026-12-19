//! The listener on the loopback address, with a phone that speaks to it over real TLS
//! (`docs/TEST_PLAN.md`, section 5, Gate 3: pairing, auth, revocation and the offline queue,
//! over the wire).

mod common;

use std::io::{Read, Write};
use std::net::TcpStream as StdTcpStream;
use std::sync::Arc;
use std::time::Duration;

use common::{Laptop, Phone, Wire, client_config, run, submission, temp_dir};
use geeg_protocol::messages::{
    Kind, MAX_FRAME_BYTES, TaskAccepted, TaskStateBody, WireTier, decode_base64,
};
use geeg_protocol::types::State;
use geeg_secrets::InMemoryProtector;
use geeg_transport::{Bind, DEFAULT_PORT, Identity, Listener, SESSION_PATH, TransportError};
use rustls::pki_types::ServerName;
use serde_json::json;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

// ---- the certificate ----

#[test]
fn the_certificate_is_made_once_and_kept() {
    let dir = temp_dir();
    let protector = InMemoryProtector::new();
    let first = Identity::load_or_create(&dir, &protector).unwrap();
    let again = Identity::load_or_create(&dir, &protector).unwrap();
    assert_eq!(first.fingerprint(), again.fingerprint());
    assert_eq!(first.certificate_der(), again.certificate_der());
    assert_eq!(
        first.fingerprint(),
        geeg_protocol::pairing::fingerprint(first.certificate_der()),
        "the fingerprint is SHA-256 of the certificate in DER form"
    );
    let other = Identity::load_or_create(&temp_dir(), &protector).unwrap();
    assert_ne!(
        first.fingerprint(),
        other.fingerprint(),
        "each laptop has its own"
    );
}

#[test]
fn the_certificates_key_is_on_the_disk_only_in_wrapped_form() {
    let dir = temp_dir();
    let protector = InMemoryProtector::new();
    Identity::load_or_create(&dir, &protector).unwrap();
    let key_file = std::fs::read(dir.join("geeg-harness.tlskey")).unwrap();
    // A key in the clear is a PKCS#8 structure, and every one for an elliptic curve names
    // "ecPublicKey". A wrapped one shows nothing of it.
    let ec_public_key = [0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01];
    let holds = |bytes: &[u8]| {
        bytes
            .windows(ec_public_key.len())
            .any(|w| w == ec_public_key)
    };
    assert!(!holds(&key_file), "the key file holds the key in the clear");
    let certificate = std::fs::read(dir.join("geeg-harness.cert")).unwrap();
    assert!(
        holds(&certificate),
        "the same search does find it in the certificate, which is public"
    );
    // The certificate's key is P-256, so every phone's TLS can check it.
    let p256 = [0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07];
    assert!(certificate.windows(p256.len()).any(|w| w == p256));
}

#[test]
fn a_certificate_whose_key_cannot_be_read_is_not_replaced() {
    let dir = temp_dir();
    let first = Identity::load_or_create(&dir, &InMemoryProtector::new()).unwrap();
    // Another Windows account, as far as the key file is concerned.
    let stranger = InMemoryProtector::new();
    assert_eq!(
        Identity::load_or_create(&dir, &stranger).err(),
        Some(TransportError::KeyUnreadable)
    );
    std::fs::remove_file(dir.join("geeg-harness.tlskey")).unwrap();
    assert_eq!(
        Identity::load_or_create(&dir, &stranger).err(),
        Some(TransportError::KeyUnreadable)
    );
    let kept = std::fs::read(dir.join("geeg-harness.cert")).unwrap();
    assert_eq!(kept, first.certificate_der(), "phones still pin this one");
}

// ---- TLS ----

#[test]
fn the_certificate_on_the_wire_is_the_one_whose_fingerprint_the_laptop_shows() {
    let laptop = Laptop::start();
    assert_eq!(laptop.address().ip().to_string(), "127.0.0.1");
    run(async {
        Wire::connect(laptop.address(), laptop.pin())
            .await
            .expect("a phone that pins the laptop's certificate connects");
        let mut other_pin = laptop.pin();
        other_pin[0] ^= 1;
        let refused = Wire::connect(laptop.address(), other_pin).await;
        assert!(
            refused.is_err(),
            "a phone that pins another certificate ends the connection"
        );
    });
}

#[test]
fn the_listener_refuses_tls_1_2() {
    let laptop = Laptop::start();
    // A complete TLS 1.2 ClientHello, written out by hand: the client used elsewhere in these
    // tests cannot be made to offer anything below 1.3. It names no version above 1.2.
    let mut hello = vec![
        0x16, 0x03, 0x01, 0x00, 0x47, 0x01, 0x00, 0x00, 0x43, 0x03, 0x03,
    ];
    hello.extend_from_slice(&[0x42; 32]);
    // No session id, two ECDHE suites, no compression.
    hello.extend_from_slice(&[0x00, 0x00, 0x04, 0xc0, 0x2f, 0xc0, 0x2b, 0x01, 0x00]);
    // Extensions: the P-256 group, uncompressed points, and ECDSA with SHA-256.
    hello.extend_from_slice(&[0x00, 0x16]);
    hello.extend_from_slice(&[0x00, 0x0a, 0x00, 0x04, 0x00, 0x02, 0x00, 0x17]);
    hello.extend_from_slice(&[0x00, 0x0b, 0x00, 0x02, 0x01, 0x00]);
    hello.extend_from_slice(&[0x00, 0x0d, 0x00, 0x04, 0x00, 0x02, 0x04, 0x03]);
    assert_eq!(hello.len(), 5 + 0x47);

    let mut stream = StdTcpStream::connect(laptop.address()).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(10)))
        .unwrap();
    stream.write_all(&hello).unwrap();
    let mut answer = Vec::new();
    let _ = stream.read_to_end(&mut answer);
    // A fatal alert that says the version is not supported, and no handshake.
    assert_eq!(
        answer,
        [0x15, 0x03, 0x03, 0x00, 0x02, 0x02, 70],
        "{answer:02x?}"
    );
}

#[test]
fn only_the_session_path_is_served() {
    let laptop = Laptop::start();
    run(async {
        let tcp = tokio::net::TcpStream::connect(laptop.address())
            .await
            .unwrap();
        let connector = tokio_rustls::TlsConnector::from(client_config(laptop.pin()));
        let name = ServerName::try_from("127.0.0.1").unwrap();
        let mut tls = connector.connect(name, tcp).await.unwrap();
        let (_, session) = tls.get_ref();
        assert_eq!(
            session.protocol_version(),
            Some(rustls::ProtocolVersion::TLSv1_3)
        );
        tls.write_all(b"GET /v1/tasks HTTP/1.1\r\nHost: laptop\r\nConnection: close\r\n\r\n")
            .await
            .unwrap();
        let mut answer = String::new();
        let _ = tls.read_to_string(&mut answer).await;
        assert!(answer.starts_with("HTTP/1.1 404"), "{answer}");

        // The session path without a WebSocket upgrade is not a way in either.
        let tcp = tokio::net::TcpStream::connect(laptop.address())
            .await
            .unwrap();
        let name = ServerName::try_from("127.0.0.1").unwrap();
        let mut tls = connector.connect(name, tcp).await.unwrap();
        let request =
            format!("GET {SESSION_PATH} HTTP/1.1\r\nHost: laptop\r\nConnection: close\r\n\r\n");
        tls.write_all(request.as_bytes()).await.unwrap();
        let mut answer = String::new();
        let _ = tls.read_to_string(&mut answer).await;
        assert!(answer.starts_with("HTTP/1.1 4"), "{answer}");
    });
}

#[test]
fn a_port_that_is_taken_is_reported_and_no_other_is_picked() {
    let laptop = Laptop::start();
    let port = laptop.address().port();
    let dir = temp_dir();
    let protector = InMemoryProtector::new();
    let identity = Identity::load_or_create(&dir, &protector).unwrap();
    let second = Listener::start(laptop.core.clone(), &identity, Bind::Loopback(port));
    assert_eq!(second.err(), Some(TransportError::PortTaken { port }));
    assert_eq!(DEFAULT_PORT, 47611);
    // The fingerprint the core uses is still the first listener's.
    run(async {
        Wire::connect(laptop.address(), laptop.pin()).await.unwrap();
    });
}

// ---- a phone, over the wire ----

#[test]
fn a_phone_pairs_signs_in_sends_a_task_and_is_told_how_it_went() {
    let laptop = Laptop::start();
    let phone = Phone::new(0x11);
    run(async {
        let done = phone.pair(&laptop).await;
        assert_eq!(done.device_id, phone.id);
        assert_eq!(done.tier, WireTier::Personal);

        let (mut wire, welcome) = phone.sign_in(&laptop).await;
        assert_eq!(welcome.tier, WireTier::Personal);
        assert_eq!(decode_base64(&welcome.session_token).unwrap().len(), 32);
        assert!(laptop.core.call(|engine, _| engine.devices())[0].online);

        wire.send(
            "heartbeat",
            json!({ "free_slots": 0, "leases": [], "battery_pct": 71 }),
        )
        .await;
        wire.until(Kind::HeartbeatAck).await;

        let msg_id = wire
            .send("task.submit", submission("n30-1", "say hello fake:run=1s"))
            .await;
        let (accepted, _) = wire.until(Kind::TaskAccepted).await;
        assert_eq!(accepted.re, Some(msg_id));
        let accepted: TaskAccepted = accepted.body_as().unwrap();
        assert!(!accepted.duplicate);
        let (ack, _) = wire.until(Kind::Ack).await;
        assert_eq!(ack.re, Some(msg_id));

        // The states come by themselves, and the last one carries the result's summary.
        let mut seen = Vec::new();
        loop {
            let (frame, _) = wire.until(Kind::TaskState).await;
            wire.ack(&frame).await;
            let state: TaskStateBody = frame.body_as().unwrap();
            assert_eq!(state.task_id, accepted.task_id);
            seen.push(state.state);
            if state.state == State::Succeeded {
                assert!(state.summary.is_some());
                break;
            }
        }
        assert!(seen.contains(&State::Running), "{seen:?}");
        let shown = laptop
            .core
            .call(|engine, _| engine.task(accepted.task_id))
            .unwrap();
        assert_eq!(shown.state, State::Succeeded);
        assert_eq!(shown.origin_device_id, Some(phone.id.clone()));
    });
}

#[test]
fn an_unknown_device_is_told_not_paired_and_the_connection_closes() {
    let laptop = Laptop::start();
    let stranger = Phone::new(0x33);
    run(async {
        let mut wire = Wire::connect(laptop.address(), laptop.pin()).await.unwrap();
        wire.send(
            "hello",
            json!({ "device_id": stranger.id.as_str(), "versions": [1], "program": "bridge", "program_version": "0.1.0" }),
        )
        .await;
        let answer = wire.next().await.expect("one answer");
        assert_eq!(answer.kind(), Some(Kind::Error));
        assert_eq!(answer.body["code"], "not_paired");
        assert!(wire.closes().await, "and nothing more");
    });
}

#[test]
fn text_that_is_not_a_frame_and_messages_that_are_too_large_end_a_new_connection() {
    let laptop = Laptop::start();
    run(async {
        let mut wire = Wire::connect(laptop.address(), laptop.pin()).await.unwrap();
        wire.send_text("hello?".to_string()).await;
        let answer = wire.next().await.unwrap();
        assert_eq!(answer.body["code"], "bad_message");
        assert!(wire.closes().await);

        let mut wire = Wire::connect(laptop.address(), laptop.pin()).await.unwrap();
        // The laptop may hang up while the message is still on its way.
        wire.try_send_text("x".repeat(MAX_FRAME_BYTES + 1024)).await;
        assert!(
            wire.closes().await,
            "a message over the limit is not read: the connection ends"
        );
    });
}

#[test]
fn unpairing_on_the_laptop_tells_the_phone_and_closes_its_connection() {
    let laptop = Laptop::start();
    let phone = Phone::new(0x11);
    run(async {
        phone.pair(&laptop).await;
        let (mut wire, _) = phone.sign_in(&laptop).await;
        laptop
            .core
            .call(|engine, now| engine.unpair_device(now, &phone.id, Some("Sold.")))
            .unwrap();
        let told = wire.next().await.expect("the phone is told");
        assert_eq!(told.kind(), Some(Kind::Unpair));
        assert_eq!(told.body["reason"], "Sold.");
        assert!(wire.closes().await);

        // The next hello is refused.
        let mut wire = Wire::connect(laptop.address(), laptop.pin()).await.unwrap();
        wire.send(
            "hello",
            json!({ "device_id": phone.id.as_str(), "versions": [1], "program": "bridge", "program_version": "0.1.0" }),
        )
        .await;
        assert_eq!(wire.next().await.unwrap().body["code"], "not_paired");
        assert!(wire.closes().await);
    });
}

#[test]
fn what_happened_while_the_phone_was_away_arrives_once_when_it_is_back() {
    let laptop = Laptop::start();
    let phone = Phone::new(0x11);
    run(async {
        phone.pair(&laptop).await;
        let (mut wire, _) = phone.sign_in(&laptop).await;
        wire.send("task.submit", submission("n30-1", "say hello fake:run=1s"))
            .await;
        let accepted: TaskAccepted = wire.until(Kind::TaskAccepted).await.0.body_as().unwrap();
        // The phone drops off the network without a goodbye.
        drop(wire);

        let task = accepted.task_id;
        for _ in 0..100 {
            let state = laptop
                .core
                .call(|engine, _| engine.task(task))
                .unwrap()
                .state;
            if state == State::Succeeded {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        assert!(!laptop.core.call(|engine, _| engine.devices())[0].online);

        // A repeated delivery of the same task, as the phone's outbox would send it again.
        let (mut wire, _) = phone.sign_in(&laptop).await;
        let (waiting, _) = wire.until(Kind::TaskState).await;
        let state: TaskStateBody = waiting.body_as().unwrap();
        assert_eq!(state.task_id, task);
        assert_eq!(
            state.state,
            State::Succeeded,
            "only the newest state waited"
        );
        assert!(waiting.age_ms.is_some());
        wire.ack(&waiting).await;

        wire.send("task.submit", submission("n30-1", "say hello fake:run=1s"))
            .await;
        let again: TaskAccepted = wire.until(Kind::TaskAccepted).await.0.body_as().unwrap();
        assert_eq!(again.task_id, task);
        assert!(again.duplicate, "a task submitted twice is one task");

        // Nothing is sent again once it was acknowledged.
        wire.send("sync.request", json!({})).await;
        let (_, on_the_way) = wire.until(Kind::SyncSnapshot).await;
        assert!(
            on_the_way
                .iter()
                .all(|frame| frame.kind() != Some(Kind::TaskState)),
            "{on_the_way:?}"
        );
    });
}

#[test]
fn a_restarted_laptop_keeps_its_certificate_and_its_phones() {
    let laptop = Laptop::start();
    let phone = Phone::new(0x11);
    let pin = laptop.pin();
    run(async {
        phone.pair(&laptop).await;
        let (mut wire, _) = phone.sign_in(&laptop).await;
        wire.send("heartbeat", json!({ "free_slots": 0, "leases": [] }))
            .await;
        wire.until(Kind::HeartbeatAck).await;
    });
    let (dir, protector) = laptop.stop();

    let laptop = Laptop::start_in(dir, protector);
    assert_eq!(laptop.pin(), pin, "the phone's pin still fits");
    run(async {
        let (_wire, welcome) = phone.sign_in(&laptop).await;
        assert_eq!(welcome.tier, WireTier::Personal);
    });
}

#[test]
fn a_stopped_listener_takes_no_connections_and_its_phones_go_offline() {
    let laptop = Laptop::start();
    let phone = Phone::new(0x11);
    let address = laptop.address();
    let pin = laptop.pin();
    let core: Arc<geeg_core::Runtime> = laptop.core.clone();
    run(async {
        phone.pair(&laptop).await;
        let (_wire, _) = phone.sign_in(&laptop).await;
        assert!(core.call(|engine, _| engine.devices())[0].online);
    });
    let Laptop { listener, .. } = laptop;
    listener.stop();
    assert!(
        !core.call(|engine, _| engine.devices())[0].online,
        "a connection that ends with the listener is a connection that closed"
    );
    run(async {
        assert!(Wire::connect(address, pin).await.is_err());
    });
    core.shutdown();
}

// ---- found by the review ----

#[test]
fn connections_that_say_nothing_do_not_keep_phones_out() {
    use geeg_transport::Limits;
    let laptop = Laptop::start_with(Limits {
        slow: Duration::from_millis(400),
        connections: 3,
        ..Limits::default()
    });
    run(async {
        // Three connections finish the TLS handshake and then say nothing.
        let connector = tokio_rustls::TlsConnector::from(client_config(laptop.pin()));
        let mut idle = Vec::new();
        for _ in 0..3 {
            let tcp = tokio::net::TcpStream::connect(laptop.address())
                .await
                .unwrap();
            let name = ServerName::try_from("127.0.0.1").unwrap();
            idle.push(connector.connect(name, tcp).await.unwrap());
        }
        // While they hold every place, a phone is turned away.
        assert!(Wire::connect(laptop.address(), laptop.pin()).await.is_err());

        // The laptop does not wait for them for ever: their places come free.
        tokio::time::sleep(Duration::from_millis(1_200)).await;
        let mut wire = Wire::connect(laptop.address(), laptop.pin())
            .await
            .expect("a phone gets in once the silent connections were closed");
        wire.send_text("hello?".to_string()).await;
        assert_eq!(wire.next().await.unwrap().body["code"], "bad_message");
        // And the silent ones were closed by the laptop.
        let mut buffer = [0u8; 8];
        let read = tokio::time::timeout(Duration::from_secs(2), idle[0].read(&mut buffer)).await;
        assert!(matches!(read, Ok(Ok(0)) | Ok(Err(_))), "{read:?}");
    });
}
