# AI Council

AI Council reads the code of your projects, turns it into a graph, keeps the team's knowledge and rules on
top of that graph, and delivers them to a coding agent at the moment the agent works on the file they are
about.

- **Analysis.** A project is parsed into a graph of its modules, classes, functions and their dependencies,
  with architecture and quality findings. A project comes from a directory or from GitHub.
- **Knowledge and rules for agents.** Decisions, notes and conventions are stored in a knowledge base and
  anchored to the code they describe. An MCP server and hooks for coding agents (Claude Code and others) bring
  the entries and rules that apply to a file into the agent's context when it reads or edits that file.
  Knowledge review checks an entry again when the code under it changes.
- **AI chat and workspace tasks.** A chat about a project, and tasks an agent carries out in an isolated
  workspace and hands back as a branch and a pull request. Both run your own Claude Code CLI on your machine.

## See it

[The site](https://aicouncil.io/) · [User guide](https://aicouncil.io/docs) · [One video about Council](https://www.youtube.com/watch?v=hFRh7UagmxE)

[![Council in one video: the agent forgets everything between sessions, and Council gives it the project's memory](docs/images/video.jpg)](https://www.youtube.com/watch?v=hFRh7UagmxE)

![The Knowledge screen: entries tagged and anchored to the code they describe](docs/images/knowledge.png)

## Quick start

AI Council runs as a stack of containers on one Linux machine with Docker (Compose v2.24+). The images of
every release are published with it, so nothing has to be built.

Beside Docker the install needs `python3`, `uv` and the Claude Code CLI signed in as the user who installs
(`claude auth login`): it starts the host processes behind AI chat, workspace tasks and the knowledge review.
Without any of them it stops before deploying and names what is missing; `--no-host-workers` installs the stack
alone.

**From the published images** — one command, nothing to clone and no flag to fill in:

```bash
curl -fsSL https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh | sh
```

`install.sh` installs the recommended release — the images the registry publishes under the moving `stable`
tag — unpacks the release's files into `~/ai-council` (`--dir DIR` for another place), writes
`infrastructure/.env` with every secret, pulls the images, brings the stack up, starts the host processes that
carry the AI chat, workspace tasks and the knowledge review, and prints the address and the administrator's
sign-in. The first run asks for the administrator's e-mail, the projects directory and the address browsers
open AI Council on. Running the same command again updates the installation and keeps `.env`, its secrets and
the data. `--tag release-YYYY-MM-DD-HHMM` pins a release instead of the recommended one, and `--registry` names
another registry. If no release has been published yet, `install.sh` stops and says so, naming the way to pin
one.

The first run prints the administrator's sign-in when it finishes — the e-mail it asked for and a
password it generated:

```
Administrator: admin@ai-council.local / <the generated password>
```

Sign in with them, then create an API key for your coding agent — *Connect your coding agent* below. The
same password is `AI_COUNCIL_SEED_ADMIN_PASSWORD` in `~/ai-council/infrastructure/.env`, and a later run
keeps it.

**From a clone of this repository** — the same stack, from this tree:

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

Building the images from a clone also needs the toolchain of §3. The
[Quick start](docs/setup-guide.md#quick-start-from-one-command-to-an-analysed-project) section of the setup
guide takes you from either command to an analysed project, GitHub and the AI chat. Hardware requirements are
in [§1 of the setup guide](docs/setup-guide.md#1-system-requirements).

## Connect your coding agent

Installing AI Council does not touch your coding agents. Its rules and knowledge reach them through
hooks and an MCP server installed on the machine where the agent runs — this machine, or another one
that can reach AI Council.

1. Sign in, open **Profile → API Keys** and choose **Create Key**. Copy the key, and the command the
   page shows under it.
2. Run that command on the machine with the agent — it is a `curl … /install-hooks.sh | sh` line, with
   a PowerShell twin for Windows. It installs AI Council's hooks and MCP server for the agents it finds
   — Claude Code, Codex, Gemini CLI, opencode, Cursor and others — and checks the key at once.
3. Restart the agent. Its next session starts with AI Council's rules, and the knowledge anchored to a
   file arrives when the agent reads it.

[§10 of the setup guide](docs/setup-guide.md) lists every agent and what each one gets.

## Documentation

| Document | For |
|---|---|
| [User guide](https://aicouncil.io/docs) | using AI Council: first sign-in, projects, analysis, knowledge and review, tickets, the terminal |
| [Setup guide](docs/setup-guide.md) | installing, configuring, upgrading and operating AI Council |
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

## Community and Enterprise

This repository is AI Council Community: everything described above, for one developer or a team.
AI Council Enterprise is a separate build of the same product for a company. It adds:

- **GitLab** — Analyse projects from GitLab, including self-hosted GitLab, and push task branches to it.
- **Bitbucket** — Analyse projects from Bitbucket Cloud and Bitbucket Data Center.
- **Jira** — Read a project's Jira issues and turn them into knowledge.
- **Redmine** — Read a project's Redmine issues and turn them into knowledge.
- **SonarQube** — Bring SonarQube's findings into a project's quality view.
- **Several companies** — Run several companies on one installation, each with its own people, projects and access.
- **Custom roles** — Define roles of your own and change what each role may do, beyond the three built-in ones.
- **Document sources** — Turn the documents in a Google Drive folder into project knowledge, and re-read them when they change.
- **Backups** — Back the graph up every night and prove each week that the backup restores.
- **Programs** — See where every program of a project stands: what is in progress, what waits for a decision, and what is stuck.

The web interface lists the same features under **Editions** in the user menu. To request a 14-day trial
or learn more, visit [aicouncil.io](https://aicouncil.io/pricing).

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). To report a security vulnerability,
follow [SECURITY.md](SECURITY.md) and do not open a public issue.

## License

AI Council is licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE).
