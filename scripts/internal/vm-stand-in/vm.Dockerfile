# A smoke leg's stand-in developer VM: a clean Ubuntu Server LTS carrying what
# install-council-agent.sh's preflight demands — curl, tar with zstd, python3 (reads the manifest),
# git and sudo (the service user's git identity) — and nothing else: no Node, no npm, no uv, no
# Playwright. Everything the agent uses comes from what the installer takes from Council's origin
# (the runtime archive, or the pieces it builds the runtime from), which is what a leg checks. No
# systemd: vm-systemctl beside this file starts the installed unit through run_unit.py. The operator
# is `ubuntu` with password-less sudo, as on a cloud image, so a leg can run the Enrol VM one-liner
# the way a person does: from an ordinary user, under sudo. Never shipped.
FROM ubuntu:24.04
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl zstd python3 git sudo \
    && rm -rf /var/lib/apt/lists/* \
    && (id ubuntu >/dev/null 2>&1 || useradd -m -s /bin/bash ubuntu) \
    && echo 'ubuntu ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/90-operator \
    && chmod 0440 /etc/sudoers.d/90-operator
