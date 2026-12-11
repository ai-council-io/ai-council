"""The agent runtime's recipe lays out the tree the agent runs from, from pinned sources only.

``infrastructure/agent-runtime-recipe/recipe.sh`` is the one recipe for that tree: the
host-runtime archive build runs it in its image, and a developer VM whose Council serves no
archive runs it itself. Here it runs for real, into a scratch root, against stand-ins for the
network and the tools it drives — ``curl`` serves prepared files by name, and the uv, Node,
npm, Claude Code installer and Playwright MCP it gets are scripts that leave the layout the
real ones leave. The pins are the test's own, computed from the files it serves.

What this cannot see: whether the real releases still unpack the way the stand-ins do, and
whether the real chromium starts. The archive build answers those (its offline check stages),
and a VM install answers them on a VM.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest

ROOT = Path(__file__).resolve().parents[3]
RECIPE_DIR = ROOT / "infrastructure" / "agent-runtime-recipe"
RECIPE = RECIPE_DIR / "recipe.sh"
PINS = RECIPE_DIR / "pins.sh"

UV_URL = "https://github.com/astral-sh/uv/releases/download/0.7.22/uv-x86_64-unknown-linux-musl.tar.gz"
JQ_URL = "https://github.com/jqlang/jq/releases/download/jq-1.7.1/jq-linux-amd64"
NODE_URL = "https://nodejs.org/dist/v24.22.2/node-v24.22.2-linux-x64.tar.xz"

_CURL = """#!/bin/sh
dest=""; url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) dest="$2"; shift 2 ;;
        --retry|--retry-delay|--connect-timeout|--max-time) shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url" >> "$STUB_SERVE/requested.log"
name="${url##*/}"
[ -f "$STUB_SERVE/files/$name" ] || exit 22
cp "$STUB_SERVE/files/$name" "$dest"
"""

_UV = """#!/bin/sh
case "$1" in
    --version) echo "uv 0.7.22" ;;
    python)
        d="$UV_PYTHON_INSTALL_DIR/cpython-3.11.13-linux-x86_64-gnu"
        sp="$d/lib/python3.11/site-packages"
        mkdir -p "$sp/pip" "$sp/pip-25.1.dist-info" "$sp/setuptools" "$sp/setuptools-80.9.dist-info" \\
                 "$sp/pkg_resources" "$sp/_distutils_hack" "$d/bin"
        touch "$sp/distutils-precedence.pth" "$sp/README.txt"
        if [ -n "${STUB_PYTHON_EXTRA:-}" ]; then mkdir -p "$sp/$STUB_PYTHON_EXTRA"; fi
        printf '#!/bin/sh\\necho 3.11.13\\n' > "$d/bin/python3"; chmod +x "$d/bin/python3" ;;
    *) exit 2 ;;
esac
"""

# The real installer refuses `[ "$(id -u)" -eq 0 ] && [ -n "$SUDO_USER" ] && [ "$SUDO_USER" != root ]
# && [ -z "$CLAUDE_INSTALL_ALLOW_SUDO" ]`; the uid half is left out because the tests do not run as
# root. The Enrol VM one-liner runs the installer, and so the recipe, under `sudo`.
_CLAUDE_INSTALLER = """#!/bin/bash
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ] && [ -z "${CLAUDE_INSTALL_ALLOW_SUDO:-}" ]; then
    echo "Error: do not run this installer with sudo." >&2
    exit 1
