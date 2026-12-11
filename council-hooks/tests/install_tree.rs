//! `council-hooks install tree`: Council's own tree in the hooks root — the key file, the hook
//! packages (a link to a checkout, or the hooks archive unpacked), the record of what was installed
//! and what a person had changed. The step the bash installer's `council_tree_install` was (HK-D16).

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use flate2::write::GzEncoder;
use flate2::Compression;
use serde_json::{json, Value};

use support::council::Council;
use support::{stdout, Sandbox};

const PACKAGE: &str = "ai-council-conventions";

/// `(path, body, mode)` entries into a gzipped tar at `at`.
fn write_archive(at: &Path, entries: &[(String, Vec<u8>, u32)]) -> PathBuf {
    let file = fs::File::create(at).unwrap();
    let mut tar = tar::Builder::new(GzEncoder::new(file, Compression::default()));
    for (path, body, mode) in entries {
        let mut header = tar::Header::new_gnu();
        header.set_size(body.len() as u64);
        header.set_mode(*mode);
        header.set_cksum();
        tar.append_data(&mut header, path, body.as_slice()).unwrap();
    }
    tar.into_inner().unwrap().finish().unwrap();
    at.to_path_buf()
}

/// A hooks archive with the layout `ui/Dockerfile` and `scripts/stage-agent-files.sh` publish.
fn archive(at: &Path, config: &Value) -> PathBuf {
    let config = format!("{}\n", serde_json::to_string_pretty(config).unwrap());
    let member = |path: &str, body: &[u8], mode: u32| (path.to_owned(), body.to_vec(), mode);
    let package = |name: &str| format!("{PACKAGE}/{name}");
    let entries = [
        member(&package("config.json"), config.as_bytes(), 0o644),
        member(&package("agent_tools.py"), b"print('upstream')\n", 0o644),
        member(&package("context.sh"), b"#!/bin/sh\n", 0o644),
        member(&package("__pycache__/x.pyc"), b"bytecode", 0o644),
        member(&package("stray.pyc"), b"bytecode", 0o644),
        member(&package("skills/ai-council/SKILL.md"), b"# skill\n", 0o644),
        member(
            "ai-council-builds/linux-x86_64/council-hooks",
            b"elf",
            0o755,
        ),
        member("install-hooks.sh", b"#!/bin/bash\n", 0o755),
        member("hook-registrations.json", b"{}\n", 0o644),
    ];
    write_archive(at, &entries)
}

/// The hooks root an install in this sandbox writes: `AI_COUNCIL_HOOKS_ROOT`'s default.
fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("HOME")).join(".claude/hooks")
}

fn install(sandbox: &Sandbox, archive: &Path) -> String {
    let archive = archive.display().to_string();
    let out = sandbox.program(&[
        "install",
        "tree",
        "--archive",
        &archive,
        "--from",
        "http://council.test",
        "--program",
        "linux-x86_64",
    ]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}{}",
        stdout(&out),
        stderr(&out)
    );
    stdout(&out)
}

fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

