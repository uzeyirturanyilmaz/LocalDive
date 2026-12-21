[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('client', 'host', 'local')]
    [string]$Role,
    [string]$ServerUrl,
    [switch]$NoShortcut,
    [switch]$Dev
)

$installerPath = $PSCommandPath
$root = Split-Path -Parent $PSScriptRoot
# Windows PowerShell 5.1 assumes ANSI for scripts without a BOM.
if ($PSVersionTable.PSEdition -eq 'Desktop') {
    $source = Get-Content -LiteralPath $installerPath -Raw -Encoding UTF8
    $body = [regex]::Split($source, '(?m)^# Install body\r?$', 2)[1]
    . ([scriptblock]::Create($body))
    return
}

# Install body
$ErrorActionPreference = 'Stop'
$tools = Join-Path $root 'tools'
$scratch = Join-Path $root '.cloudex-tmp'
$python = Join-Path $root '.venv\Scripts\python.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$env:UV_CACHE_DIR = Join-Path $tools 'cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $tools 'python'
$env:UV_NO_CONFIG = '1'
$env:PYTHONUTF8 = '1'
$previousTemp, $previousTmp = $env:TEMP, $env:TMP

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments, [string]$Failure)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Failure (çıkış kodu $LASTEXITCODE)" }
}

