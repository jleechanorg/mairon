//! Read-only receiver seam for a future independently verified local adapter.
//! Stock Messages never supplies this source. A client's optional negotiation,
//! native prose, and an account-wide review list are not route authority.
use super::{review_state, thread_codec::SCOPE_RECEIPTS};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(crate) const REVIEW_ROW_VERSION: &str = "review-row-v2";

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ReviewScope {
    pub contract: String,
    pub lane: String,
    pub account: String,
    pub conversation: String,
    pub epoch: String,
    pub revision: String,
    pub pairing_generation: String,
    pub provenance_binding: String,
}

// The peer stays internal to the paired native reader; only opaque negotiated
// scope tags go on the wire. The source must attest the current account/route.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct ReviewRoute {
    pub scope: ReviewScope,
    pub peer: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize)]
pub(crate) struct ReviewIdentity {
    pub repository: String,
    pub number: u64,
    pub head: String,
    pub workflow: String,
}

pub(crate) struct ReviewClaim {
    pub route: ReviewRoute,
    pub row_guid: String,
    pub row_revision: String,
    pub row_revision_version: Option<String>,
    pub review: ReviewIdentity,
}

// Typed read-only evidence; deliberately no decision or send fields.
pub(crate) struct ReviewCard {
    pub review: ReviewIdentity,
    pub title: String,
    pub evidence: Vec<String>,
    pub key_detail: Option<String>,
    pub prod_loc: Option<(u64, u64)>,
    pub blockers: Option<Vec<(String, String)>>,
    pub verdict: Option<String>,
}

pub(crate) struct ReviewSnapshot {
    pub route: ReviewRoute,
    pub complete: bool,
    pub claims: Vec<ReviewClaim>,
    pub cards: Vec<ReviewCard>,
}

pub(crate) trait ReviewSource {
    fn current_route(&self) -> Option<ReviewRoute>;
    fn snapshot(&self, route: &ReviewRoute) -> Option<ReviewSnapshot>;
}

fn seal(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn guid(value: &str) -> bool {
    (1..=256).contains(&value.len())
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b":._-".contains(&b))
        && !value.starts_with("turn:")
        && !value.starts_with("placeholder:")
}

fn text(value: &str, limit: usize) -> bool {
    !value.trim().is_empty() && value.chars().count() <= limit
}

impl ReviewRoute {
    pub(crate) fn matches(&self, peer: &str, epoch: &str, revision: &str) -> bool {
        let s = &self.scope;
        self.peer == peer && s.contract == SCOPE_RECEIPTS && s.lane == "instinct"
            && s.epoch == epoch && s.revision == revision
            && [&s.account, &s.conversation, &s.epoch, &s.revision, &s.pairing_generation, &s.provenance_binding]
                .iter().all(|v| seal(v))
    }
}

impl ReviewIdentity {
    fn valid(&self) -> bool {
        review_state::valid_repo(&self.repository) && (1..=i64::MAX as u64).contains(&self.number)
            && review_state::valid_sha(&self.head) && text(&self.workflow, 120)
            && review_state::text(&json!(self.workflow), 120) == self.workflow
    }
}

impl ReviewCard {
    fn wire(&self) -> Option<Value> {
        if !self.review.valid() || self.title.chars().count() > 200
            || self.evidence.len() > 50 || self.evidence.iter().any(|v| v.chars().count() > 800)
            || self.key_detail.as_ref().is_some_and(|v| !text(v, 800))
            || self.verdict.as_ref().is_some_and(|v| !text(v, 120))
            || self.prod_loc.is_some_and(|(a,d)| a > i64::MAX as u64 || d > i64::MAX as u64)
            || self.blockers.as_ref().is_some_and(|rows| rows.len() > 100 ||
                rows.iter().any(|(k,l)| !text(k,80) || !text(l,800))) { return None; }
        let id = &self.review;
        let scrub = |v: &str, limit| review_state::text(&json!(v), limit);
        let mut card = json!({"repository":id.repository,"number":id.number,"head":id.head,"workflow":id.workflow,
            "url":format!("https://github.com/{}/pull/{}",id.repository,id.number),"title":scrub(&self.title,200),
            "decisions":false,"needsDecision":false,"evidence":self.evidence.iter().map(|v|scrub(v,800)).collect::<Vec<_>>()});
        if let Some(v) = &self.key_detail { card["keyDetail"] = json!(scrub(v,800)); }
        if let Some(v) = &self.verdict { card["verdict"] = json!(scrub(v,120)); }
        if let Some((a,d)) = self.prod_loc { card["prodLoc"] = json!({"added":a,"deleted":d}); }
        if let Some(rows) = &self.blockers {
            card["blockers"] = json!(rows.iter().map(|(k,l)|json!({"kind":scrub(k,80),"label":scrub(l,800)})).collect::<Vec<_>>());
        }
        Some(card)
    }
}

