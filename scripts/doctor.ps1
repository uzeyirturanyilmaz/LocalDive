$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Host '✗ Python 3.11 ortamı bulunamadı.'
    $exe = Test-Path -LiteralPath (Join-Path $root 'LocalDive.exe') -PathType Leaf
    if ($exe) { Write-Host '✓ LocalDive.exe' } else { Write-Host '✗ LocalDive.exe' }
    exit 1
}

$checks = @'
import importlib
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from localdive.config import ROOT, load_settings
from localdive.remote import GatewayConnection, GatewayError, gateway_url
from localdive.tailscale import status

failed = False

def check(ok, label, essential=True):
    global failed
    failed |= essential and not ok
    print(("\u2713 " if ok else "\u2717 ") + label)

check(sys.version_info[:2] == (3, 11) and sys.prefix != sys.base_prefix,
      "Python ortam\u0131 " + sys.version.split()[0])
missing = []
for name in ("localdive.service", "PySide6.QtWebEngineWidgets", "faster_whisper.vad",
             "sounddevice", "PIL", "mss", "dxcam", "psutil", "uiautomation"):
    try:
        importlib.import_module(name)
    except Exception as exc:
        missing.append(f"{name} ({type(exc).__name__})")
check(not missing, "Paketler" + (f" ({', '.join(missing)})" if missing else ""))

try:
    import sounddevice
    mic = any(device["max_input_channels"] > 0 for device in sounddevice.query_devices())
except Exception:
    mic = False
check(mic, "Mikrofon giri\u015fi")

settings = load_settings()
url = gateway_url(settings)
host = urlsplit(url).hostname
loopback = host in ("127.0.0.1", "::1", "localhost")
tailnet = settings.role == "host" or (settings.role == "client" and not loopback)
ts_status = status()
running = ts_status.get("BackendState") == "Running"
check(running, "Tailscale" + ("" if tailnet else " (iste\u011fe ba\u011fl\u0131)"), tailnet)

if settings.role == "local":
    files = (settings.current.gguf, settings.current.mmproj,
             ROOT / "models" / "whisper-large-v3-turbo" / "model.bin",
             ROOT / "tools" / "llama.cpp" / "llama-server.exe")
    check(all(file.is_file() for file in files), "Yerel model ve llama.cpp dosyalar\u0131")
    print("Sunucu /health ve Tailscale yolu yerel rolde kullan\u0131lm\u0131yor.")
else:
    conn = GatewayConnection(url, local_token=settings.role == "host")
    times = []
    health = {}
    error = ""
    try:
        for _ in range(5):
            start = time.perf_counter()
            try:
                data = conn.request("/health", timeout=5)
                if data.get("app") != "LocalDive":
                    raise GatewayError("Ge\u00e7ersiz /health yan\u0131t\u0131")
                health = data
                times.append((time.perf_counter() - start) * 1000)
            except GatewayError as exc:
                error = str(exc)
    finally:
        conn.close()
    check(bool(times), "Model sunucusu " + (url if times else (error or url)))
    states = {"ready": "haz\u0131r", "unloaded": "y\u00fcklenmemi\u015f", "loading": "y\u00fckleniyor", "error": "hata"}
    state = health.get("models")
    check(state in ("ready", "unloaded", "loading"),
          f"Modeller ({states.get(state, 'bilinmiyor')}) {health.get('model', '')} {health.get('error', '')}".rstrip())
    latency = ", ".join(f"{sample:.0f} ms" for sample in times)
    median = f"; medyan {statistics.median(times):.0f} ms" if times else ""
    check(len(times) == 5, f"/health {len(times)}/5 ({latency}{median})", False)
    if host and not loopback and running:
        exe = shutil.which("tailscale.exe") or Path(os.environ["ProgramFiles"]) / "Tailscale" / "tailscale.exe"
        try:
            ping = subprocess.run([str(exe), "ping", "--c=3", "--timeout=3s", host],
                                  capture_output=True, text=True, errors="replace", timeout=12).stdout
        except (OSError, subprocess.SubprocessError):
            ping = ""
        routes = re.findall(r"^pong .*? via (.+?) in .*$", ping, re.MULTILINE)
        if routes:
            route = routes[-1]
            relayed = route.lower().startswith(("derp", "peer-relay"))
            check(True, ("Aktarmal\u0131" if relayed else "Do\u011frudan") + f" Tailscale yolu ({route})", False)
        else:
            check(False, "Tailscale yolu belirlenemedi", False)
    elif loopback:
        print("Sunucu bu bilgisayarda. Tailscale yolu kullan\u0131lm\u0131yor.")

check((ROOT / "LocalDive.exe").is_file(), "LocalDive.exe")
raise SystemExit(int(failed))
'@
Push-Location -LiteralPath $root
try {
    $env:PYTHONUTF8 = '1'
    $checks | & $python -B -
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
