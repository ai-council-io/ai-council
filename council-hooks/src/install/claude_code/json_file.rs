//! Claude Code's JSON files as the target reads and writes them: a file that is not there is an empty
//! object; one that is not a JSON object is refused and left as it is; a write is one rename, so
//! Claude Code reading the file meets the old one or the new one.

use std::fs;
use std::io::ErrorKind;
use std::path::Path;

use serde_json::{Map, Value};

use crate::install::files::{pretty, write_replacing};

pub fn read(path: &Path) -> Result<Map<String, Value>, String> {
    match read_existing(path)? {
        Some(doc) => Ok(doc),
        None => Ok(Map::new()),
    }
}

/// `read`, with `None` for a file that is not there — for a step that must not create one.
pub fn read_existing(path: &Path) -> Result<Option<Map<String, Value>>, String> {
    let text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("could not read {}: {error}", path.display())),
    };
    match serde_json::from_str(&text) {
        Ok(Value::Object(doc)) => Ok(Some(doc)),
        Ok(_) => Err(format!(
            "{} is not a JSON object; it was left as it is",
            path.display()
        )),
        Err(error) => Err(format!(
            "{} is not JSON ({error}); it was left as it is",
            path.display()
        )),
    }
}

pub fn write(path: &Path, doc: &Map<String, Value>) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)
            .map_err(|error| format!("could not create {}: {error}", dir.display()))?;
    }
    write_replacing(path, &pretty(&Value::Object(doc.clone())))
}

/// The object under `key`, made when it is not there; a value of another kind is refused.
pub fn object_at<'a>(
    doc: &'a mut Map<String, Value>,
    key: &str,
    file: &str,
) -> Result<&'a mut Map<String, Value>, String> {
    doc.entry(key)
        .or_insert_with(|| Value::Object(Map::new()))
        .as_object_mut()
        .ok_or_else(|| format!("{file}: {key} is not an object"))
}