fi
echo "$1" > "$STUB_SERVE/claude-asked"
mkdir -p "$HOME/.local/share/claude/versions" "$HOME/.local/bin"
printf '#!/bin/sh\\necho "2.1.309 (Claude Code)"\\n' > "$HOME/.local/share/claude/versions/2.1.309"
chmod +x "$HOME/.local/share/claude/versions/2.1.309"
ln -sf "$HOME/.local/share/claude/versions/2.1.309" "$HOME/.local/bin/claude"
"""

_NPM = """#!/bin/sh
[ "$1" = ci ] || exit 2
[ -f package-lock.json ] || { echo "no lock in $(pwd)" >&2; exit 1; }
m=node_modules
mkdir -p "$m/.bin" "$m/@openai/codex/bin" "$m/@google/gemini-cli/dist" "$m/@playwright/mcp"
echo '// js' > "$m/@openai/codex/bin/codex.js"
echo '// js' > "$m/@google/gemini-cli/dist/index.js"
cat > "$m/@playwright/mcp/cli.js" <<'EOF'
#!/bin/sh
[ "$1 $2" = "install-browser chromium" ] || exit 2
b="$PLAYWRIGHT_BROWSERS_PATH"
mkdir -p "$b/chromium-1200/chrome-linux64" "$b/chromium_headless_shell-1200"
printf '#!/bin/sh\\necho chrome\\n' > "$b/chromium-1200/chrome-linux64/chrome"
chmod +x "$b/chromium-1200/chrome-linux64/chrome"
EOF
chmod +x "$m/@playwright/mcp/cli.js"
ln -s ../@openai/codex/bin/codex.js "$m/.bin/codex"
ln -s ../@google/gemini-cli/dist/index.js "$m/.bin/gemini"
ln -s ../@playwright/mcp/cli.js "$m/.bin/playwright-mcp"
"""


def _script(text: str) -> tuple[bytes, int]:
    return text.encode(), 0o755


def _tarball(members: dict[str, tuple[bytes, int]], compression: Literal["gz", "xz"]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if compression == "gz" else "w:xz") as tar:
        for name, (data, perm) in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), perm
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _served_name(url: str) -> str:
    return url.rsplit("/", 1)[1]


@dataclass
class World:
    serve: Path
    home: Path
    env: dict[str, str]

    def pin(self, name: str, value: str) -> None:
        pins = Path(self.env["AGENT_RUNTIME_PINS"])
        pins.write_text(re.sub(rf"^{name}=.*$", f"{name}={value}", pins.read_text(), flags=re.M))

    def run(self, root: Path | str, *steps: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(RECIPE), str(root), *steps], capture_output=True, text=True,
                              timeout=120, check=False, env={**self.env, **env})


def _serve_the_releases(files: Path) -> None:
    files.joinpath(_served_name(UV_URL)).write_bytes(
        _tarball({"uv-x86_64-unknown-linux-musl/uv": _script(_UV)}, "gz"))
    files.joinpath(_served_name(JQ_URL)).write_text('#!/bin/sh\necho jq-1.7.1\n')
    node = "node-v24.22.2-linux-x64"
    files.joinpath(_served_name(NODE_URL)).write_bytes(_tarball({
        f"{node}/bin/node": _script('#!/bin/sh\necho v24.22.2\n'),
        f"{node}/bin/npm": _script(_NPM),
        f"{node}/bin/npx": _script('#!/bin/sh\nexit 1\n'),
        f"{node}/bin/corepack": _script('#!/bin/sh\nexit 1\n'),
        f"{node}/lib/node_modules/npm/package.json": (b"{}", 0o644),
        f"{node}/lib/node_modules/corepack/package.json": (b"{}", 0o644),
    }, "xz"))
    files.joinpath("install.sh").write_text(_CLAUDE_INSTALLER)


@pytest.fixture
def world(tmp_path: Path) -> World:
    serve = tmp_path / "serve"
    files = serve / "files"
    files.mkdir(parents=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "curl").write_text(_CURL)
    (stubs / "curl").chmod(0o755)
    _serve_the_releases(files)

    pins = PINS.read_text()
    for name, url in (("UV_SHA256", UV_URL), ("JQ_SHA256", JQ_URL), ("NODE_SHA256", NODE_URL)):
        digest = hashlib.sha256(files.joinpath(_served_name(url)).read_bytes()).hexdigest()
        pins = re.sub(rf"^{name}=.*$", f"{name}={digest}", pins, flags=re.M)
    (tmp_path / "pins.sh").write_text(pins)

    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "claude").write_text("the operator's own Claude Code\n")
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "HOME": str(home),
        "STUB_SERVE": str(serve),
        "AGENT_RUNTIME_PINS": str(tmp_path / "pins.sh"),
    }
    return World(serve=serve, home=home, env=env)


def _steps() -> list[str]:
    out = subprocess.run(["bash", str(RECIPE), "--steps"], capture_output=True, text=True, check=True).stdout
    return out.split()


# --- the whole tree ---------------------------------------------------------------------------

def test_the_recipe_lays_out_the_whole_runtime(world: World, tmp_path: Path) -> None:
    root = tmp_path / "opt" / "ai-council"

    result = world.run(root, *_steps())

    assert result.returncode == 0, result.stderr
    for name in ("uv", "claude", "jq", "codex", "gemini", "playwright-mcp", "chromium"):
        path = root / "bin" / name
        assert path.is_file() and path.stat().st_mode & stat.S_IXOTH, name
    assert (root / "claude-version.txt").read_text().strip() == "2.1.309 (Claude Code)"
    assert (root / "node" / "bin" / "node").is_file()
    # Each fetched binary is run once where it lands, so a broken download stops the build there.
    for answer in ("uv 0.7.22", "3.11.13", "2.1.309 (Claude Code)", "jq-1.7.1", "v24.22.2"):
        assert answer in result.stdout.splitlines(), answer
    lock = RECIPE_DIR / "tools" / "package-lock.json"
    assert (root / "tools" / "package-lock.json").read_bytes() == lock.read_bytes()
    assert list((root / "ms-playwright").iterdir()) == [root / "ms-playwright" / "chromium-1200"]
    site = next(root.glob("python/cpython-*/lib/python3.11/site-packages"))
    assert sorted(p.name for p in site.iterdir()) == ["README.txt"]


def test_nothing_that_fetches_packages_is_left_in_the_tree(world: World, tmp_path: Path) -> None:
    root = tmp_path / "rt"

    result = world.run(root, *_steps())

    assert result.returncode == 0, result.stderr
    for gone in ("node/bin/npm", "node/bin/npx", "node/bin/corepack",
                 "node/lib/node_modules/npm", "node/lib/node_modules/corepack"):
        assert not (root / gone).exists(), gone


def test_every_step_is_listed_and_every_listed_step_exists() -> None:
    defined = re.findall(r"^step_([a-z_]+)\(\)", RECIPE.read_text(), re.M)
    assert _steps() == defined


# --- what it fetches ---------------------------------------------------------------------------

def test_every_pinned_download_carries_its_published_checksum() -> None:
    pins = PINS.read_text()
    for name in ("UV", "JQ", "NODE"):
        assert re.search(rf"^{name}_VERSION=\S+$", pins, re.M), name
        assert re.search(rf"^{name}_SHA256=[0-9a-f]{{64}}$", pins, re.M), name


def test_every_download_retries_and_caps_its_connect_time() -> None:
    """2026-07-21 the claude.ai installer's curl hung 134 s on a SYN blackhole and aborted a
    release with no retry. Every download goes through one function; it retries on its own and
    gives up on a connection fast, so a blip becomes a retry instead of a dead build."""
    text = RECIPE.read_text()
    body = re.search(r"^download\(\) \{\n(.*?)^\}", text, re.M | re.S)
    assert body, "the recipe has no download() — this gate is blind"
    assert "--retry " in body.group(1) and "--connect-timeout" in body.group(1)
    # A `declare -A` line is the table of programs each step needs, which names curl, never runs it.
    calls = [line for line in text.splitlines() if re.search(r"\bcurl\b", line)
             and not line.lstrip().startswith(("#", "declare -A "))]
    assert len(calls) == 1, f"a download outside download(): {calls}"


def test_a_download_that_does_not_match_its_pin_is_refused(world: World, tmp_path: Path) -> None:
    root = tmp_path / "rt"
    world.pin("JQ_SHA256", "0" * 64)

    result = world.run(root, "jq")

    assert result.returncode != 0
    assert JQ_URL in result.stderr and "sha256" in result.stderr
    assert not (root / "bin" / "jq").exists()


def test_a_download_that_fails_names_its_address(world: World, tmp_path: Path) -> None:
    (world.serve / "files" / _served_name(NODE_URL)).unlink()

    result = world.run(tmp_path / "rt", "node")

    assert result.returncode != 0
    assert f"could not download {NODE_URL}" in result.stderr


def test_the_tools_are_exactly_what_the_lock_names() -> None:
    lock = json.loads((RECIPE_DIR / "tools" / "package-lock.json").read_text())
    pins = json.loads((RECIPE_DIR / "tools" / "package.json").read_text())["dependencies"]
    assert set(pins) == {"@playwright/mcp", "@openai/codex", "@google/gemini-cli"}
    for name, version in pins.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"{name} is not pinned exactly: {version}"
        assert lock["packages"][f"node_modules/{name}"]["version"] == version, name
    assert lock["packages"][""]["dependencies"] == pins


# --- claude, the interpreter, the order ---------------------------------------------------------

def test_the_claude_installer_leaves_the_operators_home_alone(world: World, tmp_path: Path) -> None:
    before = sorted(p.relative_to(world.home) for p in world.home.rglob("*"))

    result = world.run(tmp_path / "rt", "claude", CLAUDE_CODE_VERSION="2.1.309")

    assert result.returncode == 0, result.stderr
    assert sorted(p.relative_to(world.home) for p in world.home.rglob("*")) == before
    assert (world.home / ".local" / "bin" / "claude").read_text() == "the operator's own Claude Code\n"
    assert (world.serve / "claude-asked").read_text().strip() == "2.1.309"


def test_claude_installs_when_the_recipe_runs_under_sudo(world: World, tmp_path: Path) -> None:
    """The Enrol VM one-liner is `sudo bash -c …`: on a real VM the recipe always runs with
    SUDO_USER set, and claude.ai's installer refuses that unless told it is deliberate. The recipe
    installs into a scratch HOME of its own, so the refusal protects nothing here (2026-12-01, a
    clean multipass VM: every network build stopped at step claude)."""
    result = world.run(tmp_path / "rt", "claude", SUDO_USER="ubuntu")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "rt" / "bin" / "claude").exists()


def test_claude_code_defaults_to_the_pinned_channel(world: World, tmp_path: Path) -> None:
    result = world.run(tmp_path / "rt", "claude")

    assert result.returncode == 0, result.stderr
    assert (world.serve / "claude-asked").read_text().strip() == "stable"


def test_the_base_interpreter_ships_no_build_tooling(world: World, tmp_path: Path) -> None:
    root = tmp_path / "rt"

    result = world.run(root, "uv", "python")

    assert result.returncode == 0, result.stderr
    site = next(root.glob("python/cpython-*/lib/python3.11/site-packages"))
    assert sorted(p.name for p in site.iterdir()) == ["README.txt"]


def test_anything_else_left_in_the_base_interpreter_stops_the_build(world: World, tmp_path: Path) -> None:
    result = world.run(tmp_path / "rt", "uv", "python", STUB_PYTHON_EXTRA="wheel")

    assert result.returncode != 0
    assert "the base interpreter still ships: wheel" in result.stderr


def test_a_step_run_before_what_it_needs_names_the_missing_step(world: World, tmp_path: Path) -> None:
    result = world.run(tmp_path / "rt", "tools")

    assert result.returncode != 0
    assert "run step node first" in result.stderr


def test_the_recipe_names_what_each_step_needs_from_the_machine() -> None:
    """A caller that can install packages asks first: the Node release is an .xz tarball, and a
    clean Ubuntu container carries no xz."""
    def tools(*steps: str) -> list[str]:
        out = subprocess.run(["bash", str(RECIPE), "--host-tools", *steps], capture_output=True, text=True,
                             timeout=30, check=True)
        return out.stdout.splitlines()

    assert "xz xz-utils" in tools("node")
    assert "curl curl" in tools("uv")
    assert tools("launchers", "seal") == []
    assert len(tools(*_steps())) == len(set(tools(*_steps()))), "each tool is named once"


def _path_without(tmp_path: Path, *missing: str) -> str:
    """The machine's own programs, every one but <missing>."""
    bindir = tmp_path / "machine-bin"
    bindir.mkdir()
    for directory in ("/usr/local/bin", "/usr/bin", "/bin"):
        for program in Path(directory).iterdir():
            if program.name not in missing and not (bindir / program.name).exists():
                (bindir / program.name).symlink_to(program)
    return str(bindir)


