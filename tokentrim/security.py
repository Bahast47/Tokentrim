"""Security helpers shared by the proxy, the settings UI and the CLI.

TokenTrim's servers have no login: they are meant for this machine only. So they
* listen on 127.0.0.1 unless you pass --allow-remote,
* answer only requests whose Host header names this machine (blocks DNS rebinding:
  a website that points its own domain at 127.0.0.1 to reach local servers),
* refuse requests a browser sends on behalf of another website (Origin header check).

Everything TokenTrim writes to disk (settings, stats, saved originals, response cache)
can contain tool output, so it is created readable by your user only (dirs 0700, files 0600).
"""
from __future__ import annotations

import ipaddress
import os
import stat
from urllib.parse import urlsplit

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


def is_loopback(host: str) -> bool:
    """True for localhost / 127.x.x.x / ::1 (the address a server listens on, or a Host name)."""
    host = (host or "").strip().strip("[]").lower().rstrip(".")
    if host in LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_of(value: str) -> str:
    """'localhost:8770' -> 'localhost', '[::1]:8770' -> '::1'."""
    value = value.strip()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value[1:]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def check_request(headers, local_only: bool) -> "str | None":
    """Why a request must be refused, or None if it is fine.

    local_only: the server listens on loopback, so only loopback Host names are expected.
    """
    host = headers.get("Host")
    if local_only and host is not None and not is_loopback(_host_of(host)):
        return f"Host {host!r} is not allowed (TokenTrim only answers requests to localhost)"
    origin = headers.get("Origin")
    if origin is not None:
        try:
            ohost = urlsplit(origin).hostname or ""
        except ValueError:
            ohost = ""
        if not is_loopback(ohost):
            return f"requests from web pages ({origin!r}) are not allowed"
    return None


def check_bind(host: str, allow_remote: bool) -> "str | None":
    """Error message when the server would listen on a network address without --allow-remote."""
    if is_loopback(host) or allow_remote:
        return None
    return (f"refusing to listen on {host!r}: TokenTrim has no login, so anyone who can reach that address "
            "could use it. Use 127.0.0.1, or pass --allow-remote if you really mean it.")


def private_dir(path: str) -> str:
    """Create path (and parents) and make it accessible to the current user only."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _opener(path, flags):
    return os.open(path, flags, 0o600)


def open_private(path: str, mode: str = "w"):
    """open() for text files that only the current user may read. New files get 0600."""
    f = open(path, mode, encoding="utf-8", errors="replace", opener=_opener)
    try:
        if os.name == "posix" and stat.S_IMODE(os.fstat(f.fileno()).st_mode) & 0o077:
            os.fchmod(f.fileno(), 0o600)  # an older file created before this fix
    except OSError:
        pass
    return f


def write_private(path: str, text: str) -> None:
    """Atomically write text to path with 0600 permissions."""
    tmp = path + ".tmp"
    with open_private(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def harden_tree(root: str) -> int:
    """Remove group/other access from root and everything under it. Returns how many entries changed.
    Fixes data written by older versions with default permissions."""
    changed = 0
    if os.name != "posix" or not os.path.isdir(root):
        return 0
    for dirpath, dirnames, filenames in os.walk(root):
        for name, want in [(dirpath, 0o700)] + [(os.path.join(dirpath, n), 0o600) for n in filenames]:
            try:
                st = os.lstat(name)
                if stat.S_ISLNK(st.st_mode):
                    continue
                if stat.S_IMODE(st.st_mode) & 0o077:
                    os.chmod(name, want)
                    changed += 1
            except OSError:
                pass
    return changed
