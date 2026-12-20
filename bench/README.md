# Vision model benchmark

Generate the 1920?1080 HTML targets with `python bench\make_screens.py`. Add `--render` to invoke the local cloudex PowerShell screenshot script and create PNGs.

Run one model per result file (the server is launched and stopped by the harness):

```powershell
.venv\Scripts\python.exe bench\run_bench.py --server C:\llama.cpp\llama-server.exe --model C:\models\model.gguf --mmproj C:\models\mmproj.gguf --name qwen3-vl-8b --profile qwen3_rel1000 --out results\qwen3.json
.venv\Scripts\python.exe bench\run_bench.py --server C:\llama.cpp\llama-server.exe --model C:\models\model.gguf --mmproj C:\models\mmproj.gguf --name ui-tars-1.5-7b --profile uitars15 --out results\uitars.json
```

Profiles: `qwen3_rel1000` for Qwen3-VL and GUI-Owl, `uitars15` for UI-TARS 1.5, and `qwen25_abs` or `generic_rel1000` for other coordinate conventions. Use `--resolutions 1280x720,1920x1080`, `--limit N`, and `--extra-args "..."` as needed. Validate helper conventions offline with `--dry-run`.

Combine JSON files with `python bench\summarize.py results`; the report is written to `results\summary.md`. Run `python bench\summarize.py --self-test` for a temporary fake-result check.
