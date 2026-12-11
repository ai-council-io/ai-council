//! How long a hook may still wait, counted as `common.sh::hook_budget` counts it: the seconds the
//! hook allows itself from its start, less a reserve for writing its answer.
//!
//! The clock is monotonic, where bash reads the wall clock: a clock stepped back or forward
//! while a hook runs does not stretch or cut its waits.

use std::time::{Duration, Instant};

use crate::env::Env;

const RESERVE_MS: &str = "HOOK_BUDGET_RESERVE_MS";
const DEFAULT_RESERVE: Duration = Duration::from_millis(1500);
/// `hook_wait_seconds` refuses to start a wait with less than this left.
const SMALLEST_WAIT: Duration = Duration::from_millis(500);

#[derive(Debug, Clone, Copy)]
pub struct Budget {
    deadline: Option<Instant>,
    reserve: Duration,
}

impl Budget {
    /// No budget: every wait keeps its own cap, as in a hook that never called `hook_budget`.
    pub fn unbounded() -> Self {
        Self {
            deadline: None,
            reserve: DEFAULT_RESERVE,
        }
    }

    pub fn from_start(started: Instant, allowance: Duration, env: &Env) -> Self {
        let reserve = env
            .get(RESERVE_MS)
            .and_then(|ms| ms.parse().ok())
            .map_or(DEFAULT_RESERVE, Duration::from_millis);
        Self {
            deadline: Some(started + allowance),
            reserve,
        }
    }

    /// `hook_wait_left_ms`; `None` when there is no budget.
    pub fn left(&self) -> Option<Duration> {
        let deadline = self.deadline?;
        let usable = deadline.checked_sub(self.reserve).unwrap_or(deadline);
        Some(usable.saturating_duration_since(Instant::now()))
    }

    /// `hook_wait_seconds CAP`: the cap shortened to what is left, or `None` when too little is
    /// left to start a wait at all.
    pub fn wait(&self, cap: Duration) -> Option<Duration> {
        match self.left() {
            None => Some(cap),
            Some(left) if left < SMALLEST_WAIT => None,
            Some(left) => Some(cap.min(left)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_budget_keeps_the_cap() {
        let cap = Duration::from_secs(5);
        assert_eq!(Budget::unbounded().wait(cap), Some(cap));
    }

    #[test]
    fn the_cap_is_shortened_to_what_is_left() {
        let env = Env::from_pairs([(RESERVE_MS, "0")]);
        let budget = Budget::from_start(Instant::now(), Duration::from_secs(2), &env);
        let wait = budget.wait(Duration::from_secs(5)).unwrap();
        assert!(wait <= Duration::from_secs(2) && wait > Duration::from_millis(1500));
    }

    #[test]
    fn a_spent_budget_starts_no_wait() {
        let started = Instant::now() - Duration::from_secs(10);
        let budget = Budget::from_start(started, Duration::from_secs(4), &Env::default());
        assert_eq!(budget.wait(Duration::from_secs(5)), None);
    }
}
