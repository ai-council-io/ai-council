//! Is a path one the project does not count as its code — vendored trees, VCS internals, build
//! residue? `hook_is_excluded` of `common.sh`: the path as the caller names it, against the ERE in
//! force (`Config::exclude`).
//!
//! What it does not do: read every ERE as bash's `=~` does. `regex_lite` takes the alternations,
//! classes, anchors and escapes the packaged pattern uses; POSIX bracket classes (`[[:alpha:]]`) and
//! back-references it refuses, and a pattern it refuses matches nothing — as bash's invalid one does.

use regex_lite::Regex;

pub fn is_excluded(path: &str, pattern: &str) -> bool {
    if path.is_empty() || pattern.is_empty() {
        return false;
    }
    Regex::new(pattern).is_ok_and(|re| re.is_match(path))
}
