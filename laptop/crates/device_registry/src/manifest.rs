//! What the laptop takes from a device's manifest (`docs/PROTOCOL.md`, section 5).

use std::collections::BTreeMap;
use std::fmt;

use geeg_orchestrator::{DeviceInfo, Tier};
use geeg_protocol::messages::{Manifest, Network, Program, WireTier};
use geeg_protocol::schema::{self, Schema};
use serde_json::Value;

/// The manifest failed its schema. Nothing of it is used.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ManifestError;

impl fmt::Display for ManifestError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("the manifest is not valid")
    }
}

impl std::error::Error for ManifestError {}

/// Reads a manifest as a device sent it, after checking it against its schema.
pub fn read_manifest(raw: &Value) -> Result<Manifest, ManifestError> {
    schema::validate(Schema::Manifest, raw).map_err(|_| ManifestError)?;
    serde_json::from_value(raw.clone()).map_err(|_| ManifestError)
}

/// What routing needs to know about a device. The tier is the owner's choice, never something
/// the manifest says.
///
/// A capability the device has is listed with 1, or with its size where it has one. One it
/// lacks is not listed. The names: `shell`, `termux`, `termux_api`, `shizuku`, `display`,
/// `cores`, `memory_mb`, `storage_total_mb`, and the kinds of network, `wifi`, `ethernet`,
/// `cellular` and `mesh`.
pub fn device_info(manifest: &Manifest, tier: WireTier) -> DeviceInfo {
    let capabilities = &manifest.capabilities;
    let mut has: BTreeMap<String, f64> = BTreeMap::new();
    let mut flag = |name: &str, present: bool| {
        if present {
            has.insert(name.to_string(), 1.0);
        }
    };
    flag("shell", capabilities.shell);
    if let Some(termux) = &capabilities.termux {
        flag("termux", termux.present);
        flag("termux_api", termux.present && termux.api == Some(true));
    }
    flag(
        "shizuku",
        capabilities.shizuku.as_ref().is_some_and(|s| s.installed),
    );
    flag(
        "display",
        capabilities.display.as_ref().is_some_and(|d| d.present),
    );
    for network in &capabilities.network {
        flag(network.as_str(), *network != Network::None);
    }
    if let Some(compute) = &capabilities.compute {
        has.insert("cores".to_string(), f64::from(compute.cores));
        // A size in megabytes stays exact as a float far beyond any phone's memory.
        has.insert("memory_mb".to_string(), compute.memory_mb as f64);
    }
    if let Some(storage) = &capabilities.storage {
        has.insert("storage_total_mb".to_string(), storage.total_mb as f64);
    }
    DeviceInfo {
        id: manifest.device_id.clone(),
        tier: match tier {
            WireTier::Personal => Tier::Personal,
            WireTier::Worker => Tier::Worker,
        },
        capabilities: has,
        // The bridge sends tasks and answers approvals. It takes no offers in version 1.
        slots: match manifest.program {
            Program::Bridge => 0,
            Program::Worker => manifest.limits.concurrent_tasks,
        },
    }
}

/// A tier as a message may carry it: only a paired phone has one.
pub fn wire_tier(tier: Tier) -> Option<WireTier> {
    match tier {
        Tier::Personal => Some(WireTier::Personal),
        Tier::Worker => Some(WireTier::Worker),
        Tier::Local | Tier::Untrusted => None,
    }
}
