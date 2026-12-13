"""Run-path environment assembly (`build_env`): the agent's env surface layered
onto the universal baseline, scope precedence, and the identity/launcher drop.

(The launch itself is pasta-fronted and covered by the integration drivers; this
locks in the pure env logic, which is parameterized by the agent, plus the
launch-hook wiring with the sandbox stubbed.)
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

from agentbox import net
from agentbox import run as run_mod
from agentbox.agents import AGENTS
from agentbox.config import MountSpec, parse_config
from agentbox.mounts import NO_CONTEXT
from agentbox.run import build_env, ensure_default_mount_sources
from agentbox.sandbox import Bind
from agentbox.store import StoreLaunch

CLAUDE = AGENTS["claude"]
COPILOT = AGENTS["copilot"]


def _cfg(env=None, contexts=None):
    data = {}
    if env is not None:
        data["env"] = env
    if contexts is not None:
        data["contexts"] = contexts
    return parse_config(data)


def test_universal_baseline_is_forwarded():
    host = {"TERM": "xterm", "LC_ALL": "C", "RANDOM_HOST_VAR": "x"}
    env = build_env(CLAUDE, _cfg(), NO_CONTEXT, host)
    assert env["TERM"] == "xterm"
    assert env["LC_ALL"] == "C"
    assert "RANDOM_HOST_VAR" not in env  # only the baseline + agent surface carries


def test_agent_env_surface_is_forwarded():
    # claude reads ANTHROPIC_*/CLAUDE_* (its env_prefixes); a stray var does not.
    host = {"ANTHROPIC_API_KEY": "sk", "CLAUDE_FOO": "1", "OPENAI_KEY": "no"}
    env = build_env(CLAUDE, _cfg(), NO_CONTEXT, host)
    assert env["ANTHROPIC_API_KEY"] == "sk"
    assert env["CLAUDE_FOO"] == "1"
    assert "OPENAI_KEY" not in env


def test_identity_and_launcher_keys_are_dropped():
    # HOME/USER/PATH on the host are never carried in -- the sandbox sets its own.
    host = {"HOME": "/wrong", "USER": "wrong", "PATH": "/wrong/bin", "TERM": "xterm"}
    env = build_env(CLAUDE, _cfg(), NO_CONTEXT, host)
    assert "HOME" not in env and "USER" not in env and "PATH" not in env
    assert env["TERM"] == "xterm"


def test_scope_precedence_context_over_global_over_baseline():
    host = {"H_FWD": "from-host"}
    cfg = _cfg(
        env={"SHARED": "global", "ONLY_GLOBAL": "g", "forward": ["H_FWD"]},
        contexts=[{"name": "c", "when": ["~/p"], "env": {"SHARED": "ctx"}}],
    )
    env = build_env(CLAUDE, cfg, cfg.contexts[0], host)
    assert env["SHARED"] == "ctx"  # context literal wins over global
    assert env["ONLY_GLOBAL"] == "g"
    assert env["H_FWD"] == "from-host"  # a forwarded host var is pulled in


def test_forward_skips_unset_host_var():
    cfg = _cfg(env={"forward": ["MISSING"]})
    env = build_env(CLAUDE, cfg, NO_CONTEXT, {"TERM": "xterm"})
    assert "MISSING" not in env


def test_literal_overrides_forwarded_value():
    host = {"X": "host"}
    cfg = _cfg(env={"X": "literal", "forward": ["X"]})
    env = build_env(CLAUDE, cfg, NO_CONTEXT, host)
    assert env["X"] == "literal"  # the literal wins over the forwarded host value


# --- agent runtime_env (fixed agent-set literals) -----------------------------


def test_agent_runtime_env_is_injected():
    # copilot freezes self-update via a fixed COPILOT_AUTO_UPDATE=false literal.
    env = build_env(COPILOT, _cfg(), NO_CONTEXT, {"TERM": "xterm"})
    assert env["COPILOT_AUTO_UPDATE"] == "false"


def test_no_runtime_env_for_an_agent_without_one():
    env = build_env(CLAUDE, _cfg(), NO_CONTEXT, {"TERM": "xterm"})
    assert "COPILOT_AUTO_UPDATE" not in env


def test_config_env_can_still_override_runtime_env():
    # runtime_env is part of the agent baseline, so an explicit [env] literal wins.
    cfg = _cfg(env={"COPILOT_AUTO_UPDATE": "true"})
    env = build_env(COPILOT, cfg, NO_CONTEXT, {})
    assert env["COPILOT_AUTO_UPDATE"] == "true"


# --- ensure_default_mount_sources ---------------------------------------------


def test_ensure_default_mount_sources_creates_directory_sources(tmp_path):
    home = str(tmp_path)
    ensure_default_mount_sources(COPILOT, home)
    assert os.path.isdir(os.path.join(home, ".copilot"))


def test_ensure_default_mount_sources_seeds_json_file_mounts(tmp_path):
    # claude has a ~/.claude dir and a ~/.claude.json file: the dir is created and
    # the json file is seeded with {} (a 0-byte file would read as corrupt).
    home = str(tmp_path)
    ensure_default_mount_sources(CLAUDE, home)
    assert os.path.isdir(os.path.join(home, ".claude"))
    cfg = os.path.join(home, ".claude.json")
    assert os.path.isfile(cfg)
    assert Path(cfg).read_text().strip() == "{}"


def test_ensure_default_mount_sources_never_clobbers_existing(tmp_path):
    home = str(tmp_path)
    cfg = os.path.join(home, ".claude.json")
    Path(cfg).write_text('{"keep": 1}')
    ensure_default_mount_sources(CLAUDE, home)
    assert Path(cfg).read_text() == '{"keep": 1}'  # existing config left untouched


def test_ensure_default_mount_sources_leaves_a_dangling_symlink_alone(tmp_path):
    # os.path.exists() is False for a broken symlink, but the link entry exists, so
    # seeding it would crash (mkdir over the existing link -> FileExistsError) or
    # write through the dangling link. lexists() treats it as present and skips it.
    home = str(tmp_path)
    link = os.path.join(home, ".claude")
    os.symlink(os.path.join(home, "nonexistent-target"), link)
    agent = SimpleNamespace(default_mounts=(MountSpec(path="~/.claude"),))
    ensure_default_mount_sources(agent, home)  # must not raise
    assert os.path.islink(link)  # left intact
    assert not os.path.exists(link)  # still dangling, not materialized


def test_ensure_default_mount_sources_honors_declared_kind_over_the_name(tmp_path):
    # The file-vs-dir choice comes from MountSpec.seed, not the path: a dotted
    # *directory* default (~/.config.d) is made a dir, while a no-extension *file*
    # default (~/.netrc) is seeded as a file -- both of which the old splitext
    # heuristic would have classified backwards.
    home = str(tmp_path)
    agent = SimpleNamespace(
        default_mounts=(
            MountSpec(path="~/.config.d"),
            MountSpec(path="~/.netrc", seed="machine example\n"),
        )
    )
    ensure_default_mount_sources(agent, home)
    assert os.path.isdir(os.path.join(home, ".config.d"))
    netrc = os.path.join(home, ".netrc")
    assert os.path.isfile(netrc)
    assert Path(netrc).read_text() == "machine example\n"


# --- launch hook wiring -------------------------------------------------------


def _servers_config(directory, port):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".claude.json").write_text(json.dumps(
        {"mcpServers": {"g": {"type": "http", "url": f"http://localhost:{port}/mcp"}}}))


def _launch(tmp_path, monkeypatch, *, cwd, home, config=None):
    """The spec and keyword arguments a stubbed claude launch hands ``sandbox.run``."""
    monkeypatch.setattr(run_mod, "ensure_store", lambda *a, **k: tmp_path / "store")
    monkeypatch.setattr(run_mod, "store_launch", lambda *a, **k: StoreLaunch(
        binds=(), path="/usr/bin", exec_path="/s/claude"))
    captured = {}

    def fake_run(spec, **kwargs):
        captured.update(spec=spec, kwargs=kwargs)
        return 0

    monkeypatch.setattr(run_mod.sandbox, "run", fake_run)
    assert run_mod.run(CLAUDE, config=parse_config(config or {}), cwd=cwd,
                       home=str(home), env={}) == 0
    return captured["spec"], captured["kwargs"]


def _forwarded(tmp_path, monkeypatch, *, cwd, home, config=None, flag="-T"):
    """The *flag* (``-T`` or ``-t``) operands pasta gets for a stubbed claude launch."""
    _, kwargs = _launch(tmp_path, monkeypatch, cwd=cwd, home=home, config=config)
    argv = net.wrap_argv(["X"], gateway="10.0.2.2", ports=kwargs["ports"],
                         publish=kwargs["publish"])
    return [argv[i + 1] for i, tok in enumerate(argv) if tok == flag]


def test_run_publishes_the_matched_context_ports(tmp_path, monkeypatch):
    home, work = tmp_path / "home", tmp_path / "work"
    (work / "site").mkdir(parents=True)
    home.mkdir()
    config = {"contexts": [
        {"name": "site", "when": [str(work / "site")], "publish": [8000, 8001]},
        {"name": "other", "when": [str(work)]},
    ]}
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work / "site"), home=home,
                      config=config, flag="-t") == ["127.0.0.1/8000", "127.0.0.1/8001"]
    # Another context's ports are not published.
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work), home=home,
                      config=config, flag="-t") == ["none"]


def test_run_without_a_context_publishes_nothing(tmp_path, monkeypatch):
    home, work = tmp_path / "home", tmp_path / "work"
    work.mkdir()
    home.mkdir()
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work), home=home,
                      flag="-t") == ["none"]


def test_run_forwards_configured_mcp_port_to_pasta(tmp_path, monkeypatch):
    home, work = tmp_path / "home", tmp_path / "work"
    _servers_config(home, 8080)
    work.mkdir()
    # No --mcp-config: the port comes from the fake home's .claude.json alone.
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work), home=home) == ["8080"]


def test_run_hands_the_hook_the_normalized_cwd(tmp_path, monkeypatch):
    home, work = tmp_path / "home", tmp_path / "work"
    work.mkdir()
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"projects": {str(work): {
        "mcpServers": {"g": {"url": "http://localhost:9000/mcp"}}}}}))
    # A trailing slash on the launch cwd still matches the projects key.
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work) + "/", home=home) == ["9000"]


def test_run_hook_honours_config_env_claude_config_dir(tmp_path, monkeypatch):
    home, alt, work = tmp_path / "home", tmp_path / "alt", tmp_path / "work"
    _servers_config(home, 1111)
    _servers_config(alt, 2222)
    work.mkdir()
    # CLAUDE_CONFIG_DIR set only by config.toml [env] -- the env claude runs with.
    config = {"env": {"CLAUDE_CONFIG_DIR": str(alt)}}
    assert _forwarded(tmp_path, monkeypatch, cwd=str(work), home=home,
                      config=config) == ["2222"]


def _device_binds(tmp_path, monkeypatch, *, cwd, home, config):
    """The ``mode="dev"`` binds of the spec a stubbed claude launch would run."""
    spec, _ = _launch(tmp_path, monkeypatch, cwd=cwd, home=home, config=config)
    return [b for b in spec.binds if b.mode == "dev"]


def test_run_binds_the_matched_context_devices(tmp_path, monkeypatch):
    home, work = tmp_path / "home", tmp_path / "work"
    (work / "lab").mkdir(parents=True)
    home.mkdir()
    config = {"contexts": [
        {"name": "lab", "when": [str(work / "lab")], "devices": ["/dev/kvm"]},
        {"name": "other", "when": [str(work)]},
    ]}
    assert _device_binds(tmp_path, monkeypatch, cwd=str(work / "lab"), home=home,
                         config=config) == [
        Bind("/dev/kvm", "/dev/kvm", mode="dev", optional=True)]
    # Another context's devices are not bound.
    assert _device_binds(tmp_path, monkeypatch, cwd=str(work), home=home,
                         config=config) == []
