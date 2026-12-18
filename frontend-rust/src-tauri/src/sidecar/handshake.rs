//! Parsing of the sidecar's `SPINX_READY <json>` stdout line.

use crate::contracts::Handshake;
use crate::error::SidecarError;

/// Prefix of the single readiness line the sidecar prints on stdout.
pub const READY_PREFIX: &str = "SPINX_READY ";

/// Protocol major version spoken by this build. Must match `PROTOCOL_VERSION` in
/// `packages/spinx-contracts/src/spinx_contracts/system.py` (checked by a unit test).
pub const PROTOCOL_VERSION: i64 = 1;

/// Returns `Ok(None)` for ordinary output lines, the parsed handshake for the ready line, or an
/// error when the ready line is malformed or announces another protocol version.
pub fn parse_ready_line(line: &str) -> Result<Option<Handshake>, SidecarError> {
    let line = line.trim_end_matches(['\r', '\n']);
    let Some(json) = line.strip_prefix(READY_PREFIX) else {
        return Ok(None);
    };
    let handshake: Handshake = serde_json::from_str(json)
        .map_err(|e| SidecarError::InvalidHandshake(format!("{e}: {json}")))?;
    if handshake.protocol != PROTOCOL_VERSION {
        return Err(SidecarError::ProtocolMismatch {
            expected: PROTOCOL_VERSION,
            actual: handshake.protocol,
        });
    }
    handshake_port(&handshake)?;
    Ok(Some(handshake))
}

/// TCP port announced in the handshake (the generated type is a `NonZeroU64`).
pub fn handshake_port(handshake: &Handshake) -> Result<u16, SidecarError> {
    u16::try_from(handshake.port.get()).map_err(|_| {
        SidecarError::InvalidHandshake(format!("cổng không hợp lệ: {}", handshake.port))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ignores_ordinary_lines() {
        assert!(parse_ready_line("hello").unwrap().is_none());
        assert!(parse_ready_line("").unwrap().is_none());
    }

    #[test]
    fn parses_ready_line_with_crlf() {
        let line =
            "SPINX_READY {\"protocol\":1,\"port\":53211,\"pid\":42,\"version\":\"0.1.0\"}\r\n";
        let hs = parse_ready_line(line).unwrap().expect("handshake");
        assert_eq!(handshake_port(&hs).unwrap(), 53211);
        assert_eq!(hs.pid, 42);
        assert_eq!(hs.version, "0.1.0");
    }

    #[test]
    fn rejects_protocol_mismatch() {
        let line = "SPINX_READY {\"protocol\":2,\"port\":1,\"pid\":1,\"version\":\"x\"}";
        assert!(matches!(
            parse_ready_line(line),
            Err(SidecarError::ProtocolMismatch {
                expected: 1,
                actual: 2
            })
        ));
    }

    #[test]
    fn rejects_malformed_json_and_bad_port() {
        assert!(matches!(
            parse_ready_line("SPINX_READY {not json"),
            Err(SidecarError::InvalidHandshake(_))
        ));
        for port in ["0", "70000"] {
            let line = format!(
                "SPINX_READY {{\"protocol\":1,\"port\":{port},\"pid\":1,\"version\":\"x\"}}"
            );
            assert!(
                matches!(
                    parse_ready_line(&line),
                    Err(SidecarError::InvalidHandshake(_))
                ),
                "port {port}"
            );
        }
    }

    #[test]
    fn protocol_version_matches_generated_schema() {
        let schema: serde_json::Value = serde_json::from_str(include_str!(
            "../../../../contracts/schema/contracts.schema.json"
        ))
        .unwrap();
        let description = schema["description"].as_str().unwrap();
        assert!(
            description.contains(&format!("protocol v{PROTOCOL_VERSION}.")),
            "schema says: {description}"
        );
    }
}
