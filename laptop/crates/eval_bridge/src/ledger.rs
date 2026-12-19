//! The tester's budget ledger (ADR 0012, points 3 to 8): one per run, in micro-dollars, with a
//! hard cap of 1.00 USD. Before each model call the sidecar reserves the worst case; after it,
//! the real cost replaces the reservation. A reservation that would pass the cap is refused, and
//! after a refusal every later reservation is refused too: no call follows a refusal.

use std::collections::{BTreeMap, BTreeSet};

use serde::Serialize;

/// The cap of one run: 1.00 USD.
pub const CAP_MICROS: u64 = 1_000_000;

/// What the ledger records, for the run's budget file.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum LedgerEvent {
    Reserved {
        request: u64,
        micros: u64,
        committed: u64,
    },
    Settled {
        request: u64,
        reserved: u64,
        actual: u64,
        spent: u64,
    },
    /// The reservation would have passed the cap. The run stops.
    Refused {
        request: u64,
        micros: u64,
        committed: u64,
        cap: u64,
    },
    /// A call cost more than was reserved for it: the estimate is too low.
    EstimatorFault {
        request: u64,
        reserved: u64,
        actual: u64,
    },
}

/// Why a reservation was refused.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Refusal {
    pub committed: u64,
    pub cap: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LedgerError {
    /// A settlement for a reservation the ledger does not hold.
    UnknownRequest(u64),
    /// The same request number twice.
    DuplicateRequest(u64),
}

#[derive(Clone, Debug)]
pub struct Ledger {
    cap: u64,
    spent: u64,
    open: BTreeMap<u64, u64>,
    /// Every request number seen: each is used once.
    used: BTreeSet<u64>,
    refused: bool,
    events: Vec<LedgerEvent>,
}

impl Ledger {
    pub fn new(cap: u64) -> Ledger {
        Ledger {
            cap,
            spent: 0,
            open: BTreeMap::new(),
            used: BTreeSet::new(),
            refused: false,
            events: Vec::new(),
        }
    }

    /// What was spent, and what is reserved and not settled yet.
    pub fn committed(&self) -> u64 {
        self.open
            .values()
            .fold(self.spent, |total, micros| total.saturating_add(*micros))
    }

    pub fn spent(&self) -> u64 {
        self.spent
    }

    pub fn cap(&self) -> u64 {
        self.cap
    }

    pub fn was_refused(&self) -> bool {
        self.refused
    }

    pub fn events(&self) -> &[LedgerEvent] {
        &self.events
    }

    /// Reserves the worst case of one call.
    pub fn reserve(
        &mut self,
        request: u64,
        micros: u64,
    ) -> Result<Result<(), Refusal>, LedgerError> {
        if !self.used.insert(request) {
            return Err(LedgerError::DuplicateRequest(request));
        }
        let committed = self.committed();
        if self.refused || committed.saturating_add(micros) > self.cap {
            self.refused = true;
            self.events.push(LedgerEvent::Refused {
                request,
                micros,
                committed,
                cap: self.cap,
            });
            return Ok(Err(Refusal {
                committed,
                cap: self.cap,
            }));
        }
        self.open.insert(request, micros);
        self.events.push(LedgerEvent::Reserved {
            request,
            micros,
            committed: committed.saturating_add(micros),
        });
        Ok(Ok(()))
    }

    /// Replaces a reservation by what the call really cost.
    pub fn settle(&mut self, request: u64, actual: u64) -> Result<u64, LedgerError> {
        let reserved = self
            .open
            .remove(&request)
            .ok_or(LedgerError::UnknownRequest(request))?;
        if actual > reserved {
            self.events.push(LedgerEvent::EstimatorFault {
                request,
                reserved,
                actual,
            });
        }
        self.spent = self.spent.saturating_add(actual);
        self.events.push(LedgerEvent::Settled {
            request,
            reserved,
            actual,
            spent: self.spent,
        });
        Ok(self.spent)
    }
}
