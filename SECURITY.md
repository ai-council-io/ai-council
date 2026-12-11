# Security policy

## Reporting a vulnerability

Please do not report a security vulnerability in a public issue, a pull request or a discussion.

Report it privately through GitHub: open the **Security** tab of this repository and click
**Report a vulnerability**. Only the maintainers of the repository can read the report.

A useful report says:

- the release of AI Council (the `--tag` it was installed with) and how it is deployed;
- the component involved — a service, the web interface, the hook program, an install script;
- the steps that reproduce the problem, and what an attacker gains: what they can read, change or run,
  and what access they need first;
- whether the problem is already known to anyone else.

## How a fix is published

This repository is updated once per release, so a fix for a reported vulnerability is published as part of a
release. Install that release to receive it (`scripts/quickstart.sh --tag <release>`).

## Scope

The policy covers the code in this repository and the images built from it. A vulnerability in a dependency
is welcome too when AI Council's use of it makes it exploitable; otherwise, report it to the dependency's own
project.
