"""Start a service from its installed systemd unit the way systemd would — inside a container with none.

    run_unit.py <unit-file>                  become the unit's user and exec its ExecStart
    run_unit.py <unit-file> -- CMD [ARG...]  the same identity and environment, CMD instead
    run_unit.py --print <unit-file>          print what would be run, as JSON, and run nothing

Used by the smoke legs that install the agent into a container standing in for a host or a developer
VM: the installer writes the unit into /etc/systemd/system, and no systemd runs there. Reading the
INSTALLED unit, not a copy of its lines, is the point: what a leg judges about the running agent
stands on the unit's User and on that user's groups.

What it does, in systemd's order:

1. every `EnvironmentFile=` is read as the caller (root, as systemd reads it) — a missing one stops
   the start unless written `-<path>`;
2. `Environment=` lines go on top of those files;
3. every `ExecStartPre=+<command>` runs first, as root ("+" — full privileges, what the VM unit's boot
   guard asks for); a failing one stops the start, as in systemd. One without "+" is refused by name;
4. the process becomes `User=` / `Group=` with the user's supplementary groups from the user database
   (`initgroups`, what systemd does for `User=`), changes to `WorkingDirectory=` and execs `ExecStart=`.

## What it is not

Not a service manager. `Restart=`, the sandbox directives (`ProtectSystem=`, `PrivateTmp=`,
`NoNewPrivileges=`, …), start limits and timeouts are read and ignored: the leg runs one task for
minutes, and nothing it judges depends on them. A directive outside that list and outside the ones
applied above is REFUSED by name — one that changes how the process starts (capabilities, another
user) must not be dropped silently.
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

#: Read and deliberately not applied — see "What it is not".
_IGNORED = frozenset({
    "Description", "After", "Before", "Wants", "Requires", "WantedBy", "StartLimitIntervalSec",
    "StartLimitBurst", "Documentation", "Type", "Restart", "RestartSec", "RestartPreventExitStatus",
    "TimeoutStopSec", "TimeoutStartSec", "NoNewPrivileges", "ProtectSystem", "ProtectHome",
    "PrivateTmp", "ReadWritePaths", "ReadOnlyPaths", "KillMode", "LimitNOFILE",
    "ProtectKernelTunables", "ProtectKernelModules", "ProtectControlGroups", "RestrictSUIDSGID",
    "RestrictNamespaces", "LockPersonality", "StandardOutput", "StandardError",
})
_APPLIED = frozenset({
    "User", "Group", "WorkingDirectory", "EnvironmentFile", "Environment", "ExecStart", "ExecStartPre",
})


@dataclass
class Plan:
    user: str = ""
    group: str = ""
    working_directory: str = ""
    environment_files: list[str] = field(default_factory=list)
    optional_files: list[str] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    argv: list[str] = field(default_factory=list)
    #: ExecStartPre=+ commands, run as root before the service.
    pre: list[list[str]] = field(default_factory=list)


def _apply(plan: Plan, key: str, value: str) -> None:
    """One applied directive into the plan."""
    if key == "Environment":
        for assignment in shlex.split(value):
            name, _, val = assignment.partition("=")
            plan.environment[name] = val
    elif key == "EnvironmentFile":
        (plan.optional_files if value.startswith("-") else plan.environment_files).append(value.lstrip("-"))
    elif key == "ExecStart":
        plan.argv = shlex.split(value)
    elif key == "ExecStartPre":
        if not value.startswith("+"):
            raise SystemExit(f"run_unit: ExecStartPre={value} runs as the unit's user and is not emulated")
        plan.pre.append(shlex.split(value[1:]))
    elif key == "User":
        plan.user = value
    elif key == "Group":
        plan.group = value
    else:
        plan.working_directory = value


def read_unit(text: str) -> Plan:
    plan = Plan()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, _, value = line.partition("=")
        if key in _IGNORED:
            continue
        if key not in _APPLIED:
            raise SystemExit(f"run_unit: {key}= changes how the service starts and is not emulated")
        _apply(plan, key, value)
    if not plan.argv:
        raise SystemExit("run_unit: the unit has no ExecStart=")
    return plan


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines as systemd reads them: comments `#`/`;`, one pair of outer quotes removed."""
    env: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":  # noqa: PLR2004
            value = value[1:-1]
        env[key.strip()] = value
    return env


#: What systemd gives every service before its own files and lines (systemd.exec, "Environment
#: Variables in Spawned Processes"); HOME, USER, LOGNAME and SHELL come from the account of User=.
_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def environment_of(plan: Plan) -> dict[str, str]:
    env: dict[str, str] = {"PATH": _DEFAULT_PATH}
    if plan.user:
        try:
            account = pwd.getpwnam(plan.user)
            env.update(HOME=account.pw_dir, USER=plan.user, LOGNAME=plan.user, SHELL=account.pw_shell)
        except KeyError:
            pass  # refused by _become, which names the user
    for name in plan.environment_files:
        path = Path(name)
        if not path.is_file():
            raise SystemExit(f"run_unit: EnvironmentFile {name} is missing — systemd would not start this")
        env.update(read_env_file(path))
    for name in plan.optional_files:
        if Path(name).is_file():
            env.update(read_env_file(Path(name)))
    env.update(plan.environment)
    return env


def _become(plan: Plan) -> None:
    if not plan.user:
        return
    try:
        account = pwd.getpwnam(plan.user)
    except KeyError:
        raise SystemExit(f"run_unit: User={plan.user} does not exist") from None
    gid = account.pw_gid
    if plan.group:
        import grp  # noqa: PLC0415 — only a unit with Group= needs the group database

        gid = grp.getgrnam(plan.group).gr_gid
    try:
        os.initgroups(plan.user, gid)
        os.setgid(gid)
        os.setuid(account.pw_uid)
    except PermissionError:
        raise SystemExit(f"run_unit: cannot become User={plan.user} without root") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--print", action="store_true", dest="print_only")
    parser.add_argument("unit", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    plan = read_unit(args.unit.read_text(encoding="utf-8"))
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if command:
        plan.argv = command
    if args.print_only:
        try:
            after: dict[str, str] | None = environment_of(plan)
        except SystemExit:
            after = None
        print(json.dumps({**asdict(plan), "environment_after_files": after}))
        return
    env = environment_of(plan)
    for pre in plan.pre:
        if subprocess.run(pre, env=env, check=False).returncode != 0:
            raise SystemExit(f"run_unit: ExecStartPre=+{shlex.join(pre)} failed — systemd would not start this")
    _become(plan)
    if plan.working_directory:
        os.chdir(plan.working_directory)
    sys.stdout.flush()
    os.execvpe(plan.argv[0], plan.argv, env)


if __name__ == "__main__":
    main()
