//! Secrets: the redacted type, the DPAPI adapter, its in-memory stand-in, and the database key
//! file (`docs/TEST_PLAN.md`, section 5, Gate 2, "Secrets").

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_secrets::{
    InMemoryProtector, KEY_LENGTH, Protector, Secret, SecretsError, load_or_create_key,
};

/// A key-shaped string that is no key. It is put together here so that no file holds it whole.
fn fake_key() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let name = format!(
        "geeg-secrets-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    );
    let dir = std::env::temp_dir().join(name);
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack
        .windows(needle.len())
        .any(|window| window == needle)
}

/// A protector whose every call fails, to see what its errors look like.
struct Broken;

impl Protector for Broken {
    fn protect(&self, _secret: &Secret) -> Result<Vec<u8>, SecretsError> {
        Err(SecretsError::Protect { code: 5 })
    }
    fn unprotect(&self, _blob: &[u8]) -> Result<Secret, SecretsError> {
        Err(SecretsError::Unprotect { code: 13 })
    }
}

#[test]
fn a_secret_prints_as_redacted() {
    let secret = Secret::new(fake_key().into_bytes());
    assert_eq!(format!("{secret:?}"), "[redacted]");
    assert_eq!(format!("{secret}"), "[redacted]");
}

#[test]
fn a_secret_inside_another_type_still_prints_as_redacted() {
    #[derive(Debug)]
    struct Settings {
        #[allow(dead_code)]
        provider: &'static str,
        #[allow(dead_code)]
        key: Secret,
    }
    let printed = format!(
        "{:#?}",
        Settings {
            provider: "claude",
            key: Secret::new(fake_key().into_bytes())
        }
    );
    assert!(printed.contains("[redacted]"), "{printed}");
    assert!(!printed.contains("FAKEFAKE"), "{printed}");
}

#[test]
fn a_secret_gives_its_bytes_only_when_asked() {
    let secret = Secret::new(b"abc".to_vec());
    assert_eq!(secret.expose(), b"abc");
    assert_eq!(secret.len(), 3);
}

#[test]
fn a_random_secret_has_the_length_asked_for_and_differs_each_time() {
    let a = Secret::random(32).unwrap();
    let b = Secret::random(32).unwrap();
    assert_eq!(a.len(), 32);
    assert_ne!(a.expose(), b.expose());
    assert_ne!(a.expose(), [0u8; 32]);
}

#[test]
fn the_stand_in_protector_gives_back_what_it_was_given() {
    let protector = InMemoryProtector::new();
    let blob = protector
        .protect(&Secret::new(fake_key().into_bytes()))
        .unwrap();
    assert_eq!(
        protector.unprotect(&blob).unwrap().expose(),
        fake_key().as_bytes()
    );
}

#[test]
fn the_stand_in_protectors_blob_differs_from_the_secret() {
    let protector = InMemoryProtector::new();
    let blob = protector
        .protect(&Secret::new(fake_key().into_bytes()))
        .unwrap();
    assert!(!contains(&blob, fake_key().as_bytes()));
}

#[test]
fn the_stand_in_protector_refuses_a_blob_it_did_not_make() {
    let protector = InMemoryProtector::new();
    assert!(protector.unprotect(b"not a blob").is_err());
    let other = InMemoryProtector::new();
    let blob = other.protect(&Secret::new(b"abc".to_vec())).unwrap();
    assert!(
        protector.unprotect(&blob).is_err(),
        "a blob from another protector was accepted"
    );
}

#[cfg(windows)]
mod dpapi {
    use super::*;
    use geeg_secrets::Dpapi;

    #[test]
    fn a_secret_survives_a_round_trip_through_dpapi() {
        let blob = Dpapi
            .protect(&Secret::new(fake_key().into_bytes()))
            .unwrap();
        assert_eq!(
            Dpapi.unprotect(&blob).unwrap().expose(),
            fake_key().as_bytes()
        );
    }

    #[test]
    fn the_stored_blob_differs_from_the_secret() {
        let blob = Dpapi
            .protect(&Secret::new(fake_key().into_bytes()))
            .unwrap();
        assert!(
            !contains(&blob, fake_key().as_bytes()),
            "the blob holds the secret in the clear"
        );
        assert!(blob.len() > fake_key().len());
    }

    #[test]
    fn the_same_secret_protected_twice_gives_two_different_blobs() {
        let secret = Secret::new(fake_key().into_bytes());
        assert_ne!(
            Dpapi.protect(&secret).unwrap(),
            Dpapi.protect(&secret).unwrap()
        );
    }

    #[test]
    fn a_blob_that_was_changed_is_refused() {
        let mut blob = Dpapi.protect(&Secret::new(b"abc".to_vec())).unwrap();
        let last = blob.len() - 1;
        blob[last] ^= 0x55;
        assert!(matches!(
            Dpapi.unprotect(&blob),
            Err(SecretsError::Unprotect { .. })
        ));
    }

    #[test]
    fn bytes_that_are_no_blob_are_refused_without_a_panic() {
        assert!(Dpapi.unprotect(b"").is_err());
        assert!(Dpapi.unprotect(fake_key().as_bytes()).is_err());
    }

