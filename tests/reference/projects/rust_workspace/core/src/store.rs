use crate::model::{Order, Priced};

/// Where orders are kept.
pub trait Store {
    fn add(&mut self, order: Order);
    fn total(&self) -> u64;
}

pub struct MemoryStore {
    orders: Vec<Order>,
}

impl MemoryStore {
    pub fn new() -> Self {
        MemoryStore { orders: Vec::new() }
    }

    pub fn count(&self) -> usize {
        self.orders.len()
    }
}

impl Store for MemoryStore {
    fn add(&mut self, order: Order) {
        self.orders.push(order);
    }

    fn total(&self) -> u64 {
        let mut sum = 0;
        for order in &self.orders {
            sum += order.price_cents();
        }
        sum
    }
}

pub fn fill<S: Store>(store: &mut S, orders: Vec<Order>) -> u64 {
    for order in orders {
        store.add(order);
    }
    store.total()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_empty_store_totals_zero() {
        let store = MemoryStore::new();
        assert_eq!(store.total(), 0);
    }
}
