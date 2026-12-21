# Builds LocalDive.exe in the project root (uses the C# compiler that ships with Windows).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$py = Join-Path $root ".venv\Scripts\python.exe"
$ico = Join-Path $root "launcher\localdive.ico"
Push-Location -LiteralPath $root
try {
    & $py -c "import sys; from PySide6.QtWidgets import QApplication; app=QApplication(sys.argv); from localdive.ui.app import draw_state_icon; assert draw_state_icon(0, 256).save(sys.argv[1], 'ICO')" $ico
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ico)) { throw "Başlatıcı simgesi oluşturulamadı." }
} finally {
    Pop-Location
}
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /optimize+ "/win32icon:$ico" "/out:$(Join-Path $root 'LocalDive.exe')" /reference:System.Windows.Forms.dll (Join-Path $root "launcher\LocalDive.cs")
if ($LASTEXITCODE -ne 0) { throw "Başlatıcı derlenemedi." }
Write-Output "Başlatıcı hazır $(Join-Path $root 'LocalDive.exe')"
