# LocalDive launcher: starts the service (hidden) and the UI; stops the service when the UI exits.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $py)) { throw ".venv bulunamadi: $py" }
if (-not (Test-Path $pyw)) { $pyw = $py }

$svc = Start-Process -FilePath $py -ArgumentList "-m", "localdive.service" -WorkingDirectory $root -WindowStyle Hidden -PassThru
try {
    $ui = Start-Process -FilePath $pyw -ArgumentList "-m", "localdive.ui" -WorkingDirectory $root -WindowStyle Hidden -PassThru
    $ui.WaitForExit()
}
finally {
    if ($svc -and -not $svc.HasExited) { Stop-Process -Id $svc.Id -Force }
}
