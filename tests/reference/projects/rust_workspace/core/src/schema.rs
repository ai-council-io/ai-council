diesel::table! {
    users (id) {
        id -> Int4,
        email -> Varchar,
    }
}

diesel::table! {
    orders (id) {
        id -> Int4,
        user_id -> Int4,
        total_cents -> Int8,
        note -> Nullable<Text>,
    }
}

diesel::joinable!(orders -> users (user_id));
diesel::allow_tables_to_appear_in_same_query!(orders, users);
