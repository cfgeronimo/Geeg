//! Pairing (`docs/PROTOCOL.md`, section 3; `docs/TEST_PLAN.md`, Gate 3, "Pairing").

mod common;

use std::collections::BTreeSet;

use common::{key, manifest_for, public_der, to_hex, vector};
use geeg_device_registry::{CODE_LIFETIME_MS, Code, Desk, PairingError, Stage};
use geeg_protocol::messages::WireTier;
use geeg_protocol::pairing::{self, CODE_ALPHABET, CODE_LENGTH};
use serde_json::{Value, json};
use uuid::Uuid;

const T0: i64 = 1_797_600_000_000;

fn pairing_id(text: &str) -> Uuid {
    Uuid::parse_str(text).unwrap()
}

/// A desk with the first vector's code on it, and that vector.
fn desk_with_vector() -> (Desk, common::Vector) {
    let v = vector(0);
    let mut desk = Desk::default();
    desk.open(T0, WireTier::Personal, Code::from_text(&v.code).unwrap())
        .unwrap();
    (desk, v)
}

/// Brings the desk to the point where the phone may confirm.
fn compared_and_confirmed(desk: &mut Desk, v: &common::Vector) -> Uuid {
    let id = pairing_id(&v.pairing_id);
    desk.start(
        T0 + 1_000,
        &v.fingerprint,
        &v.public_key,
        &manifest_for(&v.public_key),
        id,
    )
    .unwrap();
    assert_eq!(desk.confirm_on_laptop(T0 + 2_000).unwrap(), id);
    id
}

#[test]
fn the_desk_computes_the_check_string_and_accepts_the_keyed_hash_of_the_fixed_vector() {
    let (mut desk, v) = desk_with_vector();
    assert_eq!(desk.current(T0).unwrap().stage(), Stage::Waiting);

    let id = pairing_id(&v.pairing_id);
    let candidate = desk
        .start(
            T0 + 1_000,
            &v.fingerprint,
            &v.public_key,
            &manifest_for(&v.public_key),
            id,
        )
        .unwrap();
    assert_eq!(candidate.check_string, v.check_string);
    assert_eq!(candidate.pairing_id, id);
    assert_eq!(
        candidate.device_id.as_str(),
        pairing::device_id(&v.public_key)
    );
    assert_eq!(desk.current(T0 + 1_000).unwrap().stage(), Stage::Compare);

    assert_eq!(desk.confirm_on_laptop(T0 + 2_000).unwrap(), id);
    assert_eq!(desk.current(T0 + 2_000).unwrap().stage(), Stage::Confirmed);

    let paired = desk.finish(T0 + 3_000, id, &v.keyed_hash).unwrap();
    assert_eq!(paired.device_id.as_str(), pairing::device_id(&v.public_key));
    assert_eq!(paired.public_key, v.public_key);
    assert_eq!(paired.tier, WireTier::Personal);
    assert_eq!(paired.manifest.display_name, "N30");
    assert_eq!(paired.manifest_json["display_name"], "N30");
    assert!(
        desk.current(T0 + 3_000).is_none(),
        "a code is for one use: the pairing is closed"
    );
}

#[test]
fn a_wrong_code_fails_and_uses_the_code_up() {
    let (mut desk, v) = desk_with_vector();
    let id = compared_and_confirmed(&mut desk, &v);
    // What a phone computes when the owner typed another code.
    let wrong = pairing::keyed_hash(&v.fingerprint, &v.public_key, "K7M2QX9E", &v.pairing_id);
    assert_eq!(
        desk.finish(T0 + 3_000, id, &to_hex(&wrong)).unwrap_err(),
        PairingError::WrongHash
    );
    assert!(desk.current(T0 + 3_000).is_none(), "the code is used up");
    assert_eq!(
        desk.finish(T0 + 4_000, id, &v.keyed_hash).unwrap_err(),
        PairingError::NoneOpen,
        "the right answer comes too late"
    );
}

#[test]
fn a_keyed_hash_that_is_not_one_fails_like_a_wrong_one() {
    for nonsense in ["", "zz", &"0".repeat(63), &"0".repeat(66)] {
        let (mut desk, v) = desk_with_vector();
        let id = compared_and_confirmed(&mut desk, &v);
        assert_eq!(
            desk.finish(T0 + 3_000, id, nonsense).unwrap_err(),
            PairingError::WrongHash,
            "{nonsense:?}"
        );
        assert!(desk.current(T0 + 3_000).is_none());
    }
}

#[test]
fn an_expired_code_fails() {
    let (mut desk, v) = desk_with_vector();
    let id = pairing_id(&v.pairing_id);
    let late = T0 + CODE_LIFETIME_MS;
    assert_eq!(
        desk.start(
            late,
            &v.fingerprint,
            &v.public_key,
            &manifest_for(&v.public_key),
            id
        )
        .unwrap_err(),
        PairingError::Expired
    );
    assert!(desk.current(late).is_none());
    // A new code can be opened afterwards.
    desk.open(late, WireTier::Worker, Code::random()).unwrap();
}

