//! Provider keys: kept wrapped, one file each, and never in the clear on the disk.

use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_secrets::{InMemoryProtector, ProviderKeys, Secret, looks_like_key};

fn temp_dir() -> std::path::PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-provider-keys-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    dir
}

/// A key-shaped value made here, never a real one.
fn fake_key() -> String {
    ["sk-ant-", "api03-", "NoTaReAlKeY0123456789"].concat()
}

#[test]
fn a_key_is_kept_wrapped_and_comes_back_whole() {
    let dir = temp_dir();
    let keys = ProviderKeys::new(&dir, Arc::new(InMemoryProtector::new()));
    assert!(!keys.has("anthropic"));
    assert!(keys.load("anthropic").unwrap().is_none());
    keys.store("anthropic", &Secret::new(fake_key().into_bytes()))
        .unwrap();
    assert!(keys.has("anthropic"));
    let back = keys.load("anthropic").unwrap().unwrap();
    assert_eq!(back.expose(), fake_key().as_bytes());
    let on_disk = std::fs::read(dir.join("anthropic.key")).unwrap();
    assert!(
        !String::from_utf8_lossy(&on_disk).contains(&fake_key()),
        "only the wrapped form is on the disk"
    );
    assert!(keys.remove("anthropic").unwrap());
    assert!(!keys.has("anthropic"));
    assert!(!keys.remove("anthropic").unwrap());
}

#[test]
fn a_provider_is_named_plainly_and_a_key_has_its_providers_shape() {
    let keys = ProviderKeys::new(&temp_dir(), Arc::new(InMemoryProtector::new()));
    assert!(
        keys.store("../escape", &Secret::new(b"x".to_vec()))
            .is_err()
    );
    assert!(looks_like_key("anthropic", &fake_key()));
    assert!(!looks_like_key("anthropic", "sk-short"));
    assert!(!looks_like_key("anthropic", &format!("{} ", fake_key())));
    assert!(!looks_like_key("openai", "pk-0123456789abcdefghijkl"));
    assert!(!looks_like_key("unknown", &fake_key()));
}
