"""Opt-in transcript proof for a relay with independent provider receipts.

A page or a legacy ledger field is not an association. The constructor's
receipt source is a trusted, local adapter, not an HTTP request field. This
slice is exercised by a synthetic adapter; the installed imsg transport does
not supply it. Without an adapter the existing transcript remains unchanged.
"""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
import uuid


CONTRACT = "scope-receipts-v1"
REVIEW_ROW_VERSION = "review-row-v2"
MAX_REVIEW_ROW_BYTES = 512 * 1024
MAX_SCOPE_ASSOCIATIONS = 2048
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_OPAQUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,255}\Z")


def _encode(parts):
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class ProofScope:
    binding: str
    epoch: str


@dataclass(frozen=True)
class ProviderAssociation:
    """A local provider's immutable acknowledgment, not a canonical guess.

    event identifies its own authoritative observation. ledger_digest is
    optional and must come from that same observation's exact dispatch data;
    absence proves an association, not permission to mix ledger content.
    """

    scope: ProofScope
    direction: str
    logical_id: str
    guid: str
    event: str
    ledger_digest: str | None = None



@dataclass(frozen=True)
class ProviderSnapshot:
    """Complete authority observations for this scope, not a page or cursor.

    A provider with incomplete/uncertain coverage must return None, never a
    prefix of a snapshot. Ambiguous claims remain in the complete snapshot.
    """

    scope: ProofScope
    associations: tuple[ProviderAssociation, ...]

def ledger_digest(turn):
    """Bind an outgoing overlay to its exact persisted text and upload intent."""
    if not isinstance(turn, dict):
        return None
    text = turn.get("text")
    if not isinstance(text, str):
        return None
    upload = turn.get("upload")
    try:
        encoded = _encode([text, upload])
    except (TypeError, ValueError, UnicodeError):
        return None
    return hashlib.sha256(encoded).hexdigest()


def _valid_claim(association, scope):
    if type(association) is not ProviderAssociation or association.scope != scope:
        return False
    try:
        canonical = str(uuid.UUID(association.logical_id)) == association.logical_id
    except (ValueError, TypeError, AttributeError):
        return False
    fields = (association.guid, association.event)
    if not canonical or not all(isinstance(x, str) and _OPAQUE.fullmatch(x) for x in fields):
        return False
    if association.guid.startswith("turn:") or association.direction not in ("out", "in"):
        return False
    if association.ledger_digest is not None and (
        association.direction != "out" or not isinstance(association.ledger_digest, str)
        or not _HEX.fullmatch(association.ledger_digest)
    ):
        return False
    return True



@dataclass(frozen=True)
class ReviewRoute:
    """Exact negotiated route identity; never supplied by an HTTP caller."""
    contract: str
    lane: str
    account: str
    conversation: str
    epoch: str
    revision: str
    pairingGeneration: str
    provenanceBinding: str


@dataclass(frozen=True)
class ReviewIdentity:
    repository: str
    number: int
    head: str
    workflow: str


@dataclass(frozen=True)
class ReviewAssociation:
    route: ReviewRoute
    row_guid: str
    row_revision: str
    review: ReviewIdentity
    row_revision_version: str | None = None


@dataclass(frozen=True)
class ReviewCardRecord:
    review: ReviewIdentity
    title: str
    evidence: tuple[str, ...] = ()
    keyDetail: str | None = None
    prodLoc: tuple[int, int] | None = None
    blockers: tuple[tuple[str, str], ...] | None = None
    verdict: str | None = None


@dataclass(frozen=True)
class ReviewSnapshot:
    """Complete current route observations, not an account-wide PR listing."""
    route: ReviewRoute
    associations: tuple[ReviewAssociation, ...]
    cards: tuple[ReviewCardRecord, ...]
    complete: bool


def _review_utf8(value, limit):
    if value is None:
        return True
    if type(value) is not str or len(value) > limit:
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeError:
        return False


