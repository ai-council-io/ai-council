//! `install claude-code mcp --mcp-url <url> [--link <scripts dir>]`: the `ai-council` server at
//! Claude Code's USER scope (every project, configured once), then the `.mcp.json` copies that
//! would shadow it (`shadow.rs`), then the summary of the whole target.
//!
//! - **Through the bridge by default.** Claude Code resolves header templates before it mints its
//!   session id, so an HTTP registration cannot say which session calls (AF-347); a stdio server is
//!   the client's child and is told. The bridge is this program (`mcp-bridge`); when a probe of it
//!   fails (`probe.rs`), or `AI_COUNCIL_MCP_TRANSPORT` is not `stdio`, the HTTP form is registered —
//!   tools work, calls are unattributed, and that is said. A failed probe makes the level `partly`
//!   (`unattributed.rs`), so the session and Council's record of the computer say it too; the
//!   person's own choice of the HTTP form is `ok`.
//! - **The key is baked into the registration**, from the run or from `settings.json`'s `env`: a
//!   `${VAR}` that resolves to empty at run time is the "not authenticated" footgun. With no key the
//!   placeholder is registered and the person is told.
//! - **The CLI first, the file as evidence.** `claude mcp add` is asked when `claude` is on PATH; its
//!   exit code is not believed — measured on 2.1.280, with an unwritable user config it printed
//!   "File modified" and wrote nothing. Only the server read back from the user config counts, and
//!   where it is not there the file is edited directly, in the same shape the CLI writes.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::{json, Value};

use super::{
    claude_home, json_file, probe, program, shadow, unattributed, user_config, Source, AGENT,
};
use crate::agents_here::on_path;
use crate::child;
use crate::env::Env;
use crate::install::{outcome, usage_error};

/// Which session a call belongs to, for the HTTP form: Claude Code expands `${VAR}` per spawned
/// client, and does not nest — one `$` in the value.
const SESSION_HEADER: (&str, &str) = ("X-AI-Council-Session-ID", "${CLAUDE_CODE_SESSION_ID:-}");
/// What kind of run this registration starts (`ai_council_shared.mcp_config.RUN_KIND_HEADER`).
const RUN_KIND_HEADER: (&str, &str) = ("X-AI-Council-Run-Kind", "interactive");
const PLACEHOLDER: &str = "Bearer ${AI_COUNCIL_API_TOKEN}";
const CLI_WAIT: Duration = Duration::from_secs(120);

struct Registration {
    url: String,
    auth: String,
    program: PathBuf,
    bridge: bool,
    /// Why the bridge was wanted and is not used — the probe's words; `None` when it serves, or when
    /// the person chose the HTTP form.
    lost: Option<String>,
    config: PathBuf,
}

pub fn run(env: &Env, args: &[String]) -> i32 {
    let (url, source) = match parse(args) {
        Ok(parsed) => parsed,
        Err(why) => return usage_error(&why),
    };
    let auth = auth(env);
    let program = program(env);
    let lost = if wants_bridge(env) {
        bridge_refusal(&program, &url, &auth)
    } else {
        None
    };
    let wanted = Registration {
        url,
        auth,
        program,
        bridge: wants_bridge(env) && lost.is_none(),
        lost,
        config: user_config(env),
    };
    let landed = register(env, &wanted);
    report(env, &wanted, landed);
    shadow::scan(
        &starts(&source),
        env.home().map(Path::new),
        &wanted.url,
        landed,
    );
    summary(env, &wanted);
    0
}

fn parse(args: &[String]) -> Result<(String, Source), String> {
    match args {
        [flag, url, rest @ ..] if flag == "--mcp-url" => {
            Ok((url.trim().to_owned(), Source::parse(rest)?))
        }
        _ => Err(
            "claude-code mcp takes --mcp-url <the MCP endpoint> [--link <scripts dir>]".to_owned(),
        ),
    }
}