    #[test]
    fn an_empty_secret_survives_a_round_trip() {
        let blob = Dpapi.protect(&Secret::new(Vec::new())).unwrap();
        assert_eq!(Dpapi.unprotect(&blob).unwrap().len(), 0);
    }

    #[test]
    fn the_database_key_file_under_dpapi_does_not_hold_the_key() {
        let path = temp_dir().join("db.key");
        let key = load_or_create_key(&path, &Dpapi).unwrap();
        assert!(!contains(&fs::read(&path).unwrap(), key.expose()));
        assert_eq!(
            load_or_create_key(&path, &Dpapi).unwrap().expose(),
            key.expose()
        );
    }
}

#[test]
fn the_first_start_makes_a_database_key_of_32_bytes() {
    let path = temp_dir().join("db.key");
    let key = load_or_create_key(&path, &InMemoryProtector::new()).unwrap();
    assert_eq!(key.len(), KEY_LENGTH);
    assert_eq!(KEY_LENGTH, 32);
    assert!(path.exists());
}

#[test]
fn a_later_start_reads_the_same_database_key() {
    let path = temp_dir().join("db.key");
    let protector = InMemoryProtector::new();
    let first = load_or_create_key(&path, &protector).unwrap();
    let second = load_or_create_key(&path, &protector).unwrap();
    assert_eq!(first.expose(), second.expose());
}

#[test]
fn the_database_key_file_does_not_hold_the_key() {
    let path = temp_dir().join("db.key");
    let key = load_or_create_key(&path, &InMemoryProtector::new()).unwrap();
    assert!(!contains(&fs::read(&path).unwrap(), key.expose()));
}

#[test]
fn a_damaged_key_file_is_an_error_and_is_not_replaced() {
    let path = temp_dir().join("db.key");
    let protector = InMemoryProtector::new();
    load_or_create_key(&path, &protector).unwrap();
    fs::write(&path, b"damaged").unwrap();
    assert!(load_or_create_key(&path, &protector).is_err());
    assert_eq!(
        fs::read(&path).unwrap(),
        b"damaged",
        "a new key was written over the old file: the database would be lost"
    );
}

#[test]
fn a_key_file_with_a_key_of_the_wrong_length_is_refused() {
    let path = temp_dir().join("db.key");
    let protector = InMemoryProtector::new();
    fs::write(
        &path,
        protector.protect(&Secret::new(vec![7u8; 16])).unwrap(),
    )
    .unwrap();
    assert!(matches!(
        load_or_create_key(&path, &protector),
        Err(SecretsError::BadKeyFile { .. })
    ));
}

#[test]
fn a_key_file_is_made_in_a_folder_that_does_not_exist_yet() {
    let path = temp_dir().join("deeper").join("still").join("db.key");
    load_or_create_key(&path, &InMemoryProtector::new()).unwrap();
    assert!(path.exists());
}

#[test]
fn no_half_written_key_file_is_left_behind() {
    let dir = temp_dir();
    load_or_create_key(&dir.join("db.key"), &InMemoryProtector::new()).unwrap();
    let names: Vec<String> = fs::read_dir(&dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(names, ["db.key"]);
}

#[test]
fn a_protector_that_fails_on_first_start_leaves_no_key_file() {
    let path = temp_dir().join("db.key");
    assert!(matches!(
        load_or_create_key(&path, &Broken),
        Err(SecretsError::Protect { code: 5 })
    ));
    assert!(!path.exists());
}

/// The first fake-key test of `docs/TEST_PLAN.md`, section 6: a fake key fed through this crate
/// appears in no printed form and in no error.
#[test]
fn a_fake_key_fed_through_the_code_appears_in_no_printed_form_and_no_error() {
    let key = fake_key();
    let secret = Secret::new(key.clone().into_bytes());
    let mut printed = vec![
        format!("{secret:?}"),
        format!("{secret}"),
        format!("{:?}", Some(&secret)),
        format!("{:?}", vec![&secret]),
    ];

    let mut errors: Vec<SecretsError> = vec![
        Broken.protect(&secret).unwrap_err(),
        Broken.unprotect(key.as_bytes()).unwrap_err(),
        InMemoryProtector::new()
            .unprotect(key.as_bytes())
            .unwrap_err(),
    ];
    #[cfg(windows)]
    errors.push(geeg_secrets::Dpapi.unprotect(key.as_bytes()).unwrap_err());
    // A key file whose content is the fake key itself.
    let path = temp_dir().join("db.key");
    fs::write(&path, key.as_bytes()).unwrap();
    errors.push(load_or_create_key(&path, &InMemoryProtector::new()).unwrap_err());
    // A key file that unwraps to the fake key, which has the wrong length for a database key.
    let protector = InMemoryProtector::new();
    fs::write(&path, protector.protect(&secret).unwrap()).unwrap();
    errors.push(load_or_create_key(&path, &protector).unwrap_err());

    assert!(errors.len() >= 5);
    for error in &errors {
        printed.push(format!("{error}"));
        printed.push(format!("{error:?}"));
    }
    for text in printed {
        assert!(!text.contains(&key), "the key is in: {text}");
        assert!(!text.contains("FAKEFAKE"), "part of the key is in: {text}");
    }
}