#[test]
fn the_five_minutes_cover_the_whole_exchange() {
    let (mut desk, v) = desk_with_vector();
    let id = compared_and_confirmed(&mut desk, &v);
    assert!(desk.current(T0 + CODE_LIFETIME_MS - 1).is_some());
    assert_eq!(
        desk.finish(T0 + CODE_LIFETIME_MS, id, &v.keyed_hash)
            .unwrap_err(),
        PairingError::Expired,
        "the right hash, one moment too late"
    );
    assert!(desk.current(T0 + CODE_LIFETIME_MS).is_none());
}

#[test]
fn looking_at_the_desk_after_the_time_is_up_closes_the_pairing_and_says_so_once() {
    let (mut desk, _) = desk_with_vector();
    assert!(!desk.expire(T0 + CODE_LIFETIME_MS - 1));
    assert!(desk.expire(T0 + CODE_LIFETIME_MS));
    assert!(!desk.expire(T0 + CODE_LIFETIME_MS + 1), "only once");
    assert!(desk.current(T0 + CODE_LIFETIME_MS + 1).is_none());
}

#[test]
fn a_second_pairing_is_refused_while_one_is_open() {
    let (mut desk, v) = desk_with_vector();
    assert_eq!(
        desk.open(T0 + 10, WireTier::Worker, Code::random())
            .unwrap_err(),
        PairingError::AlreadyOpen
    );
    let still = desk.current(T0 + 10).unwrap();
    assert_eq!(still.code().as_str(), v.code);
    assert_eq!(still.tier, WireTier::Personal);

    assert!(desk.cancel());
    assert!(!desk.cancel(), "there is nothing left to cancel");
    desk.open(T0 + 20, WireTier::Worker, Code::random())
        .unwrap();
}

#[test]
fn a_changed_certificate_or_key_changes_the_check_string() {
    let (mut desk, v) = desk_with_vector();
    let id = pairing_id(&v.pairing_id);
    let honest = desk
        .start(
            T0,
            &v.fingerprint,
            &v.public_key,
            &manifest_for(&v.public_key),
            id,
        )
        .unwrap()
        .check_string
        .clone();

    // Someone in the middle shows the phone another certificate.
    let other_certificate = vector(2);
    assert_eq!(other_certificate.code, v.code);
    let (mut desk, _) = desk_with_vector();
    let seen_by_laptop = desk
        .start(
            T0,
            &other_certificate.fingerprint,
            &v.public_key,
            &manifest_for(&v.public_key),
            id,
        )
        .unwrap()
        .check_string
        .clone();
    assert_eq!(seen_by_laptop, other_certificate.check_string);
    assert_ne!(seen_by_laptop, honest);

    // Someone in the middle shows the laptop another key.
    let other_key = public_der(&key(0x11));
    let (mut desk, _) = desk_with_vector();
    let with_other_key = desk
        .start(
            T0,
            &v.fingerprint,
            &other_key,
            &manifest_for(&other_key),
            id,
        )
        .unwrap()
        .check_string
        .clone();
    assert_ne!(with_other_key, honest);
}

#[test]
fn a_confirm_before_the_owner_confirmed_on_the_laptop_ends_the_pairing() {
    let (mut desk, v) = desk_with_vector();
    let id = pairing_id(&v.pairing_id);
    desk.start(
        T0,
        &v.fingerprint,
        &v.public_key,
        &manifest_for(&v.public_key),
        id,
    )
    .unwrap();
    assert_eq!(
        desk.finish(T0 + 1, id, &v.keyed_hash).unwrap_err(),
        PairingError::NotConfirmed,
        "the keyed hash is only sent after the owner has seen matching strings"
    );
    assert!(desk.current(T0 + 1).is_none());
}

#[test]
fn a_confirm_for_another_pairing_ends_the_pairing() {
    let (mut desk, v) = desk_with_vector();
    compared_and_confirmed(&mut desk, &v);
    assert_eq!(
        desk.finish(T0 + 3_000, Uuid::from_u128(1), &v.keyed_hash)
            .unwrap_err(),
        PairingError::WrongPairing
    );
    assert!(desk.current(T0 + 3_000).is_none());
}

