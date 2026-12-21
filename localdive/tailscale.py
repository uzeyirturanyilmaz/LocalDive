"""Read Tailscale identity and verify the local Serve connection owner."""
import json
import shutil
import subprocess
from pathlib import Path


def status():
    exe = shutil.which("tailscale.exe") or Path(r"C:\Program Files\Tailscale\tailscale.exe")
    try:
        return json.loads(subprocess.check_output(
            [str(exe), "status", "--json"], timeout=3, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def host_login(data):
    user_id = str((data.get("Self") or {}).get("UserID", ""))
    return ((data.get("User") or {}).get(user_id) or {}).get("LoginName")


def serve_peer(sock):
    # Serve strips incoming identity headers. A direct localhost caller can still
    # supply one, so verify the peer TCP endpoint belongs to the Windows service.
    import psutil

    try:
        pid = psutil.win_service_get("Tailscale").pid()
        peer, local = sock.getpeername(), sock.getsockname()
        owner = next((c.pid for c in psutil.net_connections(kind="tcp4")
                      if c.laddr == peer and c.raddr == local), None)
        # The Windows service runs the network engine in a child tailscaled.exe process.
        return bool(owner) and (owner == pid or psutil.Process(owner).ppid() == pid)
    except (AttributeError, psutil.Error, OSError):
        return False