/// `Bearer <key>` from the run, else from `settings.json`'s `env`; the placeholder, said, otherwise.
fn auth(env: &Env) -> String {
    let settings = claude_home(env).join("settings.json");
    let from_settings = json_file::read(&settings).ok().and_then(|doc| {
        doc.get("env")?
            .get("AI_COUNCIL_API_TOKEN")?
            .as_str()
            .map(str::to_owned)
    });
    match env
        .get("AI_COUNCIL_API_TOKEN")
        .map(str::to_owned)
        .or(from_settings)
    {
        Some(token) if !token.is_empty() => format!("Bearer {token}"),
        _ => {
            eprintln!("[warn] no AI_COUNCIL_API_TOKEN available to embed — registering MCP with a");
            eprintln!(
                "       ${{AI_COUNCIL_API_TOKEN}} placeholder; set it in ~/.claude/settings.json"
            );
            eprintln!(
                "       env and restart Claude Code, or re-run with AI_COUNCIL_API_TOKEN=aic_..."
            );
            PLACEHOLDER.to_owned()
        }
    }
}

fn wants_bridge(env: &Env) -> bool {
    env.get("AI_COUNCIL_MCP_TRANSPORT").unwrap_or("stdio") == "stdio"
}

/// Why the bridge cannot serve this machine, said to the person as it is found; `None` when it can.
fn bridge_refusal(program: &Path, url: &str, auth: &str) -> Option<String> {
    if !program.is_file() {
        eprintln!(
            "[warn] no MCP bridge without the hook program (not at {}) —",
            program.display()
        );
        eprintln!("       registering the direct HTTP form.");
        return Some(format!("the hook program is not at {}", program.display()));
    }
    let said = match probe::bridge_answers(program, url, auth) {
        Ok(()) => return None,
        Err(said) if said.is_empty() => "<no output>".to_owned(),
        Err(said) => said,
    };
    eprintln!("[warn] MCP bridge probe failed against {url} — registering the direct HTTP");
    eprintln!("       form instead. Tool calls will work and every one of them will be");
    eprintln!("       recorded UNATTRIBUTED. Probe said: {said}");
    Some(said)
}

/// The server as Claude Code's user config carries it — the shape `claude mcp add` writes.
fn server(wanted: &Registration) -> Value {
    if wanted.bridge {
        return json!({
            "type": "stdio",
            "command": wanted.program.to_string_lossy(),
            "args": ["mcp-bridge"],
            "env": {"AI_COUNCIL_MCP_URL": wanted.url, "AI_COUNCIL_MCP_TOKEN": wanted.auth},
        });
    }
    json!({
        "type": "http",
        "url": wanted.url,
        "headers": {
            "Authorization": wanted.auth,
            SESSION_HEADER.0: SESSION_HEADER.1,
            RUN_KIND_HEADER.0: RUN_KIND_HEADER.1,
        },
    })
}

/// Whether the registration ended up in the user config — by the CLI, or by the direct edit after it.
fn register(env: &Env, wanted: &Registration) -> bool {
    let shown = wanted.config.display();
    if let Some(claude) = on_path("claude", env, std::env::consts::OS) {
        if !cli_add(&claude, wanted) {
            eprintln!("[warn] 'claude mcp add' failed — falling back to a direct {shown} edit.");
        } else if landed(wanted) {
            return true;
        } else {
            eprintln!("[warn] 'claude mcp add' reported success, but {shown} does not carry the");
            eprintln!("       registration — falling back to a direct edit.");
        }
    }
    match edit(wanted) {
        Ok(()) => landed(wanted),
        Err(why) => {
            eprintln!("{why}");
            false
        }
    }
}

/// `claude mcp remove` then `add`, so a rerun replaces the url and the key instead of failing on a
/// duplicate. The name comes BEFORE `-e`: `--env` is variadic, and a name after it is read as one
/// more variable (measured against the CLI).
fn cli_add(claude: &Path, wanted: &Registration) -> bool {
    cli(claude, &["mcp", "remove", "--scope", "user", "ai-council"]);
    let mut args: Vec<String> = ["mcp", "add", "--scope", "user"]
        .map(str::to_owned)
        .to_vec();
    if wanted.bridge {
        args.extend(["ai-council".to_owned(), "-e".to_owned()]);
        args.push(format!("AI_COUNCIL_MCP_URL={}", wanted.url));
        args.extend([
            "-e".to_owned(),
            format!("AI_COUNCIL_MCP_TOKEN={}", wanted.auth),
        ]);
        args.extend([
            "--".to_owned(),
            wanted.program.to_string_lossy().into_owned(),
        ]);
        args.push("mcp-bridge".to_owned());
    } else {
        args.extend(["--transport", "http", "ai-council"].map(str::to_owned));
        args.extend([
            wanted.url.clone(),
            "-H".to_owned(),
            format!("Authorization: {}", wanted.auth),
        ]);
        for (name, value) in [SESSION_HEADER, RUN_KIND_HEADER] {
            args.extend(["-H".to_owned(), format!("{name}: {value}")]);
        }
    }
    cli(claude, &args.iter().map(String::as_str).collect::<Vec<_>>())
}

