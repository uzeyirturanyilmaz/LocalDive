# Minimal desktop model comparison agent

Run from the project root with `.venv\Scripts\python.exe agent\mini_agent.py --model-name gui-owl-1.5-4b --task youtube`. Model files and `tools\llama.cpp\llama-server.exe` must match the paths in the script. `--no-server` uses an already running server on port 8090. `--dry-run` observes and logs without sending input. `--self-test` checks parser, coordinate, and safety guard helpers.

The agent captures the primary display, sends a 1280x720 image to the local server, and executes guarded actions. Gmail draft mode ends after typing `merhaba`; it does not intentionally send the draft. Logs are written beneath `agent\runs`.

Tasks and their typed-text/hotkey allowlists are in `tasks.json`. Press Escape twice within one second to abort.
