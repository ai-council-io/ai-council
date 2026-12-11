use shop_core::model::{Named, Order, User};
use shop_core::store::{fill, MemoryStore, Store};

fn main() {
    let user = User::new(1, "ann@example.com");
    let mut store = MemoryStore::new();
    let total = fill(&mut store, vec![Order { id: 1, user_id: user.id, total_cents: 250 }]);
    let who = user.name();
    println!("{} owes {} in {} orders", who, total, store.count());
    report(&store);
}

fn report(store: &MemoryStore) {
    if store.total() > 0 {
        println!("total {}", store.total());
    }
}