def test_a_machine_without_xz_is_refused_before_anything_is_fetched(world: World, tmp_path: Path) -> None:
    """Seen live on a clean ubuntu:24.04: tar could not exec xz after Node was downloaded, and the
    VM's log blamed an unreachable address."""
    stubs = world.env["PATH"].split(":", 1)[0]
    result = world.run(tmp_path / "rt", "uv", "node", PATH=f"{stubs}:{_path_without(tmp_path, 'xz')}")

    assert result.returncode != 0
    assert "step node needs xz" in result.stderr and "xz-utils" in result.stderr, result.stderr
    assert not (world.serve / "requested.log").exists(), "the check comes before the first download"


@pytest.mark.parametrize(("args", "said"), [
    (["/abs/root", "bogus"], "unknown step 'bogus'"),
    (["relative/root", "uv"], "must be an absolute path"),
    (["/abs/root"], "usage:"),
])
def test_a_call_it_cannot_follow_is_refused_before_anything_runs(
        world: World, args: list[str], said: str) -> None:
    result = subprocess.run(["bash", str(RECIPE), *args], capture_output=True, text=True, timeout=30,
                            check=False, env=world.env)

    assert result.returncode != 0
    assert said in result.stderr
    assert not (world.serve / "requested.log").exists()


# --- the launchers ------------------------------------------------------------------------------

