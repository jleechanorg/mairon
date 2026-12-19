use super::{imsg_contract, ledger};

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Unreadable,
    UnportedAttachment,
    Ledger(ledger::Error),
}

/// A read-only replay primitive. The caller supplies the bounded history of
/// the already-resolved one-to-one chat. This code cannot open a listener,
/// invoke a send path, or substitute one recipient or pairing for another.
pub(crate) fn replay_plain_reply(
    ledger: &ledger::Ledger,
    history: &[u8],
    peer: &str,
    id: &str,
    revision: &str,
    observed_at: f64,
) -> Result<bool, Error> {
    let Some(reply) =
        imsg_contract::tagged_reply(history, peer, id).map_err(|_| Error::Unreadable)?
    else {
        return Ok(false);
    };
    // Do not turn a partial answer into a final reply receipt. This includes
    // attachment rows whose path or identifier is missing.
    if reply.saw_attachments {
        return Err(Error::UnportedAttachment);
    }
    let (body, track) = track_trailer(&reply.text);
    ledger
        .record_plain_reply(id, revision, body, track, observed_at)
        .map_err(Error::Ledger)
}

pub(crate) fn track_trailer(text: &str) -> (&str, Option<&str>) {
    let Some((body, end)) = text.trim_end().rsplit_once('\n') else {
        return (text, None);
    };
    let Some(id) = end.trim_matches('\r').strip_prefix("Track: ") else {
        return (text, None);
    };
    let mut bytes = id.bytes();
    let valid = (2..=81).contains(&id.len())
        && bytes.next().is_some_and(|b| b.is_ascii_alphanumeric())
        && bytes.all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b));
    if !valid || body.trim().is_empty() {
        return (text, None);
    }
    (body.trim_end(), Some(id))
}
