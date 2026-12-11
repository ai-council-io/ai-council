//! A ledger of amounts: the smoke's Rust crate, so the gate sees Rust's own layers run.

pub mod entry;

use entry::Entry;

pub struct Ledger {
    entries: Vec<Entry>,
}

impl Ledger {
    pub fn new() -> Self {
        Ledger { entries: Vec::new() }
    }

    pub fn record(&mut self, entry: Entry) {
        self.entries.push(entry);
    }

    pub fn balance(&self) -> i64 {
        self.entries.iter().map(Entry::signed).sum()
    }
}
