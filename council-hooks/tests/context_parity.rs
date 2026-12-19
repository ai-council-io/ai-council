//! The program's parts of the context hook against the REAL blocks of `context.sh`, cut out of the
//! script by their first and last lines and run under the hook libraries: what the bash hook would
//! compute on one input, the program must compute on the same.
//!
//! The script is read from the commit it was last whole at (`REFERENCE`, as the parity instrument's
//! `tests/hook_parity/specs.py` names it): since HK-3.2 the tree holds a stand-in that does nothing.

mod support;

use std::path::Path;
use std::process::Command;

use council_hooks::git_facts::{self, Facts};
use support::{stdout, Sandbox};

/// The commit whose `context.sh` is the bash hook the program replaced.
const REFERENCE: &str = "e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125";

/// The lines of `context.sh` from the one starting `first` up to the one starting `last`
/// (included, or excluded when `last` starts with `#`).
fn block(first: &str, last: &str) -> String {
    let shown = Command::new("git")
        .arg("-C")
        .arg(env!("CARGO_MANIFEST_DIR"))
        .args([
            "show",
            &format!("{REFERENCE}:scripts/hooks/ai-council-conventions/context.sh"),
        ])
        .output()
        .unwrap();
    assert!(
        shown.status.success(),
        "the bash hook at {REFERENCE}: {}",
        String::from_utf8_lossy(&shown.stderr)
    );
    let script = String::from_utf8(shown.stdout).unwrap();
    let lines: Vec<&str> = script.lines().collect();
    let from = lines
        .iter()
        .position(|l| l.trim_start().starts_with(first))
        .expect(first);
    let to = from
        + lines[from..]
            .iter()
            .position(|l| l.trim_start().starts_with(last))
            .expect(last);
    let end = if last.starts_with('#') { to } else { to + 1 };
    lines[from..end].join("\n")
}

fn git(dir: &Path, args: &[&str]) {
    let done = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(args)
        .output()
        .unwrap();
    assert!(
        done.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&done.stderr)
    );
}

/// A repository with one commit on `topic`, and a second, detached one.
fn repositories(base: &Path) -> (std::path::PathBuf, std::path::PathBuf) {
    let (topic, detached) = (base.join("topic"), base.join("detached"));
    for repo in [&topic, &detached] {
        std::fs::create_dir_all(repo.join("src")).unwrap();
        std::fs::write(repo.join("src/a.py"), "x").unwrap();
        git(repo, &["init", "-q", "-b", "topic"]);
        git(repo, &["add", "."]);
        git(
            repo,
            &[
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-qm",
                "one",
            ],
        );
    }
    git(&detached, &["checkout", "-q", "--detach"]);
    (topic, detached)
}

/// BRANCH, TREE_ROOT, TREE_ID and SESSION_TREE_ID as `context.sh` computes them.
fn by_bash(sandbox: &Sandbox, file: &str, cwd: &str, session_dir: &Path) -> Vec<String> {
    let script = format!(
        "FILE_PATH=\"$1\"; HOOK_CWD=\"$2\"; SESSION_STATE_DIR=\"$3\"\n{}\n{}\n\
         printf '%s\\n' \"$BRANCH\" \"$TREE_ROOT\" \"$TREE_ID\" \"$SESSION_TREE_ID\"",
        block("GIT_DIR_OF_FILE=", "TREE_ID=$(hook_tree_id"),
        block("SESSION_TREE_ID=\"\"", "# The session a SPAWNER"),
    );
    let said = stdout(&sandbox.bash(&script, &[file, cwd, &session_dir.display().to_string()]));
    said.lines().map(str::to_owned).collect()
}

fn by_program(file: &str, cwd: &str, session_dir: &Path) -> Vec<String> {
    let facts = git_facts::of_file(file).unwrap_or_default();
    let session = git_facts::session_tree_id(session_dir, cwd, &facts);
    let Facts {
        branch,
        root,
        tree_id,
    } = facts;
    vec![branch, root, tree_id, session]
}

fn path(p: &Path) -> String {
    p.display().to_string()
}

