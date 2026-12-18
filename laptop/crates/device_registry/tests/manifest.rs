//! What the laptop takes from a device's manifest (`docs/PROTOCOL.md`, section 5).

mod common;

use common::json;
use geeg_device_registry::{ManifestError, device_info, read_manifest, wire_tier};
use geeg_orchestrator::Tier;
use geeg_protocol::messages::{Program, WireTier};
use serde_json::json;

#[test]
fn a_bridge_is_a_device_that_runs_no_tasks() {
    let manifest = read_manifest(&json("valid/manifest.bridge.json")).unwrap();
    assert_eq!(manifest.program, Program::Bridge);
    let info = device_info(&manifest, WireTier::Personal);
    assert_eq!(info.id, manifest.device_id);
    assert_eq!(info.tier, Tier::Personal);
    assert_eq!(info.slots, 0);
    assert!(
        !info.capabilities.contains_key("shell"),
        "a capability the device says it lacks is not listed"
    );
    assert_eq!(info.capabilities.get("display"), Some(&1.0));
    assert_eq!(info.capabilities.get("cores"), Some(&8.0));
    assert_eq!(info.capabilities.get("memory_mb"), Some(&7600.0));
    assert_eq!(info.capabilities.get("storage_total_mb"), Some(&20000.0));
    assert_eq!(info.capabilities.get("wifi"), Some(&1.0));
    assert!(!info.capabilities.contains_key("termux"));
    assert!(!info.capabilities.contains_key("shizuku"));
}

#[test]
fn a_worker_lists_what_it_can_do_and_how_many_tasks_it_takes() {
    let manifest = read_manifest(&json("valid/manifest.worker.json")).unwrap();
    let info = device_info(&manifest, WireTier::Worker);
    assert_eq!(info.tier, Tier::Worker);
    assert_eq!(info.slots, 2);
    assert_eq!(info.capabilities.get("shell"), Some(&1.0));
    assert_eq!(info.capabilities.get("termux"), Some(&1.0));
    assert!(
        !info.capabilities.contains_key("termux_api"),
        "the add-on is not there"
    );
    assert!(!info.capabilities.contains_key("shizuku"));
}

#[test]
fn a_bridge_runs_no_tasks_whatever_its_manifest_says() {
    let mut raw = json("valid/manifest.bridge.json");
    raw["limits"]["concurrent_tasks"] = json!(4);
    let info = device_info(&read_manifest(&raw).unwrap(), WireTier::Personal);
    assert_eq!(info.slots, 0, "the bridge takes no offers in version 1");
}

#[test]
fn a_device_cannot_claim_a_tier() {
    let mut raw = json("valid/manifest.worker.json");
    raw["tier"] = json!("personal");
    let info = device_info(&read_manifest(&raw).unwrap(), WireTier::Worker);
    assert_eq!(info.tier, Tier::Worker, "the owner chose worker");
}

#[test]
fn a_manifest_that_fails_its_schema_is_not_read() {
    let mut with_camera = json("valid/manifest.worker.json");
    with_camera["capabilities"]["sensors"] = json!(["rear camera"]);
    assert_eq!(read_manifest(&with_camera).unwrap_err(), ManifestError);
    assert_eq!(read_manifest(&json!({})).unwrap_err(), ManifestError);
    assert_eq!(read_manifest(&json!([1])).unwrap_err(), ManifestError);
}

#[test]
fn a_tier_is_written_for_a_device_only_when_it_is_paired() {
    assert_eq!(wire_tier(Tier::Personal), Some(WireTier::Personal));
    assert_eq!(wire_tier(Tier::Worker), Some(WireTier::Worker));
    assert_eq!(wire_tier(Tier::Untrusted), None);
    assert_eq!(wire_tier(Tier::Local), None);
}
