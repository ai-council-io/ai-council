//! The environment the program reads, captured once, so a test hands it a map instead of
//! mutating the process environment that parallel tests share.
//!
//! A variable whose name or value is not valid UTF-8 is not captured.

use std::collections::BTreeMap;

#[derive(Debug, Clone, Default)]
pub struct Env {
    vars: BTreeMap<String, String>,
}

impl Env {
    pub fn from_process() -> Self {
        let vars = std::env::vars_os()
            .filter_map(|(name, value)| Some((name.into_string().ok()?, value.into_string().ok()?)))
            .collect();
        Self { vars }
    }

    pub fn from_pairs<'a>(pairs: impl IntoIterator<Item = (&'a str, &'a str)>) -> Self {
        let vars = pairs
            .into_iter()
            .map(|(name, value)| (name.to_owned(), value.to_owned()))
            .collect();
        Self { vars }
    }

    /// The same environment with `name` set to `value`: what a step is handed that its caller
    /// decided, as a child process would be.
    #[must_use]
    pub fn with(&self, name: &str, value: &str) -> Self {
        let mut vars = self.vars.clone();
        vars.insert(name.to_owned(), value.to_owned());
        Self { vars }
    }

    /// The value as bash's `${NAME:-default}` sees it: an empty value counts as no value.
    pub fn get(&self, name: &str) -> Option<&str> {
        self.vars
            .get(name)
            .map(String::as_str)
            .filter(|value| !value.is_empty())
    }

    /// The person's home: HOME, and on Windows USERPROFILE when HOME is not set.
    pub fn home(&self) -> Option<&str> {
        self.get("HOME").or_else(|| {
            if cfg!(windows) {
                self.get("USERPROFILE")
            } else {
                None
            }
        })
    }
}
