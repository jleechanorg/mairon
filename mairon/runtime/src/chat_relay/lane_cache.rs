use std::collections::{HashMap, HashSet};

/// Discovery reflects current credentials/config. Only the background poller
/// receives a lease to probe a configured lane; the request path never waits.
/// A fresh dispatch must independently verify identity/capability, even when
/// discovery displays a cached online result.
pub(crate) struct LaneCache<T> {
    cache: HashMap<String, Slot<T>>,
    serial: u64,
    refresh_after: u64,
    usable_for: u64,
    probe_timeout: u64,
}

struct Slot<T> {
    revision: String,
    value: Option<(u64, T)>,
    in_flight: Option<(u64, u64)>,
}

#[derive(Debug)]
pub(crate) struct Refresh {
    id: String,
    revision: String,
    serial: u64,
}

impl Refresh {
    pub(crate) fn id(&self) -> &str {
        &self.id
    }
    pub(crate) fn revision(&self) -> &str {
        &self.revision
    }
}

impl<T> LaneCache<T> {
    pub(crate) fn new(refresh_after: u64, usable_for: u64, probe_timeout: u64) -> Self {
        assert!(refresh_after > 0 && usable_for >= refresh_after && probe_timeout > 0);
        Self {
            cache: HashMap::new(),
            serial: 0,
            refresh_after,
            usable_for,
            probe_timeout,
        }
    }

    /// The caller obtains lane revisions from an owner-scoped configuration
    /// snapshot, never from the client's request or from the remote response.
    pub(crate) fn prepare(&mut self, lanes: &[(String, String)], now: u64) -> Vec<Refresh> {
        self.prepare_limit(lanes, now, usize::MAX)
    }

    pub(crate) fn prepare_limit(
        &mut self,
        lanes: &[(String, String)],
        now: u64,
        limit: usize,
    ) -> Vec<Refresh> {
        let present: HashSet<&str> = lanes.iter().map(|(id, _)| id.as_str()).collect();
        self.cache.retain(|id, _| present.contains(id.as_str()));
        let mut work = Vec::new();
        for (id, revision) in lanes {
            let slot = self.cache.entry(id.clone()).or_insert_with(|| Slot {
                revision: revision.clone(),
                value: None,
                in_flight: None,
            });
            if &slot.revision != revision {
                *slot = Slot {
                    revision: revision.clone(),
                    value: None,
                    in_flight: None,
                };
            }
            if slot
                .in_flight
                .is_some_and(|(_, start)| now.saturating_sub(start) >= self.probe_timeout)
            {
                slot.in_flight = None;
            }
            if work.len() < limit
                && slot.in_flight.is_none()
                && slot
                    .value
                    .as_ref()
                    .is_none_or(|(updated, _)| now.saturating_sub(*updated) >= self.refresh_after)
            {
                // Newer requests get a new fence even if the same scope is later restored.
                self.serial = self
                    .serial
                    .checked_add(1)
                    .expect("lane refresh serial exhausted");
                slot.in_flight = Some((self.serial, now));
                work.push(Refresh {
                    id: id.clone(),
                    revision: revision.clone(),
                    serial: self.serial,
                });
            }
        }
        work
    }

    /// No provider calls, background wait, or use of expired positive state.
    pub(crate) fn peek(&self, id: &str, revision: &str, now: u64) -> Option<&T> {
        let slot = self.cache.get(id)?;
        let (time, value) = slot.value.as_ref()?;
        (revision == slot.revision && now.saturating_sub(*time) < self.usable_for).then_some(value)
    }

    /// Publish an independent result for one lane, without waiting on the
    /// other refreshes. A completed denial replaces, not extends, online state.
    pub(crate) fn finish(&mut self, fetch: Refresh, now: u64, value: T) -> bool {
        let Some(slot) = self.cache.get_mut(&fetch.id) else {
            return false;
        };
        if slot.revision != fetch.revision
            || slot.in_flight.is_none_or(|(serial, start)| {
                serial != fetch.serial || now.saturating_sub(start) >= self.probe_timeout
            })
        {
            return false;
        }
        slot.value = Some((now, value));
        slot.in_flight = None;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn external_discovery_bounds_fanout_and_enforces_the_same_scope_refresh_window() {
        let lanes: Vec<_> = (0..12)
            .map(|n| (format!("lane{n}"), "exact".into()))
            .collect();
        let mut cache = LaneCache::new(3600, 3660, 55);
        let first = cache.prepare_limit(&lanes, 0, 8);
        assert_eq!(first.len(), 8);
        let next = cache.prepare_limit(&lanes, 0, 8);
        assert_eq!(next.len(), 4);
        for lease in first.into_iter().chain(next) {
            assert!(cache.finish(lease, 1, true));
        }
        assert!(cache.prepare_limit(&lanes, 3600, 8).is_empty());
        assert_eq!(cache.prepare_limit(&lanes, 3601, 8).len(), 8);
        assert_eq!(cache.peek("lane0", "exact", 3601), Some(&true));
        assert_eq!(cache.peek("lane0", "other", 3601), None);
    }
}