def review_row_bytes(row):
    """Private v2 digest input: native attachment tuples, never display descriptors."""
    flags = ("from_me", "peer", "edited", "retracted", "failed", "truncated")
    fields = ("guid", "rowid", "ts", "text", "orig", "review_attachments")
    if type(row) is not dict or set(row) != set((*flags, *fields)):
        return None
    if any(type(row[key]) is not bool for key in flags):
        return None
    guid = row["guid"]
    if (type(guid) is not str or len(guid) > 128 or not _OPAQUE.fullmatch(guid)
            or guid.startswith(("turn:", "placeholder:"))):
        return None
    if (type(row["rowid"]) is not int or not 0 < row["rowid"] <= 2**63 - 1
            or type(row["ts"]) is not int or not -2**63 <= row["ts"] <= 2**63 - 1):
        return None
    if not _review_utf8(row["text"], 65536) or not _review_utf8(row["orig"], 256):
        return None
    if (row["from_me"] or not row["peer"] or row["edited"] or row["retracted"]
            or row["failed"] or row["truncated"]):
        return None
    attachments = row.get("review_attachments")
    if type(attachments) not in (list, tuple) or len(attachments) > 32:
        return None  # Missing/native-invalid data is not an empty observation.
    seen, ordered = set(), []
    for entry in attachments:
        if type(entry) not in (list, tuple) or len(entry) != 5:
            return None
        ident, name, filename, mime, size = entry
        if (type(ident) is not int or not 0 < ident <= 2**63 - 1 or ident in seen
                or (size is not None and (type(size) is not int or not 0 <= size <= 2**63 - 1))):
            return None
        for value, limit in ((name, 4096), (filename, 4096), (mime, 256)):
            if not _review_utf8(value, limit):
                return None
        seen.add(ident)
        ordered.append(entry)
    ordered.sort(key=lambda entry: entry[0])
    parts = [REVIEW_ROW_VERSION, row["guid"], row["rowid"], row["ts"], row["text"],
             row["orig"], ordered]
    # Bound the private encoded observation, not the display text or raw
    # attachment lengths. JSON escapes can multiply even short native fields.
    encoded = bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(parts):
        data = chunk.encode("utf-8")
        if len(data) > MAX_REVIEW_ROW_BYTES - len(encoded):
            return None
        encoded.extend(data)
    return bytes(encoded)


def review_row_revision(row):
    """Fingerprint exact native v2 observation without exposing private inputs."""
    try:
        data = review_row_bytes(row)
        return hashlib.sha256(data).hexdigest() if data is not None else None
    except (TypeError, ValueError, UnicodeError):
        return None


def _valid_review_identity(identity):
    return (type(identity) is ReviewIdentity and isinstance(identity.repository, str)
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", identity.repository)
            and not any(part in (".", "..") for part in identity.repository.split("/"))
            and type(identity.number) is int and 0 < identity.number <= 2**63 - 1
            and isinstance(identity.head, str) and re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", identity.head)
            and isinstance(identity.workflow, str) and 0 < len(identity.workflow) <= 120
            and bool(identity.workflow.strip()))


def _review_card(record):
    try:
        from .mairon_reviews import _safe_text, _validated_details
    except ImportError:
        from mairon_reviews import _safe_text, _validated_details
    if (type(record) is not ReviewCardRecord or not _valid_review_identity(record.review)
            or not isinstance(record.title, str) or len(record.title) > 200 or not isinstance(record.evidence, tuple)
            or len(record.evidence) > 50 or not all(isinstance(item, str) and len(item) <= 800 for item in record.evidence)):
        return None
    details = {}
    if record.keyDetail is not None:
        details["keyDetail"] = record.keyDetail
    if record.prodLoc is not None:
        if type(record.prodLoc) is not tuple or len(record.prodLoc) != 2:
            return None
        details["prodLoc"] = dict(zip(("added", "deleted"), record.prodLoc))
    if record.blockers is not None:
        if type(record.blockers) is not tuple or any(type(row) is not tuple or len(row) != 2 for row in record.blockers):
            return None
        details["blockers"] = [{"kind": kind, "label": label} for kind, label in record.blockers]
    if record.verdict is not None:
        details["verdict"] = record.verdict
    details = _validated_details(details)
    if details is None:
        return None
    identity = record.review
    if _safe_text(identity.workflow, 120) != identity.workflow:
        return None  # A scrubbed/collapsed workflow is not an exact identity.
    return {**vars(identity), "title": _safe_text(record.title, 200),
            "url": f"https://github.com/{identity.repository}/pull/{identity.number}",
            "decisions": False, "needsDecision": False,
            "evidence": [_safe_text(item, 800) for item in record.evidence],
            **details}


