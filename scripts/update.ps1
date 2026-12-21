$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    $changes = git status --porcelain
    if ($LASTEXITCODE -ne 0) { throw 'Git çalışma ağacı okunamadı.' }
    if ($changes) { throw 'Çalışma ağacında kaydedilmemiş değişiklikler var. Önce bunları commit edin veya stash ile saklayın.' }
    $before = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Git HEAD okunamadı.' }
    $python = Join-Path $root '.venv\Scripts\python.exe'
    $uv = Join-Path $root 'tools\uv\uv.exe'
    if (-not ((Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath $uv))) {
        throw 'Python ortamı veya uv bulunamadı. Önce scripts\install.ps1 dosyasını çalıştırın.'
    }
    Write-Host 'Git güncellemeleri alınıyor.'
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { throw 'Git güncellemesi başarısız.' }
    $launcher = git diff --name-only $before HEAD -- launcher/
    if ($LASTEXITCODE -ne 0) { throw 'Başlatıcı değişiklikleri okunamadı.' }

    $env:UV_CACHE_DIR = Join-Path $root 'tools\cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $root 'tools\python'
    $env:UV_NO_CONFIG = '1'
    & $python -c 'import importlib.util, sys; sys.exit(importlib.util.find_spec(''pytest'') is None)'
    $requirements = if ($LASTEXITCODE -eq 0) { 'requirements\dev.txt' } else { 'requirements\client.txt' }
    # CUDA wheels are installed separately when the system has no CUDA 12 DLLs.
    $cudaPins = @'
from importlib.metadata import PackageNotFoundError, version
for name in ("nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
    try:
        print(f"{name}=={version(name)}")
    except PackageNotFoundError:
        pass
'@ | & $python -
    if ($LASTEXITCODE -ne 0) { throw 'Kurulu CUDA paketleri okunamadı.' }
    Write-Host 'Python paketleri güncelleniyor.'
    & $uv pip install --exact --python $python -r $requirements @cudaPins
    if ($LASTEXITCODE -ne 0) { throw 'Python paketleri güncellenemedi.' }
    $app = Get-Item -LiteralPath (Join-Path $root 'LocalDive.exe') -ErrorAction SilentlyContinue
    $newerSource = Get-ChildItem -LiteralPath (Join-Path $root 'launcher') -File |
        Where-Object { $_.Extension -in '.cs', '.ps1' -and $app -and $_.LastWriteTimeUtc -gt $app.LastWriteTimeUtc }
    if ($launcher -or -not $app -or $newerSource) {
        & (Join-Path $root 'launcher\build.ps1')
    }
    Write-Host 'LocalDive güncellendi.'
} catch {
    [Console]::Error.WriteLine("Güncelleme başarısız. $($_.Exception.Message)")
    exit 1
} finally {
    Pop-Location
}
