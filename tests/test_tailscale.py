from types import SimpleNamespace as NS

import psutil
import pytest

from localdive.tailscale import serve_peer

PEER, LOCAL = ("127.0.0.1", 5000), ("127.0.0.1", 8770)
SOCK = NS(getpeername=lambda: PEER, getsockname=lambda: LOCAL)


@pytest.mark.parametrize("owner,parent,trusted", [(10, 1, True), (20, 10, True), (30, 1, False), (0, 0, False)])
def test_only_the_tailscale_service_or_its_child_is_trusted(monkeypatch, owner, parent, trusted):
    monkeypatch.setattr(psutil, "win_service_get", lambda name: NS(pid=lambda: 10))
    monkeypatch.setattr(psutil, "net_connections", lambda kind: [NS(pid=owner, laddr=PEER, raddr=LOCAL)])
    monkeypatch.setattr(psutil, "Process", lambda pid: NS(ppid=lambda: parent))
    assert serve_peer(SOCK) is trusted
