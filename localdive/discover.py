"""Find a LocalDive gateway via its Tailscale MagicDNS name."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import sys

from .remote import GatewayConnection, GatewayError
from .tailscale import status


def candidates(data):
    peers = (data.get("Peer") or {}).values()
    nodes = [data.get("Self") or {}, *(p for p in peers if p.get("Online"))]
    names = ((n.get("DNSName") or "").rstrip(".").lower() for n in nodes)
    return list(dict.fromkeys(
        f"http://{name}:8770" for name in names
        if re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", name)
    ))


def probe(url):
    connection = GatewayConnection(url)
    try:
        return connection.request("/health", timeout=3).get("app") == "LocalDive"
    except GatewayError:
        return False
    finally:
        connection.close()


def discover(data):
    urls = candidates(data)
    if not urls:
        return None
    pool = ThreadPoolExecutor(max_workers=len(urls))
    try:
        futures = {pool.submit(probe, url): url for url in urls}
        return next((futures[f] for f in as_completed(futures) if f.result()), None)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def main():
    url = discover(status())
    if url:
        print(url)
        return 0
    print("Tailscale üzerinde LocalDive model sunucusu bulunamadı.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