fn cli(claude: &Path, args: &[&str]) -> bool {
    let mut command = Command::new(claude);
    command
        .args(args)
        .stdin(Stdio::null())
        .stderr(Stdio::null());
    child::output_within(&mut command, CLI_WAIT).is_some_and(|(code, _)| code == 0)
}

/// The registration in the file the client reads — the only evidence that counts.
fn landed(wanted: &Registration) -> bool {
    let Ok(Some(doc)) = json_file::read_existing(&wanted.config) else {
        return false;
    };
    let Some(found) = doc
        .get("mcpServers")
        .and_then(|servers| servers.get("ai-council"))
    else {
        return false;
    };
    if wanted.bridge {
        found["command"].as_str() == Some(wanted.program.to_string_lossy().as_ref())
            && found["args"] == json!(["mcp-bridge"])
    } else {
        found["url"].as_str() == Some(wanted.url.as_str())
    }
}

fn edit(wanted: &Registration) -> Result<(), String> {
    let shown = wanted.config.display().to_string();
    let mut doc =
        json_file::read(&wanted.config).map_err(|why| format!("cannot parse {shown}: {why}"))?;
    let servers = json_file::object_at(&mut doc, "mcpServers", &shown)?;
    servers.insert("ai-council".to_owned(), server(wanted));
    json_file::write(&wanted.config, &doc).map_err(|why| format!("cannot write {shown}: {why}"))
}

fn report(env: &Env, wanted: &Registration, landed: bool) {
    let (url, shown) = (&wanted.url, wanted.config.display().to_string());
    if !landed {
        eprintln!("ERROR: failed to register the ai-council MCP server at user scope: {shown}");
        eprintln!("       does not carry it. Add it manually: claude mcp add --scope user --transport http \\");
        eprintln!("         ai-council {url} -H \"Authorization: Bearer <your aic_ token>\"");
        let why = format!("{shown} does not carry the ai-council server after registering it");
        outcome::record(env, AGENT, "mcp", false, &why);
        return;
    }
    if wanted.bridge {
        println!(
            "[ok] MCP server 'ai-council' registered at USER scope via the session bridge -> {url}"
        );
    } else {
        println!("[ok] MCP server 'ai-council' registered at USER scope -> {url} (UNATTRIBUTED)");
    }
    match &wanted.lost {
        Some(said) => {
            let what = unattributed::sentence(said, url, std::env::consts::OS);
            outcome::record_partly(env, AGENT, "mcp", &what);
        }
        None => outcome::record(env, AGENT, "mcp", true, &shown),
    }
}

/// Where the shadow walk starts: the directory the install runs in — self-update runs it in the
/// session's — and the checkout, for an install from one.
fn starts(source: &Source) -> Vec<PathBuf> {
    let here = std::env::current_dir().ok();
    here.into_iter().chain(source.project()).collect()
}

fn summary(env: &Env, wanted: &Registration) {
    let config = wanted.config.display();
    println!();
    println!("Done. Installed:");
    println!("  - Convention hooks (context, reanalyze, conventions, knowledge, cleanup)");
    println!("  - Telemetry hooks (file reads/edits, session boundaries, prompt stats)");
    println!("  - Slash commands");
    println!(
        "  - Skills ({}/skills — user scope, every project)",
        claude_home(env).display()
    );
    if wanted.bridge {
        println!("  - MCP server 'ai-council' (USER scope — {config}, every project),");
        println!(
            "    reached through the local session bridge so tool calls carry the session id."
        );
        println!(
            "    A session already running keeps sending nothing: the registration is resolved"
        );
        println!("    when a client starts, so this takes effect in the NEXT one.");
        println!("    If the bridge ever breaks, this puts you back on the direct HTTP form");
        println!("    (tools work, calls are recorded unattributed):");
        println!("      run the install command from Profile → API Keys again with");
        println!("      AI_COUNCIL_MCP_TRANSPORT=http set in that shell");
    } else {
        println!("  - MCP server 'ai-council' (USER scope — {config}, every project)");
        println!("    Direct HTTP form: every tool call is recorded UNATTRIBUTED, because an");
        println!("    interactive client cannot fill the session header itself (AF-347).");
    }
}
