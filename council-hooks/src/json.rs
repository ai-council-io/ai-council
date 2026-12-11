//! Reading a field out of a JSON document the way the bash hooks read one (`hook_json_field`).

use serde_json::Value;

/// A dotted path into the document; absent or null is "", a string is itself, anything else its
/// compact JSON.
pub fn field(doc: &Value, path: &str) -> String {
    let mut current = doc;
    for segment in path.split('.') {
        match current.get(segment) {
            Some(next) => current = next,
            None => return String::new(),
        }
    }
    match current {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

/// A tool's answer as text, for the hooks that read it: a string as it is, any other JSON written
/// out, nothing as "". Each agent nests Council's answer its own way; the reader (`knowledge-tree`)
/// takes the strings out again.
pub fn answer_text(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::field;
    use serde_json::json;

    #[test]
    fn a_field_reads_like_hook_json_field() {
        let doc = json!({"a": {"b": 5}, "s": "x", "n": null, "t": true});
        assert_eq!(field(&doc, "a.b"), "5");
        assert_eq!(field(&doc, "a"), "{\"b\":5}");
        assert_eq!(field(&doc, "s"), "x");
        assert_eq!(field(&doc, "n"), "");
        assert_eq!(field(&doc, "t"), "true");
        assert_eq!(field(&doc, "missing.deeper"), "");
    }
}
