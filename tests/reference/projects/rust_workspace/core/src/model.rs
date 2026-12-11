use diesel::prelude::*;

/// Anything with a name a person reads.
pub trait Named {
    fn name(&self) -> String;
}

/// Something that costs money; it is named too.
pub trait Priced: Named {
    fn price_cents(&self) -> u64;

    fn label(&self) -> String {
        format!("{} ({})", self.name(), self.price_cents())
    }
}

#[derive(Queryable, Selectable)]
#[diesel(table_name = crate::schema::users)]
pub struct User {
    pub id: i32,
    pub email: String,
}

#[derive(Queryable, Selectable)]
#[diesel(table_name = crate::schema::orders)]
pub struct Order {
    pub id: i32,
    pub user_id: i32,
    pub total_cents: i64,
}

pub enum Status {
    Open,
    Paid,
    Cancelled,
}

impl User {
    pub fn new(id: i32, email: &str) -> Self {
        User { id, email: email.to_string() }
    }
}

impl Named for User {
    fn name(&self) -> String {
        self.email.clone()
    }
}

impl Named for Order {
    fn name(&self) -> String {
        format!("order {}", self.id)
    }
}

impl Priced for Order {
    fn price_cents(&self) -> u64 {
        if self.total_cents < 0 { 0 } else { self.total_cents as u64 }
    }
}

pub fn status_label(status: &Status) -> &'static str {
    match status {
        Status::Open => "open",
        Status::Paid => "paid",
        Status::Cancelled => "cancelled",
    }
}
