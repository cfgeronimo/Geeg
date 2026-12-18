//! The proof a device gives to open a session (`docs/PROTOCOL.md`, section 4;
//! `docs/TEST_PLAN.md`, Gate 3, "Auth").

mod common;

use common::{hex, hex32, json, key, public_der, sign, to_hex};
use geeg_device_registry::{check_public_key, choose_version, proof_message, verify_proof};
use geeg_protocol::messages::decode_base64;
use geeg_protocol::pairing;
use geeg_protocol::types::DeviceId;

const FINGERPRINT: [u8; 32] = [0x5a; 32];
const NONCE: [u8; 32] = [0x07; 32];

fn id_of(public_key: &[u8]) -> DeviceId {
    DeviceId::parse(&pairing::device_id(public_key)).unwrap()
}

#[test]
fn the_signed_bytes_and_the_signature_of_the_fixed_vector_are_accepted() {
    let file = json("proof-vectors.json");
    let vectors = file["vectors"].as_array().unwrap();
    assert!(!vectors.is_empty());
    for v in vectors {
        let public_key = decode_base64(v["public_key"].as_str().unwrap()).unwrap();
        let nonce: [u8; 32] = decode_base64(v["nonce"].as_str().unwrap())
            .unwrap()
            .try_into()
            .unwrap();
        let fingerprint = hex32(v["fingerprint"].as_str().unwrap());
        let device_id = DeviceId::parse(v["device_id"].as_str().unwrap()).unwrap();
        let version = u32::try_from(v["version"].as_u64().unwrap()).unwrap();
        let signature = decode_base64(v["signature"].as_str().unwrap()).unwrap();

        let message = proof_message(&nonce, &fingerprint, &device_id, version);
        assert_eq!(to_hex(&message), v["message"].as_str().unwrap());
        assert_eq!(message, hex(v["message"].as_str().unwrap()));
        assert!(
            verify_proof(
                &public_key,
                &nonce,
                &fingerprint,
                &device_id,
                version,
                &signature
            ),
            "a signature made by OpenSSL must be accepted"
        );
    }
}

#[test]
fn a_valid_proof_is_accepted() {
    let device = key(0x11);
    let public_key = public_der(&device);
    let id = id_of(&public_key);
    let signature = sign(&device, &proof_message(&NONCE, &FINGERPRINT, &id, 1));
    assert!(verify_proof(
        &public_key,
        &NONCE,
        &FINGERPRINT,
        &id,
        1,
        &signature
    ));
}

#[test]
fn a_signature_from_another_key_is_refused() {
    let device = key(0x11);
    let public_key = public_der(&device);
    let id = id_of(&public_key);
    let thief = key(0x22);
    let signature = sign(&thief, &proof_message(&NONCE, &FINGERPRINT, &id, 1));
    assert!(!verify_proof(
        &public_key,
        &NONCE,
        &FINGERPRINT,
        &id,
        1,
        &signature
    ));
}

#[test]
fn a_proof_replayed_against_a_new_challenge_is_refused() {
    let device = key(0x11);
    let public_key = public_der(&device);
    let id = id_of(&public_key);
    let recorded = sign(&device, &proof_message(&NONCE, &FINGERPRINT, &id, 1));
    let mut next_challenge = NONCE;
    next_challenge[31] ^= 1;
    assert!(!verify_proof(
        &public_key,
        &next_challenge,
        &FINGERPRINT,
        &id,
        1,
        &recorded
    ));
}

#[test]
fn a_proof_made_for_another_laptop_device_or_version_is_refused() {
    let device = key(0x11);
    let public_key = public_der(&device);
    let id = id_of(&public_key);
    let signature = sign(&device, &proof_message(&NONCE, &FINGERPRINT, &id, 1));

    let other_laptop = [0x5b; 32];
    assert!(!verify_proof(
        &public_key,
        &NONCE,
        &other_laptop,
        &id,
        1,
        &signature
    ));
    let other_device = DeviceId::parse(&"ab".repeat(16)).unwrap();
    assert!(!verify_proof(
        &public_key,
        &NONCE,
        &FINGERPRINT,
        &other_device,
        1,
        &signature
    ));
    assert!(!verify_proof(
        &public_key,
        &NONCE,
        &FINGERPRINT,
        &id,
        2,
        &signature
    ));
}

#[test]
fn bytes_that_are_not_a_signature_or_not_a_key_are_refused_without_a_panic() {
    let device = key(0x11);
    let public_key = public_der(&device);
    let id = id_of(&public_key);
    let good = sign(&device, &proof_message(&NONCE, &FINGERPRINT, &id, 1));
    let mut cut = good.clone();
    cut.truncate(good.len() - 3);
    let mut flipped = good.clone();
    let last = flipped.len() - 1;
    flipped[last] ^= 0x01;
    for bad in [Vec::new(), vec![0u8; 64], vec![0x30, 0x00], cut, flipped] {
        assert!(!verify_proof(
            &public_key,
            &NONCE,
            &FINGERPRINT,
            &id,
            1,
            &bad
        ));
    }
    for bad_key in [Vec::new(), vec![0u8; 91], public_key[..90].to_vec()] {
        assert!(!verify_proof(&bad_key, &NONCE, &FINGERPRINT, &id, 1, &good));
    }
}

#[test]
fn a_public_key_is_accepted_only_in_its_one_standard_form() {
    let public_key = public_der(&key(0x11));
    assert_eq!(public_key.len(), 91);
    assert!(check_public_key(&public_key));
    let mut trailing = public_key.clone();
    trailing.push(0);
    assert!(!check_public_key(&trailing));
    assert!(!check_public_key(&public_key[..90]));
    assert!(!check_public_key(&[]));
    // A point that is not on the curve.
    let mut off_curve = public_key.clone();
    off_curve[90] ^= 0x01;
    assert!(!check_public_key(&off_curve));
}

#[test]
fn the_laptop_picks_the_highest_version_both_sides_speak() {
    assert_eq!(choose_version(&[1]), Some(1));
    assert_eq!(choose_version(&[7, 1, 2]), Some(1));
    assert_eq!(choose_version(&[2, 3]), None);
    assert_eq!(choose_version(&[]), None);
}
