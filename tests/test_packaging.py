import codecs
import re
import subprocess

from localdive.config import ROOT


def test_powershell_scripts_parse_and_use_supported_utf8_encoding():
    scripts = sorted((ROOT / "scripts").glob("*.ps1"))
    assert {"install.ps1", "doctor.ps1", "update.ps1", "uninstall-host.ps1"} <= {p.name for p in scripts}
    for script in scripts:
        raw = script.read_bytes()
        if script.name == "install.ps1":
            assert not raw.startswith(codecs.BOM_UTF8)
            assert b"Get-Content -LiteralPath $installerPath -Raw -Encoding UTF8" in raw
        else:
            assert raw.startswith(codecs.BOM_UTF8), script
        raw.decode("utf-8-sig")

    parsed = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", """
        foreach ($script in Get-ChildItem -LiteralPath scripts -Filter *.ps1) {
            $tokens = $errors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile(
                $script.FullName, [ref]$tokens, [ref]$errors)
            if ($errors) {
                Write-Error ($script.Name + ': ' + ($errors.Message -join ', '))
                exit 1
            }
        }
        """], cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=30)
    assert parsed.returncode == 0, parsed.stderr


def test_requirements_are_pinned_and_separate_dev_tools():
    directory = ROOT / "requirements"
    client = (directory / "client.txt").read_text(encoding="utf-8").splitlines()
    include, *dev = (directory / "dev.txt").read_text(encoding="utf-8").splitlines()
    assert include == "-r client.txt"
    pins = [re.fullmatch(r"([a-z0-9][a-z0-9-]*)==(\d[\w.+-]*)", line) for line in client + dev]
    assert all(pins)
    names = [pin[1] for pin in pins]
    assert len(set(names)) == len(names)
    assert {"faster-whisper", "onnxruntime", "pyside6-webengine", "sounddevice", "websockets"} <= set(names[:len(client)])
    assert "pytest" in names[len(client):]
    assert {"pytest", "py-spy", "nvidia-cublas-cu12", "nvidia-cudnn-cu12"}.isdisjoint(names[:len(client)])
