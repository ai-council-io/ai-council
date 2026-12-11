//! A working copy is fingerprinted by the line's own rule (`span_fingerprint` over the whole file,
//! as L1 writes `:File.file_fingerprint`), so graph-service can tell when the work reached the line.
//!
//! Every expected value below was answered by the rule itself, not written by hand:
//!
//! ```text
//! uv run --frozen python -c 'from ai_council_plugins.ast_fingerprint_stamp import span_fingerprint
//! raw = <bytes>; lines = raw.splitlines(); print(span_fingerprint(lines, 1, len(lines)))'
//! ```

use council_hooks::fingerprint;

const CASES: &[(&str, &[u8], Option<&str>)] = &[
    (
        "plain",
        b"def a():\n    return 1\n",
        Some("0e31ba394d8b28b5f8668a03a6710d79"),
    ),
    (
        "crlf",
        b"def a():\r\n    return 1\r\n",
        Some("0e31ba394d8b28b5f8668a03a6710d79"),
    ),
    (
        "lone_cr",
        b"a\rb\rc",
        Some("ea7fb08b7a2dc4619ffb7c7bb38d95a2"),
    ),
    (
        "blank_and_trailing",
        b"\n\n  x = 1   \n\t\n\ty\t \n",
        Some("d42ace22ff15cc655cb708c2ca25210f"),
    ),
    (
        "vertical_tab_and_form_feed",
        b"a\x0b\nb\x0c\n\x0b\x0c\n",
        Some("7e18f737311b2dc3b2f269dd78396b03"),
    ),
    (
        "not_utf8",
        b"\xff\xfe abc \n\xc3(\n",
        Some("877d1151ba6e08c02c9283861fc544bd"),
    ),
    (
        "no_final_newline",
        b"one\ntwo",
        Some("21066d108d5319ecb5a1fc4454f42ef2"),
    ),
    ("only_blank", b"  \n\t\n\r\n", None),
    ("empty", b"", None),
    (
        "unicode_space_kept",
        b"a\xc2\xa0\nb",
        Some("ee17d3069558d7c811b713bcad580f17"),
    ),
];

#[test]
fn the_rule_answers_what_the_line_s_rule_answers() {
    for (name, raw, expected) in CASES {
        assert_eq!(
            fingerprint::of_file(raw).as_deref(),
            *expected,
            "case {name}"
        );
    }
}
