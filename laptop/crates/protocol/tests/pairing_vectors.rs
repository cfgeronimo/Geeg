//! The pairing values of `docs/PROTOCOL.md`, section 3, against the fixed vectors in
//! `protocol/v1/examples/pairing-vectors.json`. The vectors were computed outside this crate.

use std::fs;
use std::path::PathBuf;

use base64::Engine as _;
use geeg_protocol::pairing;
use serde_json::Value;

fn vectors() -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../protocol/v1/examples/pairing-vectors.json");
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn from_hex(text: &str) -> Vec<u8> {
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
        .collect()
}

fn to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

struct Vector {
    name: String,
    fingerprint: [u8; 32],
    public_key: Vec<u8>,
    code: String,
    pairing_id: String,
    check_string: String,
    keyed_hash: String,
    device_id: String,
}

fn all() -> Vec<Vector> {
    let text = |v: &Value, key: &str| v[key].as_str().unwrap().to_string();
    vectors()["vectors"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| Vector {
            name: text(v, "name"),
            fingerprint: from_hex(&text(v, "fingerprint")).try_into().unwrap(),
            public_key: base64::engine::general_purpose::STANDARD
                .decode(text(v, "public_key"))
                .unwrap(),
            code: text(v, "code"),
            pairing_id: text(v, "pairing_id"),
            check_string: text(v, "check_string"),
            keyed_hash: text(v, "keyed_hash"),
            device_id: text(v, "device_id"),
        })
        .collect()
}

#[test]
fn the_check_string_matches_every_vector() {
    let all = all();
    assert!(all.len() >= 3);
    for v in all {
        assert_eq!(
            pairing::check_string(&v.fingerprint, &v.public_key, &v.code),
            v.check_string,
            "{}",
            v.name
        );
    }
}

#[test]
fn the_check_string_is_six_digits_even_when_it_starts_with_zeros() {
    let v = all()
        .into_iter()
        .find(|v| v.check_string.starts_with("00"))
        .expect("a vector with leading zeros");
    let got = pairing::check_string(&v.fingerprint, &v.public_key, &v.code);
    assert_eq!(got.len(), 6);
    assert_eq!(got, v.check_string);
}

#[test]
fn the_keyed_hash_matches_every_vector() {
    for v in all() {
        let got = pairing::keyed_hash(&v.fingerprint, &v.public_key, &v.code, &v.pairing_id);
        assert_eq!(to_hex(&got), v.keyed_hash, "{}", v.name);
    }
}

#[test]
fn the_device_id_matches_every_vector() {
    for v in all() {
        assert_eq!(pairing::device_id(&v.public_key), v.device_id, "{}", v.name);
    }
}

#[test]
fn a_changed_certificate_changes_the_check_string_and_the_keyed_hash() {
    let v = &all()[0];
    let mut other = v.fingerprint;
    other[0] ^= 1;
    assert_ne!(
        pairing::check_string(&other, &v.public_key, &v.code),
        v.check_string
    );
    assert_ne!(
        to_hex(&pairing::keyed_hash(
            &other,
            &v.public_key,
            &v.code,
            &v.pairing_id
        )),
        v.keyed_hash
    );
}

#[test]
fn a_changed_key_changes_the_check_string() {
    let v = &all()[0];
    let mut other = v.public_key.clone();
    *other.last_mut().unwrap() ^= 1;
    assert_ne!(
        pairing::check_string(&v.fingerprint, &other, &v.code),
        v.check_string
    );
}

#[test]
fn a_wrong_code_changes_the_keyed_hash() {
    let v = &all()[0];
    let got = pairing::keyed_hash(&v.fingerprint, &v.public_key, "22222222", &v.pairing_id);
    assert_ne!(to_hex(&got), v.keyed_hash);
}

#[test]
fn the_fingerprint_is_the_sha_256_of_the_certificate() {
    let got = pairing::fingerprint(b"geeg test certificate");
    assert_eq!(got, all()[0].fingerprint);
}

#[test]
fn the_code_alphabet_has_no_look_alike_letters() {
    let listed = vectors()["code_alphabet"].as_str().unwrap().to_string();
    assert_eq!(pairing::CODE_ALPHABET, listed);
    for look_alike in ['0', '1', 'I', 'L', 'O'] {
        assert!(
            !pairing::CODE_ALPHABET.contains(look_alike),
            "{look_alike} is in the alphabet"
        );
    }
    assert_eq!(pairing::CODE_LENGTH, 8);
}
