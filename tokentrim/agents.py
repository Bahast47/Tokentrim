"""`tokentrim setup`: register TokenTrim's MCP server in the coding agents found on this machine.

pip cannot run code at install time, so this is the one step to run after `pip install`.
Safe to run again: agents that already have a `tokentrim` server are left alone.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

NAME = "tokentrim"


def server_command() -> list:
    """Absolute command for `tokentrim mcp-server`. Agents often start servers with a different PATH
    than your terminal (OpenCode on Windows could not find `tokentrim`), so never rely on PATH."""
    exe = shutil.which("tokentrim")
    if exe:
        return [os.path.abspath(exe), "mcp-server"]
    return [sys.executable, "-m", "tokentrim", "mcp-server"]


# --- Claude Code -----------------------------------------------------------------------------

def setup_claude(command: list, dry_run: bool = False, run=subprocess.run, which=shutil.which) -> str:
    claude = which("claude")
    if not claude:
        return "Claude Code: not found (no `claude` command), skipped"
    got = run([claude, "mcp", "get", NAME], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if got.returncode == 0:
        return "Claude Code: already registered, left unchanged"
    if dry_run:
        return "Claude Code: would run: claude mcp add -s user tokentrim -- " + " ".join(command)
    res = run([claude, "mcp", "add", "-s", "user", NAME, "--", *command],
              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode:
        out = (res.stdout or b"").decode("utf-8", "replace").strip()
        return f"Claude Code: FAILED (claude mcp add exited {res.returncode}): {out}"
    return "Claude Code: registered (user scope). Restart Claude Code to see it in /mcp"


# --- OpenCode --------------------------------------------------------------------------------

def opencode_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "opencode")


def add_to_opencode_config(cfg: dict, command: list) -> bool:
    """Add the server to a parsed opencode.json. Returns False if one named tokentrim already exists.
    Supports both layouts: {"mcp": {"servers": {...}}} and the older {"mcp": {<name>: {...}}}."""
    mcp = cfg.setdefault("mcp", {})
    if not isinstance(mcp, dict):
        raise ValueError('"mcp" in opencode.json is not an object')
    if "servers" in mcp or not mcp:
        servers = mcp.setdefault("servers", {})
        entry = {"type": "local", "command": command, "protocol": "legacy"}
    else:  # older layout: servers directly under "mcp"
        servers = mcp
        entry = {"type": "local", "command": command, "enabled": True}
    if NAME in servers:
        return False
    servers[NAME] = entry
    return True


def setup_opencode(command: list, dry_run: bool = False, which=shutil.which, directory=None) -> str:
    directory = directory or opencode_dir()
    if not which("opencode") and not os.path.isdir(directory):
        return "OpenCode: not found (no `opencode` command or config folder), skipped"
    path = os.path.join(directory, "opencode.json")
    if not os.path.exists(path) and os.path.exists(os.path.join(directory, "opencode.jsonc")):
        return ("OpenCode: uses opencode.jsonc (comments), not edited. Add this under \"mcp\" -> \"servers\": "
                + json.dumps({NAME: {"type": "local", "command": command, "protocol": "legacy"}}))
    cfg = {"$schema": "https://opencode.ai/config.json"}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
        except ValueError as e:
            return f"OpenCode: {path} is not plain JSON ({e}), not edited"
    try:
        added = add_to_opencode_config(cfg, command)
    except ValueError as e:
        return f"OpenCode: {e}, not edited"
    if not added:
        return "OpenCode: already registered, left unchanged"
    if dry_run:
        return f"OpenCode: would add tokentrim to {path}"
    os.makedirs(directory, exist_ok=True)
    backup = ""
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak-tokentrim")
        backup = " (backup: opencode.json.bak-tokentrim)"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    return f"OpenCode: registered in {path}{backup}. Restart OpenCode"


def setup(agents=("claude", "opencode"), dry_run: bool = False) -> list:
    command = server_command()
    lines = ["MCP server command: " + " ".join(command)]
    if "claude" in agents:
        lines.append(setup_claude(command, dry_run))
    if "opencode" in agents:
        lines.append(setup_opencode(command, dry_run))
    return lines