#[test]
fn a_start_that_cannot_be_read_is_refused_and_the_pairing_stays_open() {
    let (mut desk, v) = desk_with_vector();
    let id = pairing_id(&v.pairing_id);
    let good_manifest = manifest_for(&v.public_key);

    let mut truncated = v.public_key.clone();
    truncated.pop();
    // The same key with its point in compressed form: another encoding would give another id.
    let compressed = {
        let point = key(0x11).verifying_key().to_sec1_point(true);
        let mut der = vec![
            0x30, 0x39, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06,
            0x08, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x22, 0x00,
        ];
        der.extend_from_slice(point.as_bytes());
        der
    };
    for bad_key in [Vec::new(), vec![0x30, 0x00], truncated, compressed] {
        let manifest = manifest_for(&bad_key);
        assert_eq!(
            desk.start(T0, &v.fingerprint, &bad_key, &manifest, id)
                .unwrap_err(),
            PairingError::BadPublicKey
        );
    }

    let mut other_id = good_manifest.clone();
    other_id["device_id"] = Value::String("ab".repeat(16));
    assert_eq!(
        desk.start(T0, &v.fingerprint, &v.public_key, &other_id, id)
            .unwrap_err(),
        PairingError::WrongDeviceId,
        "a manifest must be about the key it comes with"
    );

    let mut with_camera = good_manifest.clone();
    with_camera["capabilities"]["sensors"] = json!(["front camera"]);
    assert_eq!(
        desk.start(T0, &v.fingerprint, &v.public_key, &with_camera, id)
            .unwrap_err(),
        PairingError::BadManifest
    );
    assert_eq!(
        desk.start(T0, &v.fingerprint, &v.public_key, &json!("N30"), id)
            .unwrap_err(),
        PairingError::BadManifest
    );

    assert_eq!(desk.current(T0).unwrap().stage(), Stage::Waiting);
    desk.start(T0, &v.fingerprint, &v.public_key, &good_manifest, id)
        .unwrap();
}

#[test]
fn a_second_phone_cannot_take_a_pairing_that_a_first_one_started() {
    let (mut desk, v) = desk_with_vector();
    let id = pairing_id(&v.pairing_id);
    desk.start(
        T0,
        &v.fingerprint,
        &v.public_key,
        &manifest_for(&v.public_key),
        id,
    )
    .unwrap();

    let other = public_der(&key(0x22));
    assert_eq!(
        desk.start(
            T0 + 1,
            &v.fingerprint,
            &other,
            &manifest_for(&other),
            Uuid::from_u128(5)
        )
        .unwrap_err(),
        PairingError::Taken
    );
    let kept = desk.current(T0 + 1).unwrap().candidate().unwrap();
    assert_eq!(kept.public_key, v.public_key);

    // The first phone sending its start again gets the same pairing, not a new one.
    let again = desk
        .start(
            T0 + 2,
            &v.fingerprint,
            &v.public_key,
            &manifest_for(&v.public_key),
            Uuid::from_u128(6),
        )
        .unwrap();
    assert_eq!(again.pairing_id, id);
}

#[test]
fn the_owner_cannot_confirm_before_a_phone_has_shown_its_string() {
    let (mut desk, _) = desk_with_vector();
    assert_eq!(
        desk.confirm_on_laptop(T0).unwrap_err(),
        PairingError::NotCompared
    );
    assert_eq!(desk.current(T0).unwrap().stage(), Stage::Waiting);
    assert_eq!(
        Desk::default().confirm_on_laptop(T0).unwrap_err(),
        PairingError::NoneOpen
    );
}

#[test]
fn only_what_ends_a_pairing_says_so() {
    for error in [
        PairingError::Expired,
        PairingError::NotConfirmed,
        PairingError::WrongPairing,
        PairingError::WrongHash,
    ] {
        assert!(error.ends_pairing(), "{error:?}");
    }
    for error in [
        PairingError::AlreadyOpen,
        PairingError::NoneOpen,
        PairingError::Taken,
        PairingError::BadPublicKey,
        PairingError::WrongDeviceId,
        PairingError::BadManifest,
        PairingError::NotCompared,
    ] {
        assert!(!error.ends_pairing(), "{error:?}");
        assert!(!error.to_string().is_empty());
    }
}

#[test]
fn a_code_is_eight_characters_with_no_look_alike_letters() {
    let mut seen_characters = BTreeSet::new();
    let mut seen_codes = BTreeSet::new();
    for _ in 0..2_000 {
        let code = Code::random();
        let text = code.as_str();
        assert_eq!(text.len(), CODE_LENGTH);
        assert!(text.chars().all(|c| CODE_ALPHABET.contains(c)), "{text}");
        seen_characters.extend(text.chars());
        seen_codes.insert(text.to_string());
    }
    assert_eq!(
        seen_characters.len(),
        CODE_ALPHABET.len(),
        "every character of the alphabet is used"
    );
    assert_eq!(seen_codes.len(), 2_000, "codes do not repeat");
}

#[test]
fn a_code_is_read_only_in_its_own_alphabet_and_is_never_printed_by_accident() {
    assert!(Code::from_text("K7M2QX9D").is_some());
    for bad in [
        "K7M2QX9",
        "K7M2QX9DD",
        "K7M2QX9O",
        "K7M2QX91",
        "k7m2qx9d",
        "",
    ] {
        assert!(Code::from_text(bad).is_none(), "{bad:?}");
    }
    let code = Code::from_text("K7M2QX9D").unwrap();
    let printed = format!("{code:?}");
    assert!(!printed.contains("K7M2QX9D"), "{printed}");
}