fn read_json(path: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn sha256_hex(path: &Path) -> String {
    let digest = ring::digest::digest(&ring::digest::SHA256, &fs::read(path).unwrap());
    digest.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

fn copies_kept(root: &Path) -> Vec<PathBuf> {
    let mut kept: Vec<PathBuf> = fs::read_dir(root)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| {
            path.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with(".ai-council-hooks-edited-")
        })
        .collect();
    kept.sort();
    kept
}

/// Which build of the program performed this install, and when (HK-7.50): the report to Council
/// carries these, and an install from an archive has no checkout to name.
fn assert_state_names_the_build(state: &serde_json::Value) {
    let built_at = state["built_at"].as_str().unwrap();
    assert!(
        built_at.len() == 20 && built_at.ends_with('Z'),
        "{built_at}"
    );
    assert_eq!(state["working_copy"], "");
    assert_eq!(state["program_stale"], false);
}

fn assert_state_names_the_install(root: &Path, version: &str) {
    let state = read_json(&root.join(".ai-council-hooks-state.json"));
    assert_eq!(state["mode"], "download");
    assert_eq!(state["version"], version);
    assert_eq!(state["download_base"], "http://council.test");
    assert_eq!(state["mcp_url_override"], "http://council.test:9/mcp");
    assert_eq!(state["program"], "linux-x86_64");
    assert_state_names_the_build(&state);
    let installed_at = state["installed_at"].as_str().unwrap();
    assert!(
        installed_at.len() == 20 && installed_at.ends_with('Z'),
        "{installed_at}"
    );
    let files: Vec<&String> = state["files"].as_object().unwrap().keys().collect();
    let expected = [
        "agent_tools.py",
        "config.json",
        "context.sh",
        "skills/ai-council/SKILL.md",
    ]
    .map(|name| format!("{PACKAGE}/{name}"));
    assert_eq!(
        files,
        expected.iter().collect::<Vec<_>>(),
        "every file of the package, sorted, without bytecode"
    );
}

fn assert_state_names_what_the_archive_put_beside_the_packages(root: &Path) {
    let state = read_json(&root.join(".ai-council-hooks-state.json"));
    assert_eq!(
        state["unpacked"],
        json!([
            "ai-council-conventions",
            "hook-registrations.json",
            "install-hooks.sh"
        ]),
        "what the archive put in the hooks root, read off the archive; the builds are taken out"
    );
}

#[test]
fn a_download_install_unpacks_the_archive_and_records_its_version_and_files() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_MCP_URL", "http://council.test:9/mcp");
    let tarball = archive(&sandbox.path().join("hooks.tar.gz"), &json!({"timeout": 5}));
    let said = install(&sandbox, &tarball);
    let (root, version) = (root(&sandbox), sha256_hex(&tarball));

    assert!(root
        .join(PACKAGE)
        .join("skills/ai-council/SKILL.md")
        .is_file());
    assert!(
        root.join("install-hooks.sh").is_file(),
        "the archive is unpacked whole, as tar xzf did"
    );
    assert!(
        !root.join("ai-council-builds").exists(),
        "the builds leave with the directory they came in"
    );
    assert_state_names_the_install(&root, &version);
    assert_state_names_what_the_archive_put_beside_the_packages(&root);
    let packaged = read_json(&root.join(".ai-council-hooks-config.packaged.json"));
    assert_eq!(packaged, json!({"timeout": 5}));
    assert!(!root.join(".ai-council-update-notice").exists());
    let line = format!(
        "[ok] Extracted hooks into {} (version {})",
        root.display(),
        &version[..12]
    );
    assert!(said.contains(&line), "{said}");
}

#[cfg(unix)]
#[test]
fn the_package_s_scripts_are_executable_whatever_the_archive_carried() {
    use std::os::unix::fs::PermissionsExt;
    let sandbox = Sandbox::new();
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    let script = root(&sandbox).join(PACKAGE).join("context.sh");
    assert_eq!(
        fs::metadata(script).unwrap().permissions().mode() & 0o111,
        0o111
    );
}

/// A first install, then the person's edits, then an update that changes one default.
fn an_update_after_edits(sandbox: &Sandbox) -> String {
    let package = root(sandbox).join(PACKAGE);
    let one = json!({"timeout": 5, "batch_debounce_minutes": 5});
    install(sandbox, &archive(&sandbox.path().join("one.tar.gz"), &one));
    fs::write(
        package.join("config.json"),
        "{\"timeout\": 5, \"batch_debounce_minutes\": 30}\n",
    )
    .unwrap();
    fs::write(package.join("agent_tools.py"), "print('mine')\n").unwrap();
    let two = json!({"timeout": 9, "batch_debounce_minutes": 5});
    install(sandbox, &archive(&sandbox.path().join("two.tar.gz"), &two))
}

#[test]
fn an_update_keeps_the_person_s_config_and_takes_the_new_defaults() {
    let sandbox = Sandbox::new();
    let said = an_update_after_edits(&sandbox);
    let root = root(&sandbox);
    let merged = read_json(&root.join(PACKAGE).join("config.json"));
    assert_eq!(
        merged["batch_debounce_minutes"], 30,
        "the person's edit was reset by the update"
    );
    assert_eq!(
        merged["timeout"], 9,
        "an upstream default did not reach the person"
    );
    assert_eq!(
        read_json(&root.join(".ai-council-hooks-config.packaged.json"))["timeout"],
        9
    );
    assert!(
        said.contains("[ok] Preserved user config overrides in config.json"),
        "{said}"
    );
}

