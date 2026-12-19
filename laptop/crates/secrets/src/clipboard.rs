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
use windows::Win32::System::Memory::{GlobalLock, GlobalSize, GlobalUnlock};
use windows::Win32::System::Ole::CF_UNICODETEXT;
use zeroize::Zeroize;

use crate::{Secret, SecretsError};

/// The longest text taken from the clipboard. A key is far shorter.
const LONGEST: usize = 4_096;

/// The text at the start of a block of UTF-16 units: up to its first 0, and at most [`LONGEST`]
/// units. A block without a 0 gives everything in it, and never more.
fn text_units(block: &[u16]) -> &[u16] {
    let block = &block[..block.len().min(LONGEST)];
    let end = block
        .iter()
        .position(|&unit| unit == 0)
        .unwrap_or(block.len());
    &block[..end]
}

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
    // SAFETY: `memory` is the clipboard's own block; this asks its size in bytes, 0 on failure.
    let size = unsafe { GlobalSize(memory) };
    // SAFETY: `memory` is the clipboard's own block of text; locking gives a pointer to it that
    // stays valid until it is unlocked below.
    let pointer = unsafe { GlobalLock(memory) }.cast::<u16>();
    if pointer.is_null() {
        return Ok(None);
    }
    // Text should end in a 0, but a block without one is read to its end and no further.
    let length = (size / 2).min(LONGEST);
    // SAFETY: the pointer is not null, and the block it points at holds `size` bytes, so
    // `length` UTF-16 units from it lie inside the block. A locked block is aligned to at least
    // 8 bytes, which is enough for u16. Nothing writes to it while the clipboard is open, and
    // the slice is copied and let go before the block is unlocked.
    let mut units = text_units(unsafe { std::slice::from_raw_parts(pointer, length) }).to_vec();
    // SAFETY: the block was locked above and is unlocked once, here.
    let _ = unsafe { GlobalUnlock(memory) };
    let mut text = String::from_utf16_lossy(&units);
    units.zeroize();
    let trimmed = text.trim().to_string();
    text.zeroize();
    if trimmed.is_empty() {
        return Ok(None);
    }
    Ok(Some(Secret::new(trimmed.into_bytes())))
}

#[cfg(test)]
mod tests {
    use super::{LONGEST, text_units};

    fn utf16(text: &str) -> Vec<u16> {
        text.encode_utf16().collect()
    }

    #[test]
    fn the_text_ends_at_its_first_zero() {
        assert_eq!(text_units(&utf16("key\0rest\0")), utf16("key").as_slice());
        assert!(text_units(&utf16("\0key")).is_empty());
    }

    #[test]
    fn a_block_without_a_zero_is_read_to_its_end_and_no_further() {
        let block = utf16("no zero here");
        assert_eq!(text_units(&block), block.as_slice());
        assert!(text_units(&[]).is_empty());
    }

    #[test]
    fn no_more_than_the_longest_text_is_taken() {
        let block = vec![u16::from(b'a'); LONGEST + 10];
        assert_eq!(text_units(&block).len(), LONGEST);
        let mut ended = vec![u16::from(b'a'); LONGEST + 10];
        ended[LONGEST + 5] = 0;
        assert_eq!(text_units(&ended).len(), LONGEST);
    }
}
