# Contributing to AI Council

Thank you for helping. Bug reports, ideas and pull requests are all welcome. Please read this page before you
open a pull request: two things here differ from most repositories.

## How a change reaches this repository

This repository is published once per release: each release arrives as a single commit. A pull request is
therefore not merged here as it is. When a pull request is accepted, the maintainers apply the change, it
passes the same checks as every other change, and it appears in this repository with the next release. The
release commit credits you with a `Co-authored-by:` line, and the pull request is closed with a link to that
commit.

For a large change, open an issue first and describe what you want to change and why, so that the approach
can be agreed before you spend time on it.

## Sign off every commit (DCO)

AI Council takes contributions under the [Developer Certificate of Origin](https://developercertificate.org/)
(DCO), not a contributor licence agreement. By signing off a commit you certify that you wrote the change, or
otherwise have the right to submit it under the project's licence.

Sign off with `git commit -s`. It adds a line with your name and e-mail address to the commit message:

```
Signed-off-by: Jane Doe <jane@example.com>
```

Every commit of a pull request needs this line, and the name must be your real name. To sign off commits you
have already made, run `git rebase --signoff <base>` and force-push the branch.

Contributions are licensed under the [Apache License, Version 2.0](LICENSE), the licence of this repository
(section 5 of the licence).

## Language

Everything in this repository is written in English: code, comments, log and error messages, documentation,
commit messages, issues and pull requests.

## Development setup and checks

The [setup guide](docs/setup-guide.md) (§2 and §3) installs the tools and the Python dependencies. In short:

```bash
uv sync --frozen --all-packages     # Python dependencies of every package in the workspace
bash scripts/gen-proto.sh           # gRPC stubs from proto/
```

Before you open a pull request, run the checks for what you changed:

```bash
uv run ruff check <files>           # lint
bash scripts/typecheck.sh           # type check (pyright) of the whole repository
uv run pytest <tests>               # the tests that cover your change
bash scripts/run-tests.sh unit      # the whole unit suite
```

For the web interface, in `ui/`: `npx pnpm install`, then `npx pnpm lint`, `npx pnpm test` and
`npx pnpm build`. For the hook program, in `council-hooks/`: `cargo test`.

A change in behaviour comes with a test that fails without the change.
