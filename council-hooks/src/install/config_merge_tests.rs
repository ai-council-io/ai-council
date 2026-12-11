//! The cases `tests/unit/test_hooks_config_merge.py` held for `config_merge.py`, on the program.

use serde_json::{json, Map, Value};

use super::merged;

fn map(value: Value) -> Map<String, Value> {
    match value {
        Value::Object(map) => map,
        _ => unreachable!(),
    }
}

fn merge(old: Value, packaged: Option<Value>, fresh: Value) -> Value {
    let mut fresh = map(fresh);
    merged(&map(old), packaged.map(map).as_ref(), &mut fresh);
    Value::Object(fresh)
}

#[test]
fn a_key_the_person_changed_survives_even_off_the_old_whitelist() {
    let got = merge(
        json!({"batch_debounce_minutes": 30, "timeout": 5}),
        Some(json!({"batch_debounce_minutes": 5, "timeout": 5})),
        json!({"batch_debounce_minutes": 5, "timeout": 5}),
    );
    assert_eq!(got["batch_debounce_minutes"], 30);
}

#[test]
fn a_key_the_person_never_touched_takes_the_new_upstream_default() {
    let got = merge(
        json!({"timeout": 5}),
        Some(json!({"timeout": 5})),
        json!({"timeout": 10}),
    );
    assert_eq!(got["timeout"], 10);
}

#[test]
fn when_both_changed_the_person_wins() {
    let got = merge(
        json!({"retries": 2}),
        Some(json!({"retries": 5})),
        json!({"retries": 7}),
    );
    assert_eq!(got["retries"], 2);
}

#[test]
fn a_key_the_person_added_is_carried() {
    let got = merge(
        json!({"projects": {"myrepo": "uuid-1"}, "my_own_knob": true}),
        Some(json!({"projects": {}})),
        json!({"projects": {}, "new_upstream_knob": 1}),
    );
    assert_eq!(got["projects"], json!({"myrepo": "uuid-1"}));
    assert_eq!(got["my_own_knob"], true);
    assert_eq!(got["new_upstream_knob"], 1);
}

#[test]
fn without_a_packaged_snapshot_the_legacy_list_applies_once() {
    let got = merge(
        json!({"api_url": "https://council.corp.example", "batch_debounce_minutes": 30, "timeout": 5}),
        None,
        json!({"api_url": "http://localhost:8000", "batch_debounce_minutes": 5, "timeout": 10}),
    );
    assert_eq!(got["api_url"], "https://council.corp.example");
    assert_eq!(got["timeout"], 10);
    assert_eq!(
        got["batch_debounce_minutes"], 5,
        "not on the legacy list, and no snapshot proves it"
    );
}

#[test]
fn identical_values_do_not_rewrite() {
    let same = json!({"api_url": "http://localhost:8000"});
    let mut fresh = map(same.clone());
    assert!(!merged(&map(same.clone()), Some(&map(same)), &mut fresh));
}

#[test]
fn an_unreadable_old_copy_changes_nothing() {
    let dir = tempfile::tempdir().unwrap();
    let new = dir.path().join("config.json");
    std::fs::write(&new, "{\"timeout\": 10}").unwrap();
    assert_eq!(super::merge(b"not json", None, &new), Ok(false));
    assert_eq!(std::fs::read_to_string(&new).unwrap(), "{\"timeout\": 10}");
}

const OLD_PACKAGE: fn() -> Value = || json!({"self_update_interval_hours": 24, "timeout": 5});
const NEW_PACKAGE: fn() -> Value = || json!({"self_update_enabled": true, "timeout": 5});

#[test]
fn a_person_who_switched_updates_off_keeps_them_off() {
    let got = merge(
        json!({"self_update_interval_hours": 0, "timeout": 5}),
        Some(OLD_PACKAGE()),
        NEW_PACKAGE(),
    );
    assert_eq!(got["self_update_enabled"], false);
    assert!(
        got.get("self_update_interval_hours").is_none(),
        "a retired key reads to nobody"
    );
}

#[test]
fn a_person_who_never_touched_the_interval_gets_updates_on_every_start() {
    let got = merge(
        json!({"self_update_interval_hours": 24, "timeout": 5}),
        Some(OLD_PACKAGE()),
        NEW_PACKAGE(),
    );
    assert_eq!(got, NEW_PACKAGE());
}

#[test]
fn a_longer_interval_was_a_cadence_not_a_refusal() {
    for interval in [json!(48), json!("0.0"), json!(false), json!(0.0)] {
        let got = merge(
            json!({"self_update_interval_hours": interval, "timeout": 5}),
            Some(OLD_PACKAGE()),
            NEW_PACKAGE(),
        );
        assert_eq!(got, NEW_PACKAGE(), "{interval}");
    }
}

#[test]
fn a_string_of_zeros_meant_never_too() {
    let got = merge(
        json!({"self_update_interval_hours": "00"}),
        Some(OLD_PACKAGE()),
        NEW_PACKAGE(),
    );
    assert_eq!(got["self_update_enabled"], false);
}

#[test]
fn the_old_install_without_a_snapshot_is_translated_too() {
    let got = merge(
        json!({"self_update_interval_hours": 0}),
        None,
        NEW_PACKAGE(),
    );
    assert_eq!(got["self_update_enabled"], false);
    assert!(got.get("self_update_interval_hours").is_none());
}

#[test]
fn an_explicit_switch_wins_over_the_retired_key() {
    let got = merge(
        json!({"self_update_interval_hours": 0, "self_update_enabled": true}),
        Some(OLD_PACKAGE()),
        NEW_PACKAGE(),
    );
    assert_eq!(got["self_update_enabled"], true);
}
