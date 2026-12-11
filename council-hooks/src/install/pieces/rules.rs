//! Council's block in an agent's rules file: one paragraph between Council's begin and end lines,
//! naming the agent and telling its model to ask Council first. The person's text around it stays;
//! a file left with nothing but the block was Council's, and goes with it.
//!
//! A file of Council's own that an agent's settings list (Aider's `read:`, HK-7.5) is only taken
//! out (`Listed::drop`): the one agent that read rules that way is retired (HK-D19), and no agent
//! Council supports lists one, so nothing writes such a file any more.

use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use crate::install::files::write_keeping_mode;
use crate::install::yaml_block;

pub const BEGIN: &str = "<!-- ai-council:begin (written by AI Council's hook installer; its --uninstall takes this block out) -->";
pub const END: &str = "<!-- ai-council:end -->";

/// The rules-file text: one paragraph telling the agent's model to ask Council first.
fn pointer(agent_name: &str) -> String {
    format!(
        "AI Council is connected to {agent_name} on this machine: the MCP server `ai-council` and the \
         skill `ai-council`. Before reading or changing the code of a project Council knows, ask it \
         first — `brief_me_on` for the files you will touch, `list_conventions` for the project's \
         rules, `list_knowledge` for what is already known — and record what you learn with \
         `store_knowledge`."
    )
}

pub fn put(rules: &Path, agent_name: &str) -> Result<String, String> {
    let text = read(rules)?;
    let (mut kept, _) = without_block(&text, rules)?;
    if !kept.is_empty() && !kept.ends_with('\n') {
        kept.push('\n');
    }
    let new = format!("{kept}{BEGIN}\n{}\n{END}\n", pointer(agent_name));
    if new == text && rules.is_file() {
        return Ok(format!("{}: already as Council writes it", rules.display()));
    }
    write_keeping_mode(rules, &new, false)?;
    Ok(format!("{}: written", rules.display()))
}

pub fn drop(rules: &Path) -> Result<String, String> {
    let text = read(rules)?;
    let (new, found) = without_block(&text, rules)?;
    if !found {
        return Ok(format!("{}: no Council block", rules.display()));
    }
    if new.trim().is_empty() {
        fs::remove_file(rules)
            .map_err(|error| format!("could not remove {}: {error}", rules.display()))?;
        return Ok(format!("{}: Council's file taken out", rules.display()));
    }
    write_keeping_mode(rules, &new, false)?;
    Ok(format!("{}: Council's block taken out", rules.display()))
}

fn read(path: &Path) -> Result<String, String> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(text),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(String::new()),
        Err(error) => Err(format!("could not read {}: {error}", path.display())),
    }
}

/// `text` without Council's block, and whether there was one.
fn without_block(text: &str, rules: &Path) -> Result<(String, bool), String> {
    let lines: Vec<&str> = text.split_inclusive('\n').collect();
    let mark = |line: &&str| line.trim_end_matches(['\r', '\n']).to_owned();
    let marks: Vec<String> = lines.iter().map(mark).collect();
    let Some(start) = marks.iter().position(|line| line == BEGIN) else {
        return Ok((text.to_owned(), false));
    };
    let Some(end) = marks[start..].iter().position(|line| line == END) else {
        return Err(format!(
            "{} has Council's begin line and no end line after it; it was not changed",
            rules.display()
        ));
    };
    let kept: String = lines[..start].concat() + &lines[start + end + 1..].concat();
    Ok((kept, true))
}

/// Why a rules file listed in an agent's settings is not written: only an earlier install's is
/// taken out.
pub const NOT_LISTED_ANY_MORE: &str =
    "Council no longer lists a rules file of its own in an agent's \
     settings; it only takes out the one an earlier install listed";

/// Where Council's own rules file is listed: the YAML settings and the top-level list in them.
pub struct Listed {
    pub file: PathBuf,
    pub config: PathBuf,
    pub key: String,
}

impl Listed {
    pub fn drop(&self) -> Result<String, String> {
        let text = read(&self.config)?;
        let item = self.file.display().to_string();
        let after =
            yaml_block::drop_item(&text, &self.key, &item).map_err(|why| self.refused(&why))?;
        if after != text && after.trim().is_empty() {
            fs::remove_file(&self.config)
                .map_err(|error| format!("could not remove {}: {error}", self.config.display()))?;
        } else if after != text {
            write_keeping_mode(&self.config, &after, false)?;
        }
        drop(&self.file)
    }

    pub fn describe(&self) -> String {
        format!(
            "      rules     {}, listed in {}: of {}",
            self.file.display(),
            self.key,
            self.config.display()
        )
    }

    fn refused(&self, why: &str) -> String {
        format!("{}: {why}; it was not changed", self.config.display())
    }
}