#[test]
fn an_update_copies_aside_what_the_person_edited_and_names_it() {
    let sandbox = Sandbox::new();
    let said = an_update_after_edits(&sandbox);
    let root = root(&sandbox);
    let edited = root.join(PACKAGE).join("agent_tools.py");
    assert_eq!(fs::read_to_string(edited).unwrap(), "print('upstream')\n");
    let kept = copies_kept(&root);
    assert_eq!(kept.len(), 1, "{kept:?}");
    let copy = fs::read_to_string(kept[0].join(PACKAGE).join("agent_tools.py")).unwrap();
    assert_eq!(copy, "print('mine')\n");
    assert!(
        !kept[0].join(PACKAGE).join("context.sh").exists(),
        "only what was edited is copied"
    );
    let notice = fs::read_to_string(root.join(".ai-council-update-notice")).unwrap();
    let head = "AI Council hooks update replaced 2 file(s) you had edited locally:\n";
    assert!(notice.starts_with(head), "{notice}");
    assert!(
        notice.contains("  - ai-council-conventions/agent_tools.py\n"),
        "{notice}"
    );
    assert!(notice.contains("link mode"), "{notice}");
    assert!(
        said.contains("[warn] 2 locally edited hook file(s) replaced; copies in "),
        "{said}"
    );
}

#[test]
fn an_update_with_nothing_edited_writes_no_notice() {
    let sandbox = Sandbox::new();
    let tarball = archive(&sandbox.path().join("one.tar.gz"), &json!({"timeout": 5}));
    install(&sandbox, &tarball);
    let said = install(&sandbox, &tarball);
    assert!(!root(&sandbox).join(".ai-council-update-notice").exists());
    assert!(copies_kept(&root(&sandbox)).is_empty());
    assert!(!said.contains("locally edited"), "{said}");
    assert!(
        said.contains("[ok] Extracted hooks into"),
        "control: the second install ran: {said}"
    );
}

#[test]
fn an_install_older_than_the_manifest_says_it_cannot_tell_edits_from_upstream() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    fs::create_dir_all(root.join(PACKAGE)).unwrap();
    fs::write(root.join(PACKAGE).join("agent_tools.py"), "old\n").unwrap();
    fs::write(
        root.join(".ai-council-hooks-state.json"),
        "{\"mode\": \"download\"}",
    )
    .unwrap();
    let said = install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    assert!(
        said.contains("[info] no file manifest from the previous install"),
        "{said}"
    );
    assert!(!root.join(".ai-council-update-notice").exists());
}

#[test]
fn a_retired_package_left_by_an_earlier_install_is_taken_out() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    fs::create_dir_all(root.join("ai-council-telemetry")).unwrap();
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    assert!(!root.join("ai-council-telemetry").exists());
}

/// An archive whose one entry is `../escape` — a name `append_data` refuses, so it goes into the
/// header by hand.
fn archive_escaping(at: &Path) -> PathBuf {
    let file = fs::File::create(at).unwrap();
    let mut tar = tar::Builder::new(GzEncoder::new(file, Compression::default()));
    let mut header = tar::Header::new_gnu();
    header.set_size(3);
    header.set_mode(0o644);
    header.as_old_mut().name[..9].copy_from_slice(b"../escape");
    header.set_cksum();
    tar.append(&header, &b"bad"[..]).unwrap();
    tar.into_inner().unwrap().finish().unwrap();
    at.to_path_buf()
}

#[test]
fn an_archive_entry_that_leaves_the_hooks_root_is_refused_and_nothing_is_replaced() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    install(
        &sandbox,
        &archive(&sandbox.path().join("good.tar.gz"), &json!({})),
    );
    let bad = archive_escaping(&sandbox.path().join("bad.tar.gz"))
        .display()
        .to_string();
    let out = sandbox.program(&["install", "tree", "--archive", &bad, "--from", "http://c"]);
    assert_eq!(out.status.code(), Some(1));
    assert!(stderr(&out).contains("../escape"), "{}", stderr(&out));
    assert!(!root.parent().unwrap().join("escape").exists());
    assert!(
        root.join(PACKAGE).join("config.json").is_file(),
        "the installed package was kept"
    );
}