/// (file, the session's working directory): its own tree, another tree, a subdirectory of a
/// detached tree, a file outside any tree, a working directory outside any, none.
fn cases(base: &Path, topic: &Path, detached: &Path) -> Vec<(String, String)> {
    let outside = base.join("outside");
    std::fs::create_dir_all(&outside).unwrap();
    std::fs::write(outside.join("b.txt"), "x").unwrap();
    let a = path(&topic.join("src/a.py"));
    vec![
        (a.clone(), path(topic)),
        (a.clone(), path(detached)),
        (path(&detached.join("src/a.py")), path(&topic.join("src"))),
        (path(&outside.join("b.txt")), path(topic)),
        (a.clone(), path(&outside)),
        (a, String::new()),
    ]
}

#[test]
fn where_a_file_is_read_is_what_context_sh_measures() {
    let sandbox = Sandbox::new();
    let (topic, detached) = repositories(sandbox.path());
    for (i, (file, cwd)) in cases(sandbox.path(), &topic, &detached).iter().enumerate() {
        let bash = by_bash(&sandbox, file, cwd, &sandbox.path().join(format!("b{i}")));
        let program_dir = sandbox.path().join(format!("p{i}"));
        assert_eq!(
            by_program(file, cwd, &program_dir),
            bash,
            "{file} from {cwd:?}"
        );
        let cached = by_program(file, cwd, &program_dir);
        assert_eq!(cached, bash, "again, from the cache: {file} from {cwd:?}");
        let held =
            |dir: &Path| std::fs::read_dir(dir.join("tree-of-cwd")).map_or(0, Iterator::count);
        let (bash_held, program_held) = (
            held(&sandbox.path().join(format!("b{i}"))),
            held(&program_dir),
        );
        assert_eq!(
            program_held, bash_held,
            "what is cached: {file} from {cwd:?}"
        );
    }
}

#[test]
fn a_session_in_another_tree_is_told_apart_from_the_file_s() {
    let sandbox = Sandbox::new();
    let (topic, detached) = repositories(sandbox.path());
    let file = path(&topic.join("src/a.py"));
    let known = by_program(&file, &path(&detached), &sandbox.path().join("k"));
    assert_eq!(known[0], "topic", "the branch");
    assert_eq!(
        known[2],
        git_facts::tree_id(&path(&topic)),
        "the file's tree"
    );
    assert_eq!(
        known[3],
        git_facts::tree_id(&path(&detached)),
        "the session's tree"
    );
    assert_ne!(known[2], known[3]);
    let detached_file = by_program(
        &path(&detached.join("src/a.py")),
        "",
        &sandbox.path().join("d"),
    );
    assert_eq!(detached_file[0], "", "a detached HEAD names no branch");
}

#[test]
fn a_cache_file_that_holds_no_digest_is_no_tree() {
    let sandbox = Sandbox::new();
    let (topic, _) = repositories(sandbox.path());
    let file = topic.join("src/a.py").display().to_string();
    let cwd = sandbox.path().join("elsewhere").display().to_string();
    for held in ["not a digest", "abc123\n", ""] {
        let (bash_dir, program_dir) = (sandbox.path().join("b"), sandbox.path().join("p"));
        for dir in [&bash_dir, &program_dir] {
            let cache = dir
                .join("tree-of-cwd")
                .join(council_hooks::reanalysis::digest_of(&cwd, 32));
            std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
            std::fs::write(cache, held).unwrap();
        }
        let bash = by_bash(&sandbox, &file, &cwd, &bash_dir);
        assert_eq!(by_program(&file, &cwd, &program_dir), bash, "{held:?}");
    }
    let held = by_bash(&sandbox, &file, &cwd, &sandbox.path().join("b"));
    assert_eq!(held[3], "", "control: an empty cache file reads as no tree");
}

#[test]
fn a_tree_id_is_the_one_hook_tree_id_gives() {
    let sandbox = Sandbox::new();
    for top in ["/home/u/projects/x", "", "/путь с пробелом"] {
        let bash = stdout(&sandbox.bash("hook_tree_id \"$1\"", &[top]));
        assert_eq!(git_facts::tree_id(top), bash, "{top:?}");
    }
}

