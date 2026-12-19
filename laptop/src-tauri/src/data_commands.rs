//! Backup, export, restore and import, as the web view asks for them (ADR 0007, points 14 to 16;
//! ADR 0018).
//!
//! The folder comes from the dialog the owner opened; the core checks it. A restore or an import
//! replaces the data, so it is checked now, staged, and carried out when the app starts again,
//! before the core opens the database.

use std::path::{Path, PathBuf};

use geeg_core::{BackupInfo, ExportInfo, Made, Runtime, Staged, check_backup, check_export, stage};
use serde::Deserialize;

use crate::commands::UiError;

/// What the owner asked to bring back.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Bring {
    Restore,
    Import,
}

fn folder_of(text: &str) -> Result<PathBuf, UiError> {
    let path = PathBuf::from(text.trim());
    if text.trim().is_empty() || !path.is_absolute() {
        return Err(UiError {
            code: "bad_request".to_string(),
            message: "Choose a folder with the folder picker.".to_string(),
        });
    }
    Ok(path)
}

/// Makes a backup in a new folder inside `folder`. The database part is done inside the core; the
/// artifacts are copied after it, so the app is not held up by them.
pub fn data_backup(runtime: &Runtime, folder: &str) -> Result<Made, UiError> {
    let parent = folder_of(folder)?;
    let copying = runtime.call(|engine, now| engine.begin_backup(now, &parent))?;
    Ok(copying.finish()?)
}

/// Writes an export in a new folder inside `folder`. It is plain text; the screen says so first.
pub fn data_export(runtime: &Runtime, folder: &str) -> Result<Made, UiError> {
    let parent = folder_of(folder)?;
    let copying = runtime.call(|engine, now| engine.begin_export(now, &parent))?;
    Ok(copying.finish()?)
}

pub fn data_check_backup(folder: &str) -> Result<BackupInfo, UiError> {
    Ok(check_backup(&folder_of(folder)?, &geeg_secrets::Dpapi)?)
}

pub fn data_check_export(folder: &str) -> Result<ExportInfo, UiError> {
    Ok(check_export(&folder_of(folder)?)?)
}

/// Checks the backup or export again and leaves it for the next start. The caller restarts the
/// app.
pub fn data_stage(data_dir: &Path, bring: Bring, folder: &str) -> Result<(), UiError> {
    let folder = folder_of(folder)?;
    let staged = match bring {
        Bring::Restore => Staged::Restore {
            folder,
            checked: None,
        },
        Bring::Import => Staged::Import {
            folder,
            checked: None,
        },
    };
    Ok(stage(data_dir, &staged, &geeg_secrets::Dpapi)?)
}