#[test]
fn the_key_is_kept_beside_the_packages_for_the_owner_alone_and_a_run_without_one_keeps_it() {
    let mut sandbox = Sandbox::new();
    let tarball = archive(&sandbox.path().join("a.tar.gz"), &json!({}));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_one");
    let said = install(&sandbox, &tarball);
    let key = root(&sandbox).join(".ai-council-api-key");
    assert_eq!(fs::read_to_string(&key).unwrap(), "aic_one\n");
    assert!(
        said.contains("[ok] Council's key for the hook program:"),
        "{said}"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(
            fs::metadata(&key).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    install(&sandbox, &tarball);
    assert_eq!(fs::read_to_string(&key).unwrap(), "aic_one\n");
}

/// A checkout's `scripts/` with the package, and a hooks root a download install and the retired
/// telemetry package were left in.
fn a_checkout_over_an_old_install(sandbox: &Sandbox) -> PathBuf {
    let scripts = sandbox.path().join("checkout/scripts");
    let package = scripts.join("hooks").join(PACKAGE);
    fs::create_dir_all(&package).unwrap();
    fs::write(package.join("context.sh"), "#!/bin/sh\n").unwrap();
    let root = root(sandbox);
    fs::create_dir_all(root.join(PACKAGE)).unwrap();
    fs::write(
        root.join(PACKAGE).join("stale"),
        "a download install's copy",
    )
    .unwrap();
    fs::create_dir_all(root.join("ai-council-telemetry")).unwrap();
    scripts
}

#[cfg(unix)]
#[test]
fn link_mode_links_the_checkout_s_package_and_records_the_mode() {
    let sandbox = Sandbox::new();
    let scripts = a_checkout_over_an_old_install(&sandbox);
    let args = [
        "install",
        "tree",
        "--link",
        &scripts.display().to_string(),
        "--program",
        "built",
    ];
    let out = sandbox.program(&args);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    let (root, link) = (root(&sandbox), root(&sandbox).join(PACKAGE));
    assert_eq!(
        fs::read_link(&link).unwrap(),
        scripts.join("hooks").join(PACKAGE)
    );
    assert!(!root.join("ai-council-telemetry").exists());
    let state = read_json(&root.join(".ai-council-hooks-state.json"));
    assert_eq!(state["mode"], "link");
    assert_eq!(state["program"], "built");
    // The checkout this install came from is named — the person reads it to know which program
    // computed the numbers (HK-7.50). This sandbox's "checkout" is a directory with no git in it,
    // so the field says "not a checkout" and the road is said in the output instead.
    assert_eq!(state["working_copy"], "");
    assert_eq!(state["program_stale"], false);
    assert!(state["built_at"].as_str().unwrap().ends_with('Z'));
    assert!(stdout(&out).contains(&format!("[ok] Symlinked: {} -> ", link.display())));
    assert!(stdout(&out).contains("[ok] Installed from this checkout (link)"));
}

#[test]
fn a_step_it_does_not_know_is_refused_before_anything_is_written() {
    let sandbox = Sandbox::new();
    let out = sandbox.program(&["install", "everything"]);
    assert_eq!(out.status.code(), Some(2));
    assert!(!root(&sandbox).exists());
}

/// An archive without the members `gone` names, otherwise the one `archive` writes.
fn archive_without(at: &Path, gone: &str) -> PathBuf {
    let full = archive(&at.with_extension("full"), &json!({}));
    let mut kept = Vec::new();
    let mut tar = tar::Archive::new(flate2::read::GzDecoder::new(fs::File::open(full).unwrap()));
    for entry in tar.entries().unwrap() {
        let mut entry = entry.unwrap();
        let path = entry.path().unwrap().display().to_string();
        if path != gone {
            let mut body = Vec::new();
            std::io::Read::read_to_end(&mut entry, &mut body).unwrap();
            kept.push((path, body, entry.header().mode().unwrap()));
        }
    }
    write_archive(at, &kept)
}

fn names_in(dir: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(dir)
        .unwrap()
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    names
}

#[test]
fn an_update_takes_out_what_the_new_archive_no_longer_puts_beside_the_packages() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    fs::write(root.join("my-own-hook.sh"), "#!/bin/sh\n").unwrap();

    install(
        &sandbox,
        &archive_without(&sandbox.path().join("b.tar.gz"), "install-hooks.sh"),
    );

    assert!(!root.join("install-hooks.sh").exists());
    assert!(
        root.join("hook-registrations.json").is_file(),
        "control: a member still shipped stays"
    );
    assert!(
        root.join("my-own-hook.sh").is_file(),
        "the person's own file is not the archive's"
    );
    let state = read_json(&root.join(".ai-council-hooks-state.json"));
    assert_eq!(
        state["unpacked"],
        json!(["ai-council-conventions", "hook-registrations.json"])
    );
}

/// A sandbox whose PATH holds no agent: an uninstall's targets run on files alone.
fn sandbox_without_agents() -> Sandbox {
    let mut sandbox = Sandbox::new();
    let empty = sandbox.path().join("empty-path");
    fs::create_dir_all(&empty).unwrap();
    sandbox.set("PATH", &empty.display().to_string());
    sandbox
}

/// The files the self-update leaves in the hooks root, written by the hook itself: its check
/// against a Council advertising a new version whose archive it cannot fetch.
fn self_update_ran(sandbox: &Sandbox) {
    let state = root(sandbox).join(".ai-council-hooks-state.json");
    let mut doc = read_json(&state);
    let (_council, url) = Council::serve(&[(
        "GET /agent/ai-council-hooks.tar.gz.sha256 ",
        "2222222222222222222222222222222222222222222222222222222222222222",
    )]);
    doc["download_base"] = json!(url);
    fs::write(&state, doc.to_string()).unwrap();
    let out = sandbox.program(&["update-check"]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}{}",
        stdout(&out),
        stderr(&out)
    );
    assert!(
        root(sandbox).join(".self-update-status").is_file(),
        "control: the self-update wrote its status"
    );
}

