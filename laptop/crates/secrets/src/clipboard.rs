//! Taking a key from the Windows clipboard, so that it never passes through the web view (hard
//! rule 8): the owner copies the key, and the app reads it here, keeps it under DPAPI, and
//! empties the clipboard.
//!
//! Like `dpapi.rs`, this module needs `unsafe` for the Windows calls. Each block says why it is
//! sound.
#![allow(unsafe_code)]

use windows::Win32::Foundation::{HANDLE, HGLOBAL};
use windows::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, IsClipboardFormatAvailable, OpenClipboard,
};
use windows::Win32::System::Memory::{GlobalLock, GlobalUnlock};
use windows::Win32::System::Ole::CF_UNICODETEXT;
use zeroize::Zeroize;

use crate::{Secret, SecretsError};

/// The longest text taken from the clipboard. A key is far shorter.
const LONGEST: usize = 4_096;

/// Closes the clipboard however the reading ends.
struct Open;

impl Drop for Open {
    fn drop(&mut self) {
        // SAFETY: only made after `OpenClipboard` succeeded on this thread.
        let _ = unsafe { CloseClipboard() };
    }
}

/// Empties the clipboard, once what it held was taken.
pub fn empty() -> Result<(), SecretsError> {
    let failed = |error: windows::core::Error| SecretsError::Clipboard {
        code: error.code().0,
    };
    // SAFETY: opening the clipboard for this thread, with no window; closed by `Open`'s drop.
    unsafe { OpenClipboard(None) }.map_err(failed)?;
    let _open = Open;
    // SAFETY: the clipboard is open on this thread.
    unsafe { EmptyClipboard() }.map_err(failed)
}

/// The text on the clipboard, trimmed. `None` when it holds no text. The clipboard is left as
/// it is: [`empty`] it once the text proved to be what was wanted.
pub fn read_text() -> Result<Option<Secret>, SecretsError> {
    let failed = |error: windows::core::Error| SecretsError::Clipboard {
        code: error.code().0,
    };
    // SAFETY: opening the clipboard for this thread, with no window; closed by `Open`'s drop.
    unsafe { OpenClipboard(None) }.map_err(failed)?;
    let _open = Open;
    let format = u32::from(CF_UNICODETEXT.0);
    // SAFETY: asks about a standard format; no pointer is involved.
    if unsafe { IsClipboardFormatAvailable(format) }.is_err() {
        return Ok(None);
    }
    // SAFETY: the clipboard is open; the handle stays valid until it is closed or emptied, and
    // is only read below, before either.
    let handle: HANDLE = unsafe { GetClipboardData(format) }.map_err(failed)?;
    let memory = HGLOBAL(handle.0);
    // SAFETY: `memory` is the clipboard's own block of text; locking gives a pointer to it that
    // stays valid until it is unlocked below.
    let pointer = unsafe { GlobalLock(memory) }.cast::<u16>();
    if pointer.is_null() {
        return Ok(None);
    }
    let mut units = Vec::new();
    // SAFETY: CF_UNICODETEXT is text ending in a 0; it is read up to that 0, and no further
    // than LONGEST units.
    unsafe {
        while units.len() < LONGEST {
            let unit = *pointer.add(units.len());
            if unit == 0 {
                break;
            }
            units.push(unit);
        }
        let _ = GlobalUnlock(memory);
    }
    let mut text = String::from_utf16_lossy(&units);
    units.zeroize();
    let trimmed = text.trim().to_string();
    text.zeroize();
    if trimmed.is_empty() {
        return Ok(None);
    }
    Ok(Some(Secret::new(trimmed.into_bytes())))
}
