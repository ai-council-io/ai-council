//! The certificates the program trusts: the operating system's, as curl trusts them. A bundled
//! set would refuse a Council behind an internal CA that curl accepts (measured, HK-2 plan step 0).
//!
//! What it does not do:
//! - on Windows it takes the store's roots and checks no revocation, while curl's Schannel does:
//!   a CA with no reachable CRL works here and fails for curl;
//! - on macOS it reads the system keychains through `/usr/bin/security` (about 18 ms a call,
//!   uncached) and honours no per-certificate trust setting; the login keychain is not read. The
//!   framework that would do better cannot be linked from Linux. The choice is HK-3's.

use ureq::tls::Certificate;

#[cfg(not(target_os = "macos"))]
pub fn trust_anchors() -> Vec<Certificate<'static>> {
    rustls_native_certs::load_native_certs()
        .certs
        .iter()
        .map(|der| Certificate::from_der(der.as_ref()).to_owned())
        .collect()
}

#[cfg(target_os = "macos")]
pub fn trust_anchors() -> Vec<Certificate<'static>> {
    const KEYCHAINS: [&str; 2] = [
        "/System/Library/Keychains/SystemRootCertificates.keychain",
        "/Library/Keychains/System.keychain",
    ];
    KEYCHAINS
        .iter()
        .flat_map(|keychain| exported(keychain))
        .collect()
}

#[cfg(target_os = "macos")]
fn exported(keychain: &str) -> Vec<Certificate<'static>> {
    let output = std::process::Command::new("/usr/bin/security")
        .args(["find-certificate", "-a", "-p", keychain])
        .stderr(std::process::Stdio::null())
        .output();
    let Ok(output) = output else {
        return Vec::new();
    };
    ureq::tls::parse_pem(&output.stdout)
        .filter_map(|item| match item {
            Ok(ureq::tls::PemItem::Certificate(cert)) => Some(cert.to_owned()),
            _ => None,
        })
        .collect()
}
