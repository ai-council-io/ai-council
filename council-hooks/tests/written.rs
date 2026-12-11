//! `crate::written` on the shapes `written_paths.sh` was written for, where its Python tests do not
//! reach: a file is named only if it is there, a path climbs with `..`, a `cd` decides where a
//! relative target lands. The extraction rules themselves are held by
//! `tests/unit/test_hooks/test_written_paths*.py` through `council-hooks written-paths`.

use std::fs;

use council_hooks::written::{command_directory, normal_path, shell_code, written_files};

#[test]
fn a_path_is_made_absolute_without_dot_segments() {
    assert_eq!(normal_path("/a/b/../c/./d//e"), "/a/c/d/e");
    assert_eq!(normal_path("/a/.."), "/");
    assert_eq!(normal_path("/../a"), "/a");
}

#[test]
fn only_a_file_that_is_there_is_named_from_where_the_command_wrote() {
    let dir = tempfile::tempdir().unwrap();
    let start = dir.path().join("s");
    fs::create_dir_all(start.join("sub")).unwrap();
    fs::write(start.join("sub/a.txt"), "z").unwrap();
    fs::write(dir.path().join("up.txt"), "z").unwrap();
    let start = start.to_str().unwrap();
    let command = "cd sub && printf z > a.txt; echo y > ../../up.txt; echo n > missing.txt";
    assert_eq!(
        written_files(command, start, "/home/x"),
        [
            format!("{start}/sub/a.txt"),
            format!("{}/up.txt", dir.path().display())
        ]
    );
}

#[test]
fn a_file_under_home_is_read_from_home() {
    let home = tempfile::tempdir().unwrap();
    fs::write(home.path().join("n.md"), "z").unwrap();
    let home = home.path().to_str().unwrap();
    assert_eq!(
        written_files("echo x > ~/n.md", "/nowhere", home),
        [format!("{home}/n.md")]
    );
}

#[test]
fn a_cd_the_text_cannot_settle_names_no_directory() {
    let code = |command: &str| shell_code(command);
    assert_eq!(
        command_directory(&code("ls"), "/s", "/h"),
        Some("/s".into())
    );
    assert_eq!(
        command_directory(&code("cd /a && ls"), "/s", "/h"),
        Some("/a".into())
    );
    assert_eq!(
        command_directory(&code("cd ~/w; ls"), "/s", "/h"),
        Some("/h/w".into())
    );
    assert_eq!(
        command_directory(&code("cd \"$D\" && ls"), "/s", "/h"),
        None
    );
    assert_eq!(command_directory(&code("cd /a; cd /b"), "/s", "/h"), None);
}