fn uninstall(sandbox: &Sandbox) -> String {
    let out = sandbox.program(&["install", "--uninstall"]);
    let said = format!("{}{}", stdout(&out), stderr(&out));
    assert_eq!(out.status.code(), Some(0), "{said}");
    said
}

#[test]
fn an_uninstall_leaves_the_hooks_root_as_it_was_before_the_install() {
    let sandbox = sandbox_without_agents();
    let root = root(&sandbox);
    fs::create_dir_all(&root).unwrap();
    fs::write(root.join("my-own-hook.sh"), "#!/bin/sh\n").unwrap();
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    self_update_ran(&sandbox);
    assert!(
        root.join("install-hooks.sh").is_file() && root.join("hook-registrations.json").is_file()
    );

    let said = uninstall(&sandbox);

    assert_eq!(names_in(&root), ["my-own-hook.sh"], "{said}");
}

#[test]
fn an_uninstall_of_an_install_that_did_not_record_what_it_unpacked_says_what_may_be_left() {
    let sandbox = sandbox_without_agents();
    let root = root(&sandbox);
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    let state = root.join(".ai-council-hooks-state.json");
    let mut doc = read_json(&state);
    doc.as_object_mut().unwrap().remove("unpacked");
    fs::write(&state, doc.to_string()).unwrap();

    let said = uninstall(&sandbox);

    assert!(
        said.contains(&format!(
            "[warn] this install did not record what its archive put beside the packages: files it unpacked may be left in {}",
            root.display()
        )),
        "{said}"
    );
    assert!(
        root.join("install-hooks.sh").is_file(),
        "nothing is guessed: {said}"
    );
}

/// The update takes out what the last install recorded and the new archive does not carry, so a
/// record naming a place outside the hooks root must not reach a removal. (The uninstall cannot be
/// led out: it judges the names it finds in the hooks root.)
#[test]
fn a_recorded_name_that_is_not_a_plain_file_name_is_not_taken_out() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    install(
        &sandbox,
        &archive(&sandbox.path().join("a.tar.gz"), &json!({})),
    );
    let outside = root.parent().unwrap().join("outside.txt");
    fs::write(&outside, "the person's\n").unwrap();
    let state = root.join(".ai-council-hooks-state.json");
    let mut doc = read_json(&state);
    doc["unpacked"] = json!(["../outside.txt", "install-hooks.sh"]);
    fs::write(&state, doc.to_string()).unwrap();

    install(
        &sandbox,
        &archive_without(&sandbox.path().join("b.tar.gz"), "install-hooks.sh"),
    );

    assert!(outside.is_file(), "a name leading out of the hooks root");
    assert!(
        !root.join("install-hooks.sh").exists(),
        "control: a plain name the new archive does not carry is taken"
    );
}
