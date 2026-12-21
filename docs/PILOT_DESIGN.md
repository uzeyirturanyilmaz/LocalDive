# Pilot: LocalDive uses the PC like a person sitting at it (2026-12-21)

Why: the first agent looked at one picture, did one move, forgot, and leaned on shortcuts (Spotify/Gmail/private-window
tools, router head starts). In a race on ten Turkish Windows tasks with mouse and keyboard only, UI-Venus-2-9B finished
9/10 against 7/10 for Qwen3-VL-8B, and never claimed unfinished work was done.

- **Eyes and hands**: one model (UI-Venus-2-9B, its own published prompt and action format) that sees screenshots and
  only uses mouse and keyboard. No app-specific tool, no URI trick, no router head start.
- **Several moves per look**: a `Sequence` runs in one go and stops as soon as something unexpected happens.
- **Notebook**: the model writes notes (`Note`) that stay visible for the whole task and are saved to disk.
- **Brake**: checks the real element under each click and risky or undictated input. It never picks targets for the model;
  a refusal is told to the model in words.
- The router only decides what kind of utterance it is: chat, question, task, clarify, stop.
- Speech, island UI, stop ways, confirmations and the host/client split stay.
- `engine: "classic"` keeps the old agent until the pilot has beaten it in daily use.
Next phases: expert at the terminal (the pilot opens Claude or Codex like a person and checks the result), then
apprenticeship (learning by watching the user).
