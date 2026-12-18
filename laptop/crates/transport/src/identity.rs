//! The laptop's own certificate (ADR 0008, point 2).
//!
//! It is self-signed and made once, on the first start. Phones trust its fingerprint, which
//! they learn at pairing, and nothing else, so it is never replaced by itself: a new
//! certificate would unpair every phone. Its private key is wrapped by DPAPI and kept in its
//! own file, outside the database.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use geeg_protocol::pairing;
use geeg_secrets::{Protector, Secret};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer};

use crate::TransportError;

const CERTIFICATE_FILE: &str = "geeg-harness.cert";
const KEY_FILE: &str = "geeg-harness.tlskey";

/// The name inside the certificate. Phones do not check it: they check the fingerprint.
const SUBJECT: &str = "geeg-harness.local";

/// The certificate and its private key.
pub struct Identity {
    certificate: Vec<u8>,
    /// PKCS#8, in DER form.
    key: Secret,
}

impl Identity {
    /// Reads the certificate and its key from `dir`, or makes them on the first start.
    ///
    /// A certificate whose key is gone is not replaced: the caller reports it, and the owner
    /// decides whether to start over, because every phone would have to be paired again.
    pub fn load_or_create(
        dir: &Path,
        protector: &dyn Protector,
    ) -> Result<Identity, TransportError> {
        let certificate_path = dir.join(CERTIFICATE_FILE);
        let key_path = dir.join(KEY_FILE);
        match (certificate_path.exists(), key_path.exists()) {
            (true, true) => {
                let certificate =
                    fs::read(&certificate_path).map_err(io("read the certificate"))?;
                let blob = fs::read(&key_path).map_err(io("read the certificate's key"))?;
                let key = protector
                    .unprotect(&blob)
                    .map_err(|_| TransportError::KeyUnreadable)?;
                Ok(Identity { certificate, key })
            }
            (true, false) => Err(TransportError::KeyUnreadable),
            // No certificate: no phone can have paired with it, so it is safe to make one. A
            // key file without a certificate is what a start that was cut off leaves behind.
            (false, _) => {
                let identity = Identity::generate()?;
                fs::create_dir_all(dir).map_err(io("make the data folder"))?;
                let blob = protector
                    .protect(&identity.key)
                    .map_err(|_| TransportError::KeyUnreadable)?;
                // The key first: a certificate must never be on the disk without its key.
                write_whole(&key_path, &blob)?;
                write_whole(&certificate_path, &identity.certificate)?;
                Ok(identity)
            }
        }
    }

    fn generate() -> Result<Identity, TransportError> {
        let failed = |_| TransportError::Tls("the certificate could not be made".to_string());
        // P-256 with SHA-256, named here so that the kind of key is not a library's default.
        let key = rcgen::KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256).map_err(failed)?;
        let certificate = rcgen::CertificateParams::new(vec![SUBJECT.to_string()])
            .map_err(failed)?
            .self_signed(&key)
            .map_err(failed)?;
        Ok(Identity {
            certificate: certificate.der().to_vec(),
            key: Secret::new(key.serialize_der()),
        })
    }

    /// SHA-256 of the certificate in DER form: what a phone pins.
    pub fn fingerprint(&self) -> [u8; 32] {
        pairing::fingerprint(&self.certificate)
    }

    pub fn certificate_der(&self) -> &[u8] {
        &self.certificate
    }

    /// TLS 1.3 only, this one certificate, and no client certificate: a phone proves itself
    /// one layer up, by signing a challenge.
    pub(crate) fn tls_config(&self) -> Result<Arc<rustls::ServerConfig>, TransportError> {
        let failed = |error: rustls::Error| TransportError::Tls(error.to_string());
        let provider = provider();
        let certificate = CertificateDer::from(self.certificate.clone());
        let key = PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(self.key.expose().to_vec()));
        let mut config = rustls::ServerConfig::builder_with_provider(provider)
            .with_protocol_versions(&[&rustls::version::TLS13])
            .map_err(failed)?
            .with_no_client_auth()
            .with_single_cert(vec![certificate], key)
            .map_err(failed)?;
        config.alpn_protocols = vec![b"http/1.1".to_vec()];
        Ok(Arc::new(config))
    }
}

/// The `ring` cryptography of rustls. rustls marks it as deprecated because it has no
/// post-quantum key exchange; the other provider needs a C build chain this laptop's builds are
/// kept free of. A phone on the home network that pins this certificate is served well by it.
#[allow(deprecated)]
pub(crate) fn provider() -> Arc<rustls::crypto::CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

fn io(what: &'static str) -> impl Fn(std::io::Error) -> TransportError {
    move |error| TransportError::Io {
        what,
        kind: error.kind(),
    }
}

/// Writes a file so that it is either whole or not there.
fn write_whole(path: &Path, bytes: &[u8]) -> Result<(), TransportError> {
    let mut partial: PathBuf = path.to_path_buf();
    partial.set_extension("partial");
    fs::write(&partial, bytes).map_err(io("write a certificate file"))?;
    fs::rename(&partial, path).map_err(io("write a certificate file"))
}
