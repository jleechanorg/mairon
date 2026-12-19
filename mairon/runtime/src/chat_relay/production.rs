/// The code path is present so the login bundle can use a fixed command.
/// This release manifest must not become ready until all installed operations
/// have matched the existing protocol in isolated and paired no-send proofs.
/// It cannot be overridden by environment, a flag, or persisted user state.
const MISSING: &[&str] = &[
    "native_transcript_delta_and_legacy_receipts",
    "attachments_and_reply_media",
    "paired_dot_and_https_dispatch",
    "saved_removals_and_review_actions",
];

pub(crate) struct WirePermit(());

pub(crate) fn require() -> Result<WirePermit, &'static [&'static str]> {
    if MISSING.is_empty() {
        Ok(WirePermit(()))
    } else {
        Err(MISSING)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn incomplete_native_route_manifest_cannot_claim_the_login_socket() {
        let result = require();
        assert!(result.is_err());
        assert!(result
            .err()
            .unwrap()
            .contains(&"attachments_and_reply_media"));
    }
}
