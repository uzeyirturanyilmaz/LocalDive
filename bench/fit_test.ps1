# Checks whether a VLM (llama-server) and Whisper fit on the GPU together.
param([string]$Model, [string]$Mmproj, [int]$Ctx = 8192, [string]$Extra = '')
$Root = Split-Path $PSScriptRoot -Parent
function V { [int](nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits) }
$base = V
$args = @('-m', "$Root\$Model", '--mmproj', "$Root\$Mmproj", '-ngl', '99', '-fa', 'on', '-c', "$Ctx", '--jinja', '--port', '8091', '--host', '127.0.0.1') + ($Extra -split ' ' | Where-Object { $_ })
$p = Start-Process "$Root\tools\llama.cpp\llama-server.exe" $args -PassThru -WindowStyle Hidden -RedirectStandardError "$env:TEMP\fit_srv.log"
try {
  for ($i = 0; $i -lt 120; $i++) { try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8091/health -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep 1 } }
  $img = [Convert]::ToBase64String([IO.File]::ReadAllBytes("$Root\bench\screens\mail.png"))
  $body = @{ messages = @(@{ role = 'user'; content = @(@{ type = 'image_url'; image_url = @{ url = "data:image/png;base64,$img" } }, @{ type = 'text'; text = 'Where is the Send button? Answer with coordinates.' }) }); max_tokens = 32 } | ConvertTo-Json -Depth 8
  $t = Measure-Command { Invoke-RestMethod http://127.0.0.1:8091/v1/chat/completions -Method Post -ContentType 'application/json' -Body $body | Out-Null }
  $vlm = V
  "VLM loaded + 1 image request ($([int]$t.TotalMilliseconds) ms): desktop $base MB, total $vlm MB of 12227"
  & "$Root\.venv\Scripts\python.exe" "$Root\bench\asr_test.py" --device cuda 2>&1 | Select-Object -Last 3
  $t2 = Measure-Command { Invoke-RestMethod http://127.0.0.1:8091/v1/chat/completions -Method Post -ContentType 'application/json' -Body $body | Out-Null }
  "VLM request again with Whisper resident: $([int]$t2.TotalMilliseconds) ms, total now $(V) MB"
} finally { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
