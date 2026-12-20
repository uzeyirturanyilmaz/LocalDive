# Live comparison: every model runs the youtube and gmail_draft tasks on the real desktop.
# Esc Esc aborts the current run and stops the whole comparison.
param([string[]]$Models = @('gui-owl-1.5-4b','gui-owl-1.5-8b','qwen3-vl-8b','ui-tars-1.5-7b'), [string[]]$Tasks = @('youtube','gmail_draft'))
$Root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $Root '.venv\Scripts\python.exe'
$chrome = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
$tmpProfile = Join-Path $env:TEMP 'localdive-chrome-test'
Add-Type -AssemblyName System.Windows.Forms
foreach ($m in $Models) {
  foreach ($t in $Tasks) {
    Write-Host "=== $m / $t"
    if ($t -eq 'youtube') {
      $p = Start-Process $chrome "--user-data-dir=`"$tmpProfile`" --no-first-run --no-default-browser-check --new-window --start-maximized about:blank" -PassThru
    } else {
      Start-Process $chrome '--new-window --start-maximized about:blank'
    }
    Start-Sleep 3
    & $py (Join-Path $Root 'agent\mini_agent.py') --model-name $m --task $t --max-steps 20 2>$null | Where-Object { $_ -match '^\d\d |ABORT|TASK END|Starting' }
    $run = Get-ChildItem (Join-Path $Root 'agent\runs') -Directory | Sort-Object Name | Select-Object -Last 1
    $s = Get-Content (Join-Path $run.FullName 'summary.json') -Raw | ConvertFrom-Json
    Write-Host ("RESULT {0} {1}: end={2} steps={3} total={4:N0}s median={5:N0}ms" -f $m, $t, $s.end_reason, $s.steps, $s.total_s, $s.median_latency_ms)
    if ($t -eq 'youtube') { Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -match 'localdive-chrome-test' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }
    if ($s.end_reason -eq 'ABORTED BY USER') { Write-Host 'STOPPED BY USER'; exit 0 }
    Start-Sleep 3
  }
}
Write-Host 'LIVE COMPARE DONE'