/// A complete current source snapshot is filtered against physical native row
/// revisions, including a second fresh read. Even an empty revocation must be
/// revalidated. Unavailable or inconsistent metadata never fails the timeline.
pub(crate) fn receive(
    source: &dyn ReviewSource,
    route: &ReviewRoute,
    mut lookup: impl FnMut(&[String]) -> Option<HashMap<String,String>>,
) -> Option<Value> {
    let snapshot = source.snapshot(route)?;
    if snapshot.route != *route || !snapshot.complete || snapshot.claims.len() > 100 || snapshot.cards.len() > 100 {
        return None;
    }
    let mut cards = HashMap::new();
    for record in snapshot.cards {
        let wire = record.wire()?;
        if cards.insert(record.review, wire).is_some() { return None; }
    }
    let mut guids = HashSet::new();
    for claim in &snapshot.claims {
        if claim.route != *route || !guid(&claim.row_guid) || !seal(&claim.row_revision)
            || claim.row_revision_version.as_deref() != Some(REVIEW_ROW_VERSION)
            || !cards.contains_key(&claim.review) || !guids.insert(claim.row_guid.clone()) { return None; }
    }
    let requested: Vec<_> = snapshot.claims.iter().map(|c| c.row_guid.clone()).collect();
    let rows = lookup(&requested)?;
    let mut links = Vec::new();
    let mut linked = HashMap::new();
    let mut used = HashSet::new();
    for claim in snapshot.claims {
        if rows.get(&claim.row_guid) != Some(&claim.row_revision) { continue; }
        let id = claim.review;
        links.push(json!({"row_guid":claim.row_guid,"repository":id.repository,"number":id.number,
            "head":id.head,"workflow":id.workflow}));
        linked.insert(claim.row_guid,claim.row_revision);
        used.insert(id);
    }
    let selected: Vec<_> = linked.keys().cloned().collect();
    if lookup(&selected)? != linked || source.current_route().as_ref() != Some(route) { return None; }
    let mut identities: Vec<_> = used.into_iter().collect();
    identities.sort_by(|a,b| (&a.repository,a.number,&a.head,&a.workflow).cmp(&(&b.repository,b.number,&b.head,&b.workflow)));
    Some(json!({"scope":route.scope,"complete":true,"links":links,
        "cards":identities.iter().map(|id| &cards[id]).collect::<Vec<_>>()}))
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Source(ReviewRoute);
    impl ReviewSource for Source {
        fn current_route(&self) -> Option<ReviewRoute> { Some(self.0.clone()) }
        fn snapshot(&self, route: &ReviewRoute) -> Option<ReviewSnapshot> {
            let review = ReviewIdentity{repository:"example/repo".into(),number:1,head:"f".repeat(40),workflow:"review".into()};
            Some(ReviewSnapshot{route:route.clone(),complete:true,
                claims:vec![ReviewClaim{route:route.clone(),row_guid:"row".into(),row_revision:"a".repeat(64),row_revision_version:Some(REVIEW_ROW_VERSION.into()),review:review.clone()}],
                cards:vec![ReviewCard{review,title:"Synthetic review".into(),evidence:vec![],key_detail:None,
                    prod_loc:None,blockers:None,verdict:None}]})
        }
    }
    #[test]
    fn fresh_row_observation_must_match_before_metadata_emission() {
        let scope = ReviewScope{contract:SCOPE_RECEIPTS.into(),lane:"instinct".into(),account:"a".repeat(64),
            conversation:"b".repeat(64),epoch:"c".repeat(64),revision:"d".repeat(64),
            pairing_generation:"e".repeat(64),provenance_binding:"f".repeat(64)};
        let source=Source(ReviewRoute{scope,peer:"synthetic".into()});
        let mut reads=0;
        let result=receive(&source,&source.0,|guids|{
            assert_eq!(guids,&["row".to_owned()]);
            reads+=1;
            Some(HashMap::from([("row".into(), if reads==1 {"a".repeat(64)} else {"b".repeat(64)})]))
        });
        assert_eq!(reads,2);
        assert!(result.is_none());
        let result=receive(&source,&source.0,|_|Some(HashMap::from([("row".into(),"a".repeat(64))]))).unwrap();
        assert_eq!(result["links"][0]["row_guid"],"row");
        assert_eq!(result["cards"][0]["decisions"],false);
    }
}
