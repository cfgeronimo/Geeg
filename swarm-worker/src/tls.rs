//! TLS for the worker: version 1.3 only, and trust in exactly one certificate, the one whose
//! fingerprint was learned at pairing (`docs/PROTOCOL.md`, sections 3 and 4). For the one
//! pairing exchange, any certificate is taken and its fingerprint kept, to go into the check
//! string the owner compares.

use std::sync::{Arc, Mutex};

use geeg_protocol::pairing;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{ClientConfig, DigitallySignedStruct, SignatureScheme};

/// The same provider as the laptop's (ADR 0014).
#[allow(deprecated)]
pub fn provider() -> Arc<CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

/// What the worker trusts: one fingerprint, or, while pairing, whatever it is shown.
#[derive(Debug)]
enum Trust {
    Pinned([u8; 32]),
    /// The fingerprint of the certificate seen, for the check string.
    Pairing(Arc<Mutex<Option<[u8; 32]>>>),
}

#[derive(Debug)]
struct Verifier {
    trust: Trust,
    provider: Arc<CryptoProvider>,
}

impl ServerCertVerifier for Verifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        let seen = pairing::fingerprint(end_entity.as_ref());
        match &self.trust {
            Trust::Pinned(pin) if *pin == seen => Ok(ServerCertVerified::assertion()),
            Trust::Pinned(_) => Err(rustls::Error::General(
                "the laptop's certificate is not the one paired with".to_string(),
            )),
            Trust::Pairing(seen_slot) => {
                if let Ok(mut slot) = seen_slot.lock() {
                    *slot = Some(seen);
                }
                Ok(ServerCertVerified::assertion())
            }
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

fn config(trust: Trust) -> Arc<ClientConfig> {
    let provider = provider();
    let config = ClientConfig::builder_with_provider(provider.clone())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .expect("ring supports TLS 1.3")
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(Verifier { trust, provider }))
        .with_no_client_auth();
    Arc::new(config)
}

/// Trusts only the certificate with this fingerprint.
pub fn pinned(fingerprint: [u8; 32]) -> Arc<ClientConfig> {
    config(Trust::Pinned(fingerprint))
}

/// Takes any certificate, and puts its fingerprint in `seen`. For pairing only.
pub fn pairing(seen: Arc<Mutex<Option<[u8; 32]>>>) -> Arc<ClientConfig> {
    config(Trust::Pairing(seen))
}
