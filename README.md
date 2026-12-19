# AI Council

AI Council gives coding agents a memory of your project across sessions. It maps your code and its dependencies,
links your team's decisions and rules to the code they describe, and passes them to your agent when it opens
or edits a relevant file.

[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/ai-council-io/ai-council)](https://github.com/ai-council-io/ai-council/releases/latest)
[![GitHub stars](https://img.shields.io/github/stars/ai-council-io/ai-council)](https://github.com/ai-council-io/ai-council/stargazers)

[Quick start](#quick-start) · [Demo](#see-it) · [Watch the video](https://www.youtube.com/watch?v=hFRh7UagmxE) · [Agent support](#agent-support) · [Documentation](#documentation) · [Discussions](https://github.com/orgs/ai-council-io/discussions) · [Compare editions](#community-and-enterprise)

- **Analysis.** A project is parsed into a graph of its modules, classes, functions and their dependencies,
  with architecture and quality findings. A project comes from a directory or from GitHub.
- **Knowledge and rules for agents.** Decisions, notes and conventions are stored in a knowledge base and
  anchored to the code they describe. An MCP server and hooks for coding agents (Claude Code and others) bring
  the entries and rules that apply to a file into the agent's context when it reads or edits that file.
  Knowledge review checks an entry again when the code under it changes.
- **AI chat and workspace tasks.** A chat about a project, and tasks an agent carries out in an isolated
  workspace and hands back as a branch and a pull request. Both run your own Claude Code CLI on your machine.

## See it

![AI Council on Keycloak. Explore the call graph, open the source code, zoom into a data model diagram and inspect quality metrics.](docs/images/keycloak.gif)

### [Watch AI Council in action on YouTube (12:36)](https://www.youtube.com/watch?v=hFRh7UagmxE)

Follow a real Keycloak issue and see how AI Council brings project history and team decisions into a new Claude Code session.

[![Watch the full demo on YouTube. Your AI quits every session.](docs/images/video.jpg)](https://www.youtube.com/watch?v=hFRh7UagmxE)

## Quick start

Run AI Council on one Linux machine with Docker and Compose v2.24+.

| Hardware | Minimum for a small project | Recommended for larger projects or teams |
| --- | --- | --- |
| CPU | 4 cores | — |
| RAM | 8 GB | 16 GB |
| Free disk space | 30 GB | 50 GB |

Install `python3`, `uv`, Node.js with npm and the Claude Code CLI. Run `claude auth login` as the user
who will install AI Council. The default installation starts host processes for AI chat, workspace tasks
and knowledge review. See [system requirements](docs/setup-guide.md#1-system-requirements) for details.

### Install AI Council in one command

```bash
curl -fsSL https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh | sh
```

The installer pulls prebuilt images. Enter the administrator's email, the projects directory and the address you'll use to open AI Council.
For addresses other than `localhost`, the installer also asks for a preview domain and prints the wildcard DNS record to add.

**First sign-in.** When installation finishes, sign in with the administrator's email and the generated
password printed in the terminal. Then [connect your coding agent](#connect-your-coding-agent).
The installer saves the password as `AI_COUNCIL_SEED_ADMIN_PASSWORD` in `~/ai-council/infrastructure/.env`
and keeps it on subsequent runs.

Follow the [setup guide](docs/setup-guide.md#quick-start-from-one-command-to-an-analysed-project) to analyze your first project.

### Updates and installation options

To run the container stack alone, pass `--no-host-workers` to the installer.

`install.sh` installs the recommended release — the images the registry publishes under the moving `stable`
tag — unpacks the release's files into `~/ai-council` (`--dir DIR` for another place), writes
`infrastructure/.env` with every secret, pulls the images, brings the stack up, starts the host processes that
carry the AI chat, workspace tasks and the knowledge review, and prints the address and the administrator's sign-in.
Running the same command again updates the installation and keeps
`.env`, its secrets and the data. `--tag release-YYYY-MM-DD-HHMM` pins a release instead of the recommended
one, and `--registry` names another registry. If no release has been published yet, `install.sh` stops and says so, naming the way to pin
one.

### Run from a clone or build from source

```bash
git clone https://github.com/ai-council-io/ai-council.git
cd ai-council
scripts/quickstart.sh --registry ghcr.io/ai-council-io/ai-council --tag stable
# or build every image here instead of pulling it:
scripts/quickstart.sh --from-source
```

A clone's first run names the registry and the release; later runs read them back from
`infrastructure/.env`, so `git pull` and `scripts/quickstart.sh` update the installation. `--from-source` is
the developer's road: it builds every image of the stack from this tree and needs no registry.

For the build toolchain, see section 3 of the [setup guide](docs/setup-guide.md).

## Connect your coding agent

Connect your agent on the machine where it runs. This can be the AI Council host or another
computer that can reach it.

1. Sign in, open **Profile → API Keys** and choose **Create Key**. Copy the key, and the command the
   page shows under it.
2. Run that command on the machine with the agent — it is a `curl … /install-hooks.sh | sh` line, with
   a PowerShell version for Windows. The installer detects your agents, sets up the integrations
   each one supports and checks the key.
3. Restart the agent and open your project. See the [setup guide](docs/setup-guide.md#101-installation)
   for configuration details.

### Agent support

**Hooks** run automatically. **File context** delivers relevant knowledge when your agent reads
a file. **MCP** lets the agent query AI Council directly.

The score counts fully supported hook features out of eight. For example, **7/8 + 1 partial**
means seven work in full and one has limitations. File context is included in the score.

| Agent | Hooks | File context | MCP |
| --- | :---: | :---: | :---: |
| <img src="docs/images/agents/claudecode.png" width="20" height="20" alt=""> Claude Code | 8/8 | Yes | Yes |
| <img src="docs/images/agents/codex.png" width="20" height="20" alt=""> Codex CLI | 8/8 | Yes | Yes |
| <img src="docs/images/agents/factory.png" width="20" height="20" alt=""> Factory Droid | 7/8 + 1 partial | Yes | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/githubcopilot-dark.png"><img src="docs/images/agents/githubcopilot.png" width="20" height="20" alt=""></picture> GitHub Copilot CLI | 7/8 + 1 partial | Yes | Yes |
| <img src="docs/images/agents/codebuddy.png" width="20" height="20" alt=""> CodeBuddy Code | 6/8 + 2 partial | Yes | Yes |
| <img src="docs/images/agents/junie.png" width="20" height="20" alt=""> Junie (JetBrains) | 6/8 + 2 partial | Yes | Yes |
| <img src="docs/images/agents/qwen.png" width="20" height="20" alt=""> Qwen Code | 6/8 + 2 partial | Yes | Yes |
| <img src="docs/images/agents/geminicli.png" width="20" height="20" alt=""> Gemini CLI | 5/8 | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/kimi-dark.png"><img src="docs/images/agents/kimi.png" width="20" height="20" alt=""></picture> Kimi Code CLI | 4/8 + 4 partial | Partial | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/grok-dark.png"><img src="docs/images/agents/grok.png" width="20" height="20" alt=""></picture> Grok Build | 4/8 + 1 partial | — | Yes |
| <img src="docs/images/agents/deepseek.png" width="20" height="20" alt=""> DeepSeek Harness | 4/8 | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/pi-dark.png"><img src="docs/images/agents/pi.png" width="20" height="20" alt=""></picture> pi | 4/8 | — | Yes |
| <img src="docs/images/agents/antigravity.png" width="20" height="20" alt=""> Antigravity | 3/8 + 2 partial | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/kilocode-dark.png"><img src="docs/images/agents/kilocode.png" width="20" height="20" alt=""></picture> Kilo Code | 3/8 + 2 partial | — | Yes |
| <img src="docs/images/agents/openclaw.png" width="20" height="20" alt=""> OpenClaw | 3/8 + 2 partial | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/cline-dark.png"><img src="docs/images/agents/cline.png" width="20" height="20" alt=""></picture> Cline | 3/8 + 1 partial | — | Yes |
| <img src="docs/images/agents/crush.png" width="20" height="20" alt=""> Crush | 3/8 + 1 partial | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/goose-dark.png"><img src="docs/images/agents/goose.png" width="20" height="20" alt=""></picture> Goose | 3/8 + 1 partial | — | Yes |
| <img src="docs/images/agents/oh-my-pi.png" width="20" height="20" alt=""> oh-my-pi | 3/8 + 1 partial | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/opencode-dark.png"><img src="docs/images/agents/opencode.png" width="20" height="20" alt=""></picture> opencode | 2/8 + 2 partial | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/hermesagent-dark.png"><img src="docs/images/agents/hermesagent.png" width="20" height="20" alt=""></picture> Hermes Agent | 1/8 | — | Yes |
| <img src="docs/images/agents/amp.png" width="20" height="20" alt=""> Amp | Not verified | — | Yes |
| <img src="docs/images/agents/claude.png" width="20" height="20" alt=""> Claude Desktop | Not verified | Not verified | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/cursor-dark.png"><img src="docs/images/agents/cursor.png" width="20" height="20" alt=""></picture> Cursor | Not verified | — | Yes |
| <img src="docs/images/agents/devin.png" width="20" height="20" alt=""> Devin (Desktop, formerly Windsurf, and CLI) | Not verified | — | Yes |
| <img src="docs/images/agents/kiro.png" width="20" height="20" alt=""> Kiro | Not verified | — | Yes |
| <img src="docs/images/agents/trae.png" width="20" height="20" alt=""> Trae | Not verified | — | — |
| <img src="docs/images/agents/trae.png" width="20" height="20" alt=""> Trae CN | Not verified | — | — |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/githubcopilot-dark.png"><img src="docs/images/agents/githubcopilot.png" width="20" height="20" alt=""></picture> GitHub Copilot in JetBrains IDEs | — | — | Yes |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/agents/githubcopilot-dark.png"><img src="docs/images/agents/githubcopilot.png" width="20" height="20" alt=""></picture> GitHub Copilot in VS Code | — | — | Yes |
| <img src="docs/images/agents/warp.png" width="20" height="20" alt=""> Warp | — | — | Yes |
| <img src="docs/images/agents/zed.jpg" width="20" height="20" alt=""> Zed | — | — | Yes |

**Not verified** means the hooks have yet to be checked in a live session. A dash means
AI Council does not provide that capability through this integration.

The eight features cover project rules, file context, knowledge
checks before work, end-of-turn checklists, documentation reminders, reanalysis of changes,
session activity and automatic updates.

In **Claude Desktop**, the Code tab uses Claude Code hooks. Chat has no hooks. Cowork requires
a separate plugin upload and a local session.

## Community and Enterprise

This repository contains AI Council Community. Enterprise includes everything in Community.

| Capability | Community | Enterprise |
| --- | :---: | :---: |
| **Project sources** — Analyze local directories and GitHub repositories. | ✅ | ✅ |
| **Code graph** — Explore code and its dependencies. | ✅ | ✅ |
| **Knowledge and rules** — Give coding agents project context through hooks and MCP. | ✅ | ✅ |
| **AI chat and workspace tasks** — Ask about your project and run tasks in isolated workspaces. | ✅ | ✅ |
| **GitLab** — Analyse projects from GitLab, including self-hosted GitLab, and push task branches to it. | ❌ | ✅ |
| **Bitbucket** — Analyse projects from Bitbucket Cloud and Bitbucket Data Center. | ❌ | ✅ |
| **Jira** — Read a project's Jira issues and turn them into knowledge. | ❌ | ✅ |
| **Redmine** — Read a project's Redmine issues and turn them into knowledge. | ❌ | ✅ |
| **SonarQube** — Bring SonarQube's findings into a project's quality view. | ❌ | ✅ |
| **Several companies** — Run several companies on one installation, each with its own people, projects and access. | ❌ | ✅ |
| **Custom roles** — Define roles of your own and change what each role may do, beyond the three built-in ones. | ❌ | ✅ |
| **Document sources** — Turn the documents in a Google Drive folder into project knowledge, and re-read them when they change. | ❌ | ✅ |
| **Backups** — Back the graph up every night and prove each week that the backup restores. | ❌ | ✅ |
| **Programs** — See where every program of a project stands: what is in progress, what waits for a decision, and what is stuck. | ❌ | ✅ |

The web interface lists the same features under **Editions** in the user menu. To request a 14-day trial
or learn more, visit [aicouncil.io](https://aicouncil.io/pricing).

## Documentation

| Document | For |
|---|---|
| [User guide](https://aicouncil.io/docs) | using AI Council: first sign-in, projects, analysis, knowledge and review, tickets, the terminal |
| [Setup guide](docs/setup-guide.md) | installing, configuring, upgrading and operating AI Council |
| [Website](https://aicouncil.io/) | product overview |
| [Troubleshooting](docs/troubleshooting.md) | a symptom and its fix |
| [Developer VM](docs/vm-install-guide.md) | preparing a developer's virtual machine to carry out workspace tasks |
| [Workspace agent](docs/council-agent-deploy.md) | deploying the agent that connects a machine to AI Council for workspace tasks |
| [Agent-job worker](docs/agent-job-worker-deploy.md) | deploying the host worker that runs Claude Code for knowledge review and other background jobs |

## Repository layout

| Directory | What it holds |
|---|---|
| `services/` | the backend services; they talk to each other over gRPC |
| `packages/` | shared Python packages, the analysis layers and the generated gRPC stubs |
| `proto/` | the gRPC contracts |
| `ui/` | the web interface (React, TypeScript) |
| `council-hooks/` | the hook program that connects coding agents to AI Council (Rust) |
| `infrastructure/` | Docker Compose files and service configuration |
| `scripts/` | installation, code generation and test scripts |
| `tests/` | unit, integration and end-to-end tests |

## Community and feedback

- [Ask a question](https://github.com/orgs/ai-council-io/discussions/categories/q-a) about setup, project analysis or connecting your coding agent.
- [Share an idea](https://github.com/orgs/ai-council-io/discussions/categories/ideas) for a new feature or an improvement.
- [Report a bug](https://github.com/ai-council-io/ai-council/issues) with steps to reproduce it.

Report security vulnerabilities privately by following [SECURITY.md](SECURITY.md).
For contributions, see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

AI Council is licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE).