def _fake_tree(tmp: Path, chromium_dirs: int = 1) -> Path:
    root = tmp / "opt"
    bin_ = root / "tools" / "node_modules" / ".bin"
    bin_.mkdir(parents=True)
    for name, target in {"codex": "@openai/codex/bin/codex.js", "gemini": "@google/gemini-cli/dist/index.js",
                         "playwright-mcp": "@playwright/mcp/cli.js"}.items():
        js = root / "tools" / "node_modules" / target
        js.parent.mkdir(parents=True, exist_ok=True)
        js.write_text("// js\n")
        (bin_ / name).symlink_to(os.path.relpath(js, bin_))
    (root / "node" / "bin").mkdir(parents=True)
    node = root / "node" / "bin" / "node"
    node.write_text('#!/bin/sh\necho "node $*"\n')
    node.chmod(0o755)
    for i in range(chromium_dirs):
        chrome = root / "ms-playwright" / f"chromium-12{i}6" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text('#!/bin/sh\necho "chrome LD=$LD_LIBRARY_PATH $*"\n')
        chrome.chmod(0o755)
    (root / "bin").mkdir()
    return root


def _write_launchers(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", str(RECIPE_DIR / "write_launchers.sh"), str(root)],
                          capture_output=True, text=True, timeout=30, check=False)


