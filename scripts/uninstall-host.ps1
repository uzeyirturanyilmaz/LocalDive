$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup 'LocalDive Server.lnk'
$stop = @'
import sys
from pathlib import Path
import psutil

root = Path(sys.argv[1]).resolve()
for proc in psutil.process_iter(["name", "cmdline", "cwd"], ad_value=None):
    info = proc.info
    if ((info["name"] or "").lower() in ("python.exe", "pythonw.exe")
            and (info["cmdline"] or [])[1:] == ["-m", "localdive.server"]
            and info["cwd"] and Path(info["cwd"]).resolve() == root):
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except psutil.NoSuchProcess:
            pass
'@
try {
    if (-not (Test-Path -LiteralPath $python)) { throw 'Sunucuyu belirlemek için projenin Python ortamı gerekli.' }
    if (Test-Path -LiteralPath $link) {
        $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
        if ($shortcut.TargetPath -ne $pythonw -or $shortcut.Arguments -ne '-m localdive.server') {
            throw 'Başlangıç kısayolu başka bir LocalDive kurulumuna ait.'
        }
        Remove-Item -LiteralPath $link
    }
    Write-Host 'Tailscale Serve kapatılıyor.'
    $tailscale = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    $tsExe = if ($tailscale) { $tailscale.Source } else { Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe' }
    $serveExit = 1
    if (Test-Path -LiteralPath $tsExe) {
        & $tsExe serve --http=8770 off
        $serveExit = $LASTEXITCODE
    }
    Write-Host 'LocalDive model sunucusu durduruluyor.'
    $stop | & $python - $root
    if ($LASTEXITCODE -ne 0) { throw 'LocalDive model sunucusu durdurulamadı.' }
    if ($serveExit -ne 0) { throw 'Tailscale Serve kapatılamadı.' }
    Write-Host 'LocalDive sunucusu kaldırıldı.'
} catch {
    [Console]::Error.WriteLine("Sunucu kaldırılamadı. $($_.Exception.Message)")
    exit 1
}
