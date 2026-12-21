# LocalDive — rules for coding agents

LocalDive is a voice-driven computer-use assistant for Windows 11. Read `docs/FAZ1_DESIGN.md` and `docs/REMOTE_DESIGN.md` before working.

- Follow `INSTALL.md` for `scripts/install.ps1 -Role client|host|local [-Dev]`. The client runs the UI and agent with remote inference, the host shares its GPU models with clients through Tailscale Serve, and local mode runs everything on one PC.
- Use Python 3.11 in `.venv` (`.venv\Scripts\python.exe`). Keep dependencies in `.venv`, managed tools in `tools/`, and scratch files in `.cloudex-tmp/`. Only touch files outside the checkout when an explicitly requested install or uninstall needs its per-user shortcuts.
- Package code lives in `localdive/`; tests in `tests/` (pytest). Before finishing, run `.venv\Scripts\python.exe -m pytest -m "not gpu and not desktop"` and make it pass. Tests marked `gpu` / `desktop` need the real machine.
- Shared dataclasses are in `localdive/agent/types.py`; settings in `localdive/config.py` (`load_settings()`); do not redefine them.
- Prototypes to port from (do not edit them): `agent/mini_agent.py`, `agent/voice_session.py`, `bench/run_bench.py`.
- User-visible text is Turkish. Never pause or stop the agent when the user moves the mouse; stop only on Esc pressed twice within 1 s, the tray "Durdur", or the phrase "LocalDive dur".
- Whisper must use `compute_type="float16"` on this GPU (int8 fails). llama-server: `tools\llama.cpp\llama-server.exe`, port 8090.
- Risky actions (gönder/send/sil/delete/öde/pay/paylaş/post/onayla/confirm targets, and OK/Tamam in system dialogs) require a confirmation; text the user did not say requires a confirmation before typing.
- The orchestrator reviews and commits. Commit only when the user explicitly authorizes it, with their Git identity and without AI attribution or co-author trailers. Keep configuration, logs, data, model files, and tools out of Git.