def test_the_launchers_run_the_shipped_node_and_give_the_libraries_to_chromium_only(tmp_path: Path) -> None:
    root = _fake_tree(tmp_path)

    result = _write_launchers(root)

    assert result.returncode == 0, result.stderr
    for name in ("codex", "gemini", "playwright-mcp"):
        launcher = root / "bin" / name
        assert launcher.stat().st_mode & stat.S_IXOTH
        text = launcher.read_text()
        assert "/usr/bin/env" not in text and "LD_LIBRARY_PATH" not in text, name
        out = subprocess.run([str(launcher), "--version"], capture_output=True, text=True, check=True).stdout
        assert out.startswith("node ") and out.rstrip().endswith("--version"), out
    assert "PLAYWRIGHT_BROWSERS_PATH" in (root / "bin" / "playwright-mcp").read_text()
    out = subprocess.run([str(root / "bin" / "chromium"), "--headless"], capture_output=True, text=True,
                         check=True).stdout
    assert f"LD={root}/browser-libs" in out and out.rstrip().endswith("--headless")


def test_the_launcher_refuses_to_guess_between_two_chromium_revisions(tmp_path: Path) -> None:
    result = _write_launchers(_fake_tree(tmp_path, chromium_dirs=2))

    assert result.returncode != 0
    assert "chromium" in result.stderr