function Get-VerifiedFile {
    param([string]$Url, [string]$Destination, [string]$Sha256, [long]$Size = -1, [switch]$TrustExistingSize)
    if ($Sha256 -notmatch '^[a-f0-9]{64}$') { throw "SHA-256 değeri eksik veya geçersiz ($Url)" }
    if (Test-Path -LiteralPath $Destination -PathType Leaf) {
        $sizeMatches = $Size -lt 0 -or (Get-Item -LiteralPath $Destination).Length -eq $Size
        if ($sizeMatches -and ($TrustExistingSize -or
            (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash -eq $Sha256)) { return }
    }
    $name = Split-Path -Leaf $Destination
    $partial = Join-Path $scratch ("$name." + [guid]::NewGuid() + '.part')
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
    try {
        Write-Host "İndiriliyor $name"
        Invoke-Checked curl.exe @('--location', '--fail', '--silent', '--show-error', '--retry', '3',
            '--connect-timeout', '15', '--output', $partial, $Url) "İndirme başarısız ($Url)"
        if (($Size -ge 0 -and (Get-Item -LiteralPath $partial).Length -ne $Size) -or
            (Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $Sha256) {
            throw "Dosya boyutu veya SHA-256 uyuşmuyor ($name)"
        }
        [IO.File]::Copy($partial, $Destination, $true)
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    }
}

function Install-Models {
    param([string]$Directory, [string]$Repo, [string]$Revision, [string[]]$Files,
        [hashtable]$SmallHashes = @{}, [hashtable]$ExpectedSizes = @{})
    $hf = 'https://huggingface.co'
    $tree = Invoke-RestMethod -Uri "$hf/api/models/$Repo/tree/$Revision" -TimeoutSec 30
    foreach ($file in $Files) {
        $entry = $tree | Where-Object { $_.path -ceq $file } | Select-Object -First 1
        if (-not $entry -or $entry.size -le 0) { throw "Hugging Face dosya bilgisi bulunamadı ($Repo/$file)" }
        if ($ExpectedSizes.ContainsKey($file) -and $entry.size -ne $ExpectedSizes[$file]) {
            throw "Hugging Face dosya boyutu uyuşmuyor ($Repo/$file)"
        }
        $hash = $entry.lfs.oid
        # Normal Git dosyaları için API yalnızca blob kimliğini verir.
        if (-not $hash) { $hash = $SmallHashes[$file] }
        Get-VerifiedFile "$hf/$Repo/resolve/$Revision/$file" (Join-Path $Directory $file) $hash $entry.size -TrustExistingSize
    }
}

function New-LocalDiveShortcut {
    param([string]$Path, [string]$Target, [string]$Arguments = '')
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $root
    $shortcut.Save()
}

Push-Location -LiteralPath $root
try {
    $Role = $Role.ToLowerInvariant()
    if ($ServerUrl -and ($Role -ne 'client' -or $ServerUrl -notmatch '^https?://[^/\s?#]+/?$')) {
        throw '-ServerUrl istemci rolü için http:// veya https:// ile başlayan bir sunucu adresi olmalıdır.'
    }
    New-Item -ItemType Directory -Force -Path $scratch | Out-Null
    $env:TEMP = $env:TMP = $scratch
    Write-Host 'uv 0.14.0 ve Python 3.11 ortamı hazırlanıyor.'
    $uvDir = Join-Path $tools 'uv'
    $uv = Join-Path $uvDir 'uv.exe'
    $uvZip = Join-Path $uvDir 'uv-0.14.0.zip'
    # https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip.sha256
    $uvHash = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
    $verifiedArchive = (Test-Path -LiteralPath $uvZip) -and
        ((Get-FileHash -LiteralPath $uvZip -Algorithm SHA256).Hash -eq $uvHash)
    if (-not ($verifiedArchive -and (Test-Path -LiteralPath $uv) -and
            ((& $uv --version) -match '^uv 0\.14\.0\b'))) {
        Get-VerifiedFile 'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip' $uvZip $uvHash
        Expand-Archive -LiteralPath $uvZip -DestinationPath $uvDir -Force
    }
    $usable = $false
    if ((Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath $pythonw)) {
        & $python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 11) or sys.prefix == sys.base_prefix)'
        $usable = $LASTEXITCODE -eq 0
    }
    if (-not $usable) {
        Invoke-Checked $uv @('python', 'install', '3.11', '--no-bin') 'Python 3.11 indirilemedi'
        Invoke-Checked $uv @('venv', '--clear', '--managed-python', '--python', '3.11', (Join-Path $root '.venv')) 'Python ortamı oluşturulamadı'
    }
    Write-Host 'Python paketleri kuruluyor.'
    $requirements = if ($Dev) { 'requirements\dev.txt' } else { 'requirements\client.txt' }
    Invoke-Checked $uv @('pip', 'install', '--python', $python, '-r', $requirements) 'Python paketleri kurulamadı'

    if ($Role -ne 'client') {
        Write-Host 'NVIDIA GPU ve CUDA bileşenleri kontrol ediliyor.'
        Invoke-Checked nvidia-smi.exe @('--query-gpu=name', '--format=csv,noheader') 'NVIDIA GPU bulunamadı'
        $llamaDir = Join-Path $tools 'llama.cpp'
        $stamp = Join-Path $llamaDir 'b13533-cuda-13.5.installed'
        if (-not ((Test-Path -LiteralPath $stamp) -and
                (Test-Path -LiteralPath (Join-Path $llamaDir 'llama-server.exe')) -and
                (Test-Path -LiteralPath (Join-Path $llamaDir 'cublas64_13.dll')))) {
            $release = 'https://github.com/ggml-org/llama.cpp/releases/download/b13533'
            $llamaZip = Join-Path $tools 'dl\llama-b13533-bin-win-cuda-13.5-x64.zip'
            $cudaZip = Join-Path $tools 'dl\cudart-llama-bin-win-cuda-13.5-x64.zip'
            Get-VerifiedFile "$release/$(Split-Path -Leaf $llamaZip)" $llamaZip '0afe5c15b45aa647b442d964a26d9c8e75e12e0a94d4488a70d3d3c99cc0500f' 240440925
            Get-VerifiedFile "$release/$(Split-Path -Leaf $cudaZip)" $cudaZip 'c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba' 426314199
            Expand-Archive -LiteralPath $llamaZip -DestinationPath $llamaDir -Force
            Expand-Archive -LiteralPath $cudaZip -DestinationPath $llamaDir -Force
            New-Item -ItemType File -Path $stamp -Force | Out-Null
        }
        $cublas = $env:PATH -split ';' | Where-Object {
            $_ -and (Test-Path -LiteralPath (Join-Path $_.Trim('"') 'cublas64_12.dll') -PathType Leaf)
        } | Select-Object -First 1
        if (-not $cublas) {
            Invoke-Checked $uv @('pip', 'install', '--python', $python, 'nvidia-cublas-cu12', 'nvidia-cudnn-cu12') 'Whisper CUDA 12 paketleri kurulamadı'
        }
        Write-Host 'Model dosyaları kontrol ediliyor.'
        Install-Models 'models\qwen3-vl-8b' 'Qwen/Qwen3-VL-8B-Instruct-GGUF' 'f982a07559d4a2f6c8744d840bf6fccab30eea96' @(
            'Qwen3VL-8B-Instruct-Q4_K_M.gguf', 'mmproj-Qwen3VL-8B-Instruct-F16.gguf')
        Install-Models 'models\ui-venus-2-9b' 'bartowski/UI-Venus-2-9B-GGUF' '3d2022e8bbe1fb95f12ca530a9d6ef063807d593' @(
            'UI-Venus-2-9B-Q4_K_M.gguf', 'mmproj-UI-Venus-2-9B-f16.gguf') -ExpectedSizes @{
            'UI-Venus-2-9B-Q4_K_M.gguf' = 5910782752
            'mmproj-UI-Venus-2-9B-f16.gguf' = 918165664
        }
        Install-Models 'models\whisper-large-v3-turbo' 'deepdml/faster-whisper-large-v3-turbo-ct2' '4df90f75321148c3a29a9e2351b7ddf8f5b115a8' @(
            'model.bin', 'config.json', 'preprocessor_config.json', 'tokenizer.json', 'vocabulary.json') @{
            'config.json' = 'b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e'
            'preprocessor_config.json' = '7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711'
            'tokenizer.json' = '297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd'
            'vocabulary.json' = 'c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1'
        }
    }

    if ($Role -eq 'client' -and -not $ServerUrl) {
        Write-Host 'Tailscale üzerinde model sunucusu aranıyor.'
        $ServerUrl = & $python -m localdive.discover
        if ($LASTEXITCODE -ne 0) {
            $ServerUrl = ''
            Write-Warning 'Sunucu bulunamadı. İki bilgisayarda aynı Tailscale hesabıyla oturum açıldığını ve ana bilgisayarın açık olduğunu kontrol edin.'
            $flags = if ($NoShortcut) { ' -NoShortcut' } else { '' }
            if ($Dev) { $flags += ' -Dev' }
            Write-Host "Yeniden denemek için: powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$installerPath`" -Role client$flags"
        }
    }
    $configure = @'
import sys
from localdive.config import load_settings, save_settings
settings = load_settings()
role, url_arg = sys.argv[1:]
url = url_arg.removeprefix("url=").rstrip("/")
if role != "client" or url or settings.role != role:
    settings.server_url = url
settings.role = role
if role == "host":
    settings.server_port = 8770
    settings.server_url = "http://127.0.0.1:8770"
save_settings(settings)
'@
    $configure | & $python - $Role "url=$ServerUrl"
    if ($LASTEXITCODE -ne 0) { throw 'Rol ayarları kaydedilemedi.' }

    Write-Host 'LocalDive.exe derleniyor.'
    & (Join-Path $root 'launcher\build.ps1')
    if (-not $NoShortcut) {
        $desktop = [Environment]::GetFolderPath('Desktop')
        New-LocalDiveShortcut (Join-Path $desktop 'LocalDive.lnk') (Join-Path $root 'LocalDive.exe')
    }
    if ($Role -eq 'host') {
        Write-Host 'Model sunucusu başlatılıyor ve Tailscale Serve ayarlanıyor.'
        $tailscale = Get-Command tailscale.exe -ErrorAction SilentlyContinue
        $tsExe = if ($tailscale) { $tailscale.Source } else { Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe' }
        if (-not (Test-Path -LiteralPath $tsExe)) { throw 'Tailscale bulunamadı.' }
        Start-Process -FilePath $pythonw -ArgumentList '-m localdive.server' -WorkingDirectory $root -WindowStyle Hidden
        $probe = @'
import time
from localdive.remote import GatewayConnection, GatewayError
conn = GatewayConnection("http://127.0.0.1:8770", local_token=True)
for _ in range(20):
    try:
        if conn.request("/health", timeout=1).get("app") == "LocalDive":
            break
    except GatewayError:
        time.sleep(0.25)
else:
    raise SystemExit(1)
'@
        $probe | & $python -
        if ($LASTEXITCODE -ne 0) { throw 'Model sunucusu başlatılamadı. logs klasörünü kontrol edin.' }
        Invoke-Checked $tsExe @('serve', '--bg', '--http=8770', 'http://127.0.0.1:8770') 'Tailscale Serve ayarlanamadı'
        $startup = [Environment]::GetFolderPath('Startup')
        New-LocalDiveShortcut (Join-Path $startup 'LocalDive Server.lnk') $pythonw '-m localdive.server'
    }
    Write-Host "LocalDive kurulumu tamamlandı ($Role)."
} catch {
    [Console]::Error.WriteLine("Kurulum başarısız. $($_.Exception.Message)")
    exit 1
} finally {
    $env:TEMP, $env:TMP = $previousTemp, $previousTmp
    Pop-Location
}