/// A directory's files as (path under it, content), sorted.
type Tree = Vec<(String, String)>;

/// A render's directory laid out from `rendered`, as `context.sh` holds it before it decides.
fn rendered_dir(base: &Path, rendered: &council_hooks::render::Rendered) -> std::path::PathBuf {
    let dir = base.join("rendered");
    std::fs::create_dir_all(&dir).unwrap();
    council_hooks::render::lay_out(&dir, rendered).unwrap();
    std::fs::write(dir.join("report"), "{\"r\":1}\n").unwrap();
    dir
}

/// The agent's queue and the session's parked reports after `context.sh`'s queue block ran.
fn parked_by_bash(
    sandbox: &Sandbox,
    agent_dir: &Path,
    rendered: &council_hooks::render::Rendered,
) -> Vec<(String, String)> {
    let dir = rendered_dir(sandbox.path(), rendered);
    let script = format!(
        "AGENT_STATE_DIR=\"$1\"; CTX_SESSION_DIR=\"$1\"; R=\"$2\"; DEDUP_KEY=k; REL_PATH=src/a.py\n\
         MSG=$(cat \"$R/text\"); CONVENTION_LEDGER=\"$R/conventions\"; KNOWLEDGE_LEDGER=\"$R/knowledge\"\n\
         RECEIPT=\"$R/receipt\"; RENDER_REPORT=\"$R/report\"\n{}\nfi",
        block("CTX_QUEUE_DIR=\"$AGENT_STATE_DIR/pending-delivery\"", "hook_file_render_report \"$RENDER_REPORT\" \"$CTX_SESSION_DIR/render-parked\""),
    );
    sandbox.bash(
        &script,
        &[&agent_dir.display().to_string(), &dir.display().to_string()],
    );
    tree(agent_dir)
}

fn tree(dir: &Path) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for sub in ["pending-delivery", "render-parked"] {
        for entry in std::fs::read_dir(dir.join(sub))
            .into_iter()
            .flatten()
            .flatten()
        {
            let name = format!("{sub}/{}", entry.file_name().to_string_lossy());
            out.push((
                name,
                std::fs::read_to_string(entry.path()).unwrap_or_default(),
            ));
        }
    }
    out.sort();
    out
}

/// The queue and parked report one rendered text leaves, by bash and by the program.
fn park_both(rendered: &council_hooks::render::Rendered) -> (Tree, Tree) {
    let sandbox = Sandbox::new();
    let (bash_dir, program_dir) = (sandbox.path().join("b"), sandbox.path().join("p"));
    for dir in [&bash_dir, &program_dir] {
        std::fs::create_dir_all(dir.join("pending-delivery")).unwrap();
        std::fs::write(dir.join("pending-delivery/.kno-context-k"), "stale\n").unwrap();
    }
    let bash = parked_by_bash(&sandbox, &bash_dir, rendered);
    let queue = program_dir.join("pending-delivery");
    assert!(council_hooks::ledger::park(
        &queue,
        "context-k",
        rendered.message(),
        rendered,
        None
    ));
    council_hooks::ledger::file_render_report(
        "{\"r\":1}\n",
        &program_dir.join("render-parked"),
        "context-k",
    );
    (bash, tree(&program_dir))
}

#[test]
fn a_large_text_is_parked_as_context_sh_parks_it() {
    let full = council_hooks::render::Rendered {
        text: "big text\n\n".to_owned(),
        conventions: "k1 pending\n".to_owned(),
        knowledge: "f1 key1\n".to_owned(),
        receipt: "Council: 1 entry".to_owned(),
        report: "{\"r\":1}\n".to_owned(),
    };
    let bare = council_hooks::render::Rendered {
        text: "t\n".to_owned(),
        ..Default::default()
    };
    for rendered in [&full, &bare] {
        let (bash, program) = park_both(rendered);
        assert_eq!(program, bash, "{rendered:?}");
        let text = format!("{}\n", rendered.message());
        assert!(
            bash.iter()
                .any(|(n, c)| n == "pending-delivery/context-k" && *c == text),
            "control: {bash:?}"
        );
    }
}
