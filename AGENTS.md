# LocalDive — rules for coding agents

LocalDive is a local, voice-driven computer-use assistant for Windows 11 (Skydive-like). Read `docs/FAZ1_DESIGN.md` and `docs/superpowers/plans/2026-12-20-faz1.md` before working.

- Python 3.11 in `.venv` (`.venv\Scripts\python.exe`). Do not install anything outside `.venv`; do not touch files outside the project.
- Package code lives in `localdive/`; tests in `tests/` (pytest). Before finishing, run `.venv\Scripts\python.exe -m pytest -m "not gpu and not desktop"` and make it pass. Tests marked `gpu` / `desktop` need the real machine.
- Shared dataclasses are in `localdive/agent/types.py`; settings in `localdive/config.py` (`load_settings()`); do not redefine them.
- Prototypes to port from (do not edit them): `agent/mini_agent.py`, `agent/voice_session.py`, `bench/run_bench.py`.
- User-visible text is Turkish. Never pause or stop the agent when the user moves the mouse; stop only on Esc pressed twice within 1 s, the tray "Durdur", or the phrase "LocalDive dur".
- Whisper must use `compute_type="float16"` on this GPU (int8 fails). llama-server: `tools\llama.cpp\llama-server.exe`, port 8090.
- Risky actions (gönder/send/sil/delete/öde/pay/paylaş/post/onayla/confirm targets, and OK/Tamam in system dialogs) require a confirmation; text the user did not say requires a confirmation before typing.
- Do not commit; the orchestrator reviews and commits.
