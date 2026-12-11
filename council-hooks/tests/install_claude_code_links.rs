//! `council-hooks install claude-code commands|skill`: the links that put Council's slash commands
//! and its skill into Claude Code. Each case reads through the link it made: `ln -sfn` once made
//! links that dangled, and nested a new link inside a directory already at the place, while the
//! installer printed `[ok]` for each.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use support::{stdout, Sandbox};

const PACKAGE: &str = "ai-council-conventions";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        let outcomes = sandbox.path().join("outcomes.tsv");
        sandbox.set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
        Self { sandbox }
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn claude(&self) -> PathBuf {
        self.home().join(".claude")
    }

    /// A checkout's `scripts/` with the package: one command and the skill.
    fn checkout(&self) -> PathBuf {
        let scripts = self.sandbox.path().join("checkout/scripts");
        fill_package(&scripts.join("hooks").join(PACKAGE));
        scripts
    }

    /// The package as a download unpacks it, in the hooks root.
    fn unpacked(&self) -> PathBuf {
        let package = self.claude().join("hooks").join(PACKAGE);
        fill_package(&package);
        package
    }

    fn run(&self, step: &str, link: Option<&Path>) -> Output {
        let mut args = vec!["install", "claude-code", step];
        let shown = link.map(|path| path.display().to_string());
        if let Some(scripts) = &shown {
            args.extend(["--link", scripts]);
        }
        self.sandbox.program(&args)
    }

    fn ok(&self, step: &str, link: Option<&Path>) -> String {
        let out = self.run(step, link);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    fn outcomes(&self) -> String {
        fs::read_to_string(self.sandbox.var("AC_LEVEL_OUTCOMES")).unwrap_or_default()
    }
}

fn fill_package(package: &Path) {
    fs::create_dir_all(package.join("commands")).unwrap();
    fs::write(
        package.join("commands/council-without-kb.md"),
        "the command\n",
    )
    .unwrap();
    fs::create_dir_all(package.join("skills/ai-council")).unwrap();
    fs::write(package.join("skills/ai-council/SKILL.md"), "the skill\n").unwrap();
}

#[cfg(unix)]
fn symlink(target: &str, link: &Path) {
    fs::create_dir_all(link.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink(target, link).unwrap();
}

#[cfg(unix)]
#[test]
fn a_checkout_s_commands_are_relative_links_that_resolve() {
    let world = World::new();
    let scripts = world.checkout();
    let commands = scripts.parent().unwrap().join(".claude/commands");

    let said = world.ok("commands", Some(&scripts));

    let link = commands.join("council-without-kb.md");
    let relative = "../../scripts/hooks/ai-council-conventions/commands/council-without-kb.md";
    assert_eq!(
        fs::read_link(&link).unwrap(),
        PathBuf::from(relative),
        "the checkout cannot move"
    );
    assert_eq!(
        fs::read_to_string(&link).unwrap(),
        "the command\n",
        "the link dangles"
    );
    assert!(
        said.contains("[ok] Command: council-without-kb.md"),
        "{said}"
    );
}

#[cfg(unix)]
#[test]
fn only_our_links_to_commands_the_package_no_longer_ships_are_pruned() {
    let world = World::new();
    let scripts = world.checkout();
    let commands = scripts.parent().unwrap().join(".claude/commands");
    let retired = "../../scripts/hooks/ai-council-conventions/commands/retired.md";
    symlink(retired, &commands.join("retired.md"));
    symlink("../../nowhere/foreign.md", &commands.join("foreign.md"));
    let user_retired = world.claude().join("commands/retired.md");
    let gone = world.unpacked().join("commands/retired.md");
    symlink(&gone.display().to_string(), &user_retired);

    let said = world.ok("commands", Some(&scripts));

    let there = |path: &Path| fs::symlink_metadata(path).is_ok();
    assert!(
        !there(&commands.join("retired.md")),
        "a link to a retired command was left, dangling"
    );
    assert!(said.contains("[ok] Removed retired command: retired.md"));
    assert!(
        there(&commands.join("foreign.md")),
        "the prune reached past its own"
    );
    assert!(
        !there(&user_retired),
        "the user-scope link a download install left was not pruned"
    );
}

#[cfg(unix)]
#[test]
fn a_download_s_commands_are_user_scope_links_into_the_unpacked_package() {
    let world = World::new();
    let package = world.unpacked();

    let said = world.ok("commands", None);

    let link = world.claude().join("commands/council-without-kb.md");
    assert_eq!(
        fs::read_link(&link).unwrap(),
        package.join("commands/council-without-kb.md")
    );
    assert_eq!(fs::read_to_string(&link).unwrap(), "the command\n");
    assert!(
        said.contains("[ok] Command (user scope): council-without-kb.md"),
        "{said}"
    );
}

#[cfg(unix)]
#[test]
fn the_skill_replaces_a_stale_directory_and_its_level_is_recorded() {
    let world = World::new();
    let scripts = world.checkout();
    let stale = world.claude().join("skills/ai-council");
    fs::create_dir_all(&stale).unwrap();
    fs::write(stale.join("SKILL.md"), "stale hand-installed copy\n").unwrap();

    let said = world.ok("skill", Some(&scripts));

    let link = world.claude().join("skills/ai-council");
    let kind = fs::symlink_metadata(&link).unwrap().file_type();
    assert!(
        kind.is_symlink(),
        "the stale directory survived: the repository's skill never took over"
    );
    let skill = scripts
        .join("hooks")
        .join(PACKAGE)
        .join("skills/ai-council");
    assert_eq!(fs::read_link(&link).unwrap(), skill);
    assert_eq!(
        fs::read_to_string(link.join("SKILL.md")).unwrap(),
        "the skill\n"
    );
    assert!(
        said.contains("[ok] Skill (user scope): ai-council"),
        "{said}"
    );
    let recorded = format!("claude-code\tskill\tok\t{}\n", link.display());
    assert_eq!(world.outcomes(), recorded);
}

#[cfg(unix)]
#[test]
fn a_tree_without_the_skill_refuses_the_level_in_words() {
    let world = World::new();
    let package = world.unpacked();
    fs::remove_dir_all(package.join("skills")).unwrap();

    let said = world.ok("skill", None);

    assert!(
        said.contains("the ai-council skill is not in Council's tree"),
        "{said}"
    );
    let outcomes = world.outcomes();
    assert!(
        outcomes.starts_with("claude-code\tskill\trefused\t"),
        "a skill that is not there was recorded as installed: {outcomes}"
    );
}

#[cfg(unix)]
#[test]
fn claude_config_dir_is_where_the_skill_and_the_commands_go() {
    let mut world = World::new();
    let config = world.sandbox.path().join("config");
    world
        .sandbox
        .set("CLAUDE_CONFIG_DIR", &config.display().to_string());
    world.unpacked();

    world.ok("skill", None);
    world.ok("commands", None);

    assert!(config.join("skills/ai-council/SKILL.md").is_file());
    assert!(config.join("commands/council-without-kb.md").is_file());
    assert!(
        !world.claude().join("skills").exists(),
        "~/.claude is not read when the variable is set"
    );
}
