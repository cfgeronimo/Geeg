//! Windows DPAPI: `CryptProtectData` and `CryptUnprotectData` for the current Windows user.
//!
//! DPAPI ties a blob to this Windows account on this machine. No password is ever asked for, and
//! no window is shown (ADR 0007). A program running as the same user could ask Windows to unwrap
//! a blob; that fits the model of one owner on their own laptop.
//!
//! This is the one module in the workspace that needs `unsafe`: the two Windows calls take raw
//! pointers. Each block says why it is sound.
#![allow(unsafe_code)]

use windows::Win32::Foundation::{HLOCAL, LocalFree};
use windows::Win32::Security::Cryptography::{
    CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData,
};
use windows::core::PCWSTR;
use zeroize::Zeroize;

use crate::{Protector, Secret, SecretsError};

/// Extra bytes mixed into every blob, so a blob made by another program for the same user is not
/// taken for one of ours. It is not a secret.
const ENTROPY: &[u8] = b"app.geeg.harness/secrets/v1";

/// The DPAPI adapter.
pub struct Dpapi;

fn blob_of(bytes: &[u8]) -> Result<CRYPT_INTEGER_BLOB, ()> {
    Ok(CRYPT_INTEGER_BLOB {
        cbData: u32::try_from(bytes.len()).map_err(|_| ())?,
        pbData: bytes.as_ptr().cast_mut(),
    })
}

/// Copies what Windows returned and gives Windows' buffer back. `wipe` clears the buffer first,
/// for output that is a secret.
fn take(output: CRYPT_INTEGER_BLOB, wipe: bool) -> Vec<u8> {
    if output.pbData.is_null() {
        return Vec::new();
    }
    // SAFETY: on success Windows set `pbData` to a buffer of `cbData` bytes that it allocated
    // with LocalAlloc and that nothing else refers to. It is read once, optionally cleared, and
    // freed once, here.
    unsafe {
        let buffer = std::slice::from_raw_parts_mut(output.pbData, output.cbData as usize);
        let copy = buffer.to_vec();
        if wipe {
            buffer.zeroize();
        }
        let _ = LocalFree(Some(HLOCAL(output.pbData.cast())));
        copy
    }
}

impl Protector for Dpapi {
    fn protect(&self, secret: &Secret) -> Result<Vec<u8>, SecretsError> {
        let input = blob_of(secret.expose()).map_err(|()| SecretsError::Protect { code: 0 })?;
        let entropy = blob_of(ENTROPY).map_err(|()| SecretsError::Protect { code: 0 })?;
        let mut output = CRYPT_INTEGER_BLOB::default();
        // SAFETY: `input` and `entropy` point at slices that live until the call returns, and
        // Windows only reads them. `output` is a valid place for Windows to write its result.
        let result = unsafe {
            CryptProtectData(
                &input,
                PCWSTR::null(),
                Some(&entropy),
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        };
        result.map_err(|error| SecretsError::Protect {
            code: error.code().0,
        })?;
        Ok(take(output, false))
    }

    fn unprotect(&self, blob: &[u8]) -> Result<Secret, SecretsError> {
        let input = blob_of(blob).map_err(|()| SecretsError::Unprotect { code: 0 })?;
        let entropy = blob_of(ENTROPY).map_err(|()| SecretsError::Unprotect { code: 0 })?;
        let mut output = CRYPT_INTEGER_BLOB::default();
        // SAFETY: as in `protect`. Windows only reads `input` and `entropy`, and writes `output`.
        let result = unsafe {
            CryptUnprotectData(
                &input,
                None,
                Some(&entropy),
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        };
        result.map_err(|error| SecretsError::Unprotect {
            code: error.code().0,
        })?;
        Ok(Secret::new(take(output, true)))
    }
}
