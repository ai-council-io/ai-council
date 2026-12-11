pub struct Entry {
    pub cents: i64,
    pub credit: bool,
}

impl Entry {
    pub fn signed(&self) -> i64 {
        if self.credit { self.cents } else { -self.cents }
    }
}