class TranscriptProof:
    contract = CONTRACT

    def __init__(self, state, pairing, source):
        self.path = state / "thread-associations.sqlite3"
        self.key_path = state / "thread-proof-integrity.key"
        self.pairing, self.source = pairing, source

    def _key(self):
        """A private, purpose-specific server key, never the pairing bearer."""
        self.key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.key_path.exists():
            fd, temporary = tempfile.mkstemp(prefix=".thread-proof-key-", dir=self.key_path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(secrets.token_bytes(32))
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, self.key_path)
                except FileExistsError:
                    pass  # Another relay writer atomically installed the key.
            finally:
                os.unlink(temporary)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(self.key_path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size != 32):
                raise PermissionError("thread proof key is not private or valid")
            return stream.read(32)

    def scope(self, key, peer, epoch):
        account = self.source.verified_account
        if not isinstance(account, str) or not _OPAQUE.fullmatch(account):
            return None
        seal = hmac.digest(key, _encode(["scope", CONTRACT, self.pairing, account, "instinct", peer]), "sha256").hex()
        return ProofScope(seal, epoch)

    def negotiation(self, peer, epoch, revision):
        """Scope advertised only by an authenticated relay with a receipt adapter."""
        try:
            key = self._key()
            scope = self.scope(key, peer, epoch)
            account = self.source.verified_account
            if scope is None or self.scope(key, peer, epoch) != scope or not _HEX.fullmatch(revision):
                return None
        except (AttributeError, OSError, TypeError, ValueError):
            return None

        def tag(label, value):
            return hmac.digest(key, _encode(["negotiation", CONTRACT, label, value]), "sha256").hex()

        return {
            "contract": CONTRACT,
            "lane": "instinct",
            "account": tag("account", account),
            "conversation": tag("conversation", peer),
            "pairingGeneration": tag("pairing", self.pairing),
            "provenanceBinding": scope.binding,
            "epoch": scope.epoch,
            "revision": revision,
        }


    def review_links(self, peer, epoch, revision, lookup, fresh_lookup):
        """Emit optional read-only metadata from an independently typed local adapter."""
        try:
            advertised = self.negotiation(peer, epoch, revision)
            if advertised is None:
                return None
            route = ReviewRoute(**advertised)
            snapshot = self.source.review_snapshot(route)
            if (type(snapshot) is not ReviewSnapshot or snapshot.route != route
                    or snapshot.complete is not True or type(snapshot.associations) is not tuple
                    or type(snapshot.cards) is not tuple or len(snapshot.associations) > 100
                    or len(snapshot.cards) > 100):
                return None
            claims, cards = {}, {}
            for claim in snapshot.associations:
                if (type(claim) is not ReviewAssociation or claim.route != route
                        or not isinstance(claim.row_guid, str) or not _OPAQUE.fullmatch(claim.row_guid)
                        or claim.row_guid.startswith(("turn:", "placeholder:"))
                        or type(claim.row_revision_version) is not str or claim.row_revision_version != REVIEW_ROW_VERSION
                        or not isinstance(claim.row_revision, str) or not _HEX.fullmatch(claim.row_revision)
                        or not _valid_review_identity(claim.review) or claim.row_guid in claims):
                    return None
                claims[claim.row_guid] = claim
            for record in snapshot.cards:
                card = _review_card(record)
                if card is None or record.review in cards:
                    return None
                cards[record.review] = card
            if any(claim.review not in cards for claim in claims.values()):
                return None
            rows = {}
            for row in lookup(claims):
                guid = row["guid"]
                if guid in rows:
                    return None
                rows[guid] = row
            links, used = [], set()
            for guid, claim in claims.items():
                row = rows.get(guid)
                if row is None or review_row_revision(row) != claim.row_revision:
                    continue
                links.append({"row_guid": guid, **vars(claim.review)})
                used.add(claim.review)
            # A WAL edit/retract can commit while the first native snapshot is
            # open. Recheck every linked row in a fresh read before emission.
            linked = {link["row_guid"] for link in links}
            refreshed = {}
            for row in fresh_lookup(linked):
                guid = row["guid"]
                if guid in refreshed:
                    return None
                refreshed[guid] = review_row_revision(row)
            if refreshed != {guid: claims[guid].row_revision for guid in linked}:
                return None
            if self.negotiation(peer, epoch, revision) != advertised:
                return None
            return {"scope": advertised, "complete": True, "links": links,
                    "cards": [card for identity, card in cards.items() if identity in used]}
        except Exception:
            # Optional adapter failure must never break the ordinary transcript.
            return None

    @staticmethod
    def _seal(key, scope, values):
        return hmac.digest(key, _encode(["receipt", CONTRACT, scope.binding, scope.epoch, *values]), "sha256").hex()

    def _connect(self):
        # Do not follow any other file or make the database accessible under a
        # permissive caller umask. The existing relay state directory is private.
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                raise PermissionError("thread proof state is not private")
        finally:
            os.close(fd)
        return sqlite3.connect(self.path, timeout=1)

    def _bind(self, key, scope, accepted, rows, selected):
        # Do not pick a winner among competing new observations. Already
        # recorded, sealed mappings survive ambiguous later observations.
        logical = {}
        canonical = {}
        events = {}
        for a in accepted:
            logical[a.direction, a.logical_id] = 1 + logical.get((a.direction, a.logical_id), 0)
            canonical[a.guid] = 1 + canonical.get(a.guid, 0)
            events[a.event] = 1 + events.get(a.event, 0)
        with closing(self._connect()) as db, db:
            # Compare and reserve provider events under the same write transaction.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS associations (
                binding TEXT, epoch TEXT, direction TEXT, logical_id TEXT, guid TEXT,
                event TEXT, ledger_hash TEXT, seal TEXT,
                PRIMARY KEY (binding, epoch, direction, logical_id),
                UNIQUE (binding, epoch, guid)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS scoped_association_event ON associations(binding, epoch, event)")
            # An altered routing column can move a reservation outside its
            # original scope. Verify every stored seal using its own persisted
            # binding and epoch before reserving any event in this transaction.
            # This detects altered surviving rows, not deletion or replacement
            # with a previously valid journal (no external rollback witness).
            for binding, epoch, *values in db.execute(
                "SELECT binding,epoch,direction,logical_id,guid,event,ledger_hash,seal FROM associations"
            ):
                if (not isinstance(binding, str) or not _HEX.fullmatch(binding)
                        or not isinstance(epoch, str) or not _HEX.fullmatch(epoch)
                        or not isinstance(values[-1], str) or not _HEX.fullmatch(values[-1])
                        or not hmac.compare_digest(values[-1], self._seal(key, ProofScope(binding, epoch), values[:-1]))):
                    raise ValueError("invalid thread receipt journal")
            for a in accepted:
                row = rows.get(a.guid)
                if (logical[a.direction, a.logical_id] != 1 or canonical[a.guid] != 1
                        or events[a.event] != 1 or row is None or (a.direction == "out") != row):
                    continue
                # An event is one immutable observation, not a reusable receipt
                # for another logical ID or native GUID (including after restart).
                if db.execute("SELECT 1 FROM associations WHERE binding=? AND epoch=? AND event=? LIMIT 1",
                              (scope.binding, scope.epoch, a.event)).fetchone():
                    continue
                values = (a.direction, a.logical_id, a.guid, a.event, a.ledger_digest)
                db.execute("INSERT INTO associations VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                           (scope.binding, scope.epoch, *values, self._seal(key, scope, values)))
            guids = list(selected)
            recorded = []
            for offset in range(0, len(guids), 300):
                chunk = guids[offset:offset + 300]
                recorded.extend(db.execute(
                    "SELECT direction,logical_id,guid,event,ledger_hash,seal FROM associations "
                    "WHERE binding=? AND epoch=? AND guid IN (" + ",".join("?" for _ in chunk) + ") "
                    "AND NOT EXISTS (SELECT 1 FROM associations other "
                    "WHERE other.binding=associations.binding AND other.epoch=associations.epoch "
                    "AND other.event=associations.event AND other.guid<>associations.guid)",
                    (scope.binding, scope.epoch, *chunk),
                ))
        return [a for a in recorded if isinstance(a[-1], str) and hmac.compare_digest(a[-1], self._seal(key, scope, a[:-1]))
                and (a[0] == "out") == selected[a[2]]["from_me"]]

    def render(self, peer, epoch, native_rows, ledger, lookup):
        """Return None on unavailable proof; the original page remains intact."""
        rows = {}
        for row in native_rows:
            guid = row["guid"]
            if not isinstance(guid, str) or not _OPAQUE.fullmatch(guid) or guid.startswith("turn:"):
                continue
            if not (row["from_me"] or row["peer"]):
                continue
            if guid in rows:
                # A duplicate GUID is ambiguous in this snapshot.
                return None
            rows[guid] = row
        try:
            if not self.source.verified_account:
                return None
            key = self._key()
            scope = self.scope(key, peer, epoch)
            if scope is None:
                return None
            snapshot = self.source.snapshot(scope)
            if (type(snapshot) is not ProviderSnapshot or snapshot.scope != scope
                    or type(snapshot.associations) is not tuple
                    or len(snapshot.associations) > MAX_SCOPE_ASSOCIATIONS
                    or self.scope(key, peer, epoch) != scope):
                return None
            claims = [a for a in snapshot.associations if _valid_claim(a, scope)]
            # All same-scope claims participate in ambiguity checks, even if a
            # row is outside the requested window or native ingestion is late.
            verified_rows = lookup({a.guid for a in claims})
            found = self._bind(key, scope, claims, verified_rows, rows)
            if self.scope(key, peer, epoch) != scope:
                return None
        except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError):
            return None
        native = []
        links = []
        overlays = []
        for guid, row in rows.items():
            retracted = row["retracted"]
            native.append({
                "guid": guid, "position_ms": row["ts"], "direction": "out" if row["from_me"] else "in",
                "native_text": None if retracted else row["text"],
                "native_attachments": [] if retracted else row["attachments"],
                "native_reply_guid": row["orig"] if (row["orig"] in rows and not retracted
                                                     and not rows[row["orig"]]["retracted"]) else None,
                "reactions": [] if retracted else row["reactions"], "edited": row["edited"],
                "truncated": row["truncated"], "retracted": retracted,
            })
        for direction, logical, guid, _, expected, seal in found:
            links.append({"direction": direction, "logical_id": logical, "canonical_guid": guid, "receipt": seal})
            row = rows[guid]
            turn = ledger.get("instinct:" + logical)
            if (direction == "out" and not row["retracted"] and expected and isinstance(turn, dict)
                    and turn.get("id") == logical and turn.get("lane") == "instinct"
                    and turn.get("state") not in ("removed", "not_sent") and ledger_digest(turn) == expected):
                overlays.append({"logical_id": logical, "canonical_guid": guid, "body": turn["text"], "receipt": seal})
        native.sort(key=lambda row: (row["position_ms"], row["guid"]))
        links.sort(key=lambda link: (link["direction"], link["logical_id"]))
        overlays.sort(key=lambda overlay: overlay["logical_id"])
        return {"contract": CONTRACT, "scope": {"binding": scope.binding, "destination": "instinct", "epoch": scope.epoch},
                "native_rows": native, "ledger_overlays": overlays, "same_row_receipts": links,
                # No provider membership for synthetic placeholders in this slice.
                "placeholders": []}
