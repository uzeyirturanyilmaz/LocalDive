# LocalDive Faz 1.5 — Real-time assistant (merged Claude + GPT-6.3 astra design, 2026-12-20)

User problems after live use: every utterance became a desktop task ("can you hear me?" ran the agent); weak on open-ended/creative requests; slower than expected. Goal: Skydive-like feel — listen while the user talks, prepare, answer/act right after they stop. Sources: `docs/ideas_claude_realtime.md` (Claude) and astra's review (summarised here).

## Principles
- Conversational assistant with desktop automation as one capability (not a desktop bot with a mic).
- Deterministic direct tools first, vision clicking only as fallback.
- Prepare while the user talks, but **no side effects before the utterance is committed** (astra; stricter than Claude's draft).
- Human-like reasoning over rigid rules; safety confirmations stay hard (see AGENTS.md).
- Measure from day one: speech-end→first audio, speech-end→first action, completion time, false actions (p50/p95).

## Latency targets (warm, from last spoken sound)
endpoint 250–350 ms (complete sentence) / 600–900 ms (incomplete) · remaining ASR 100–300 ms · rule routing 1–10 ms · first direct action or first spoken reply 400–800 ms · first vision action 1.5–3 s.

## Shared contracts (all workstreams code against these)
- `localdive/tools/` — `ToolResult(ok: bool, message: str, data: dict = {})`; `run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult`; `TOOL_SPECS: list[dict]` (name, description, JSON args schema) for prompts. Tools: `open_app(name)`, `focus_window(title)`, `open_url(url)`, `web_search(query, site="google"|"youtube")`, `media(action: play_pause|next|previous|volume_up|volume_down|mute)`, `type_text(text)` (into the focused editable control; verified), `press(keys: list[str])`, `wait_for_window(title_contains, timeout_s)`. Every tool passes `policy` (risky/generated text/close/wrong app) before acting; `ToolContext(said_text, world, confirm: Callable[[str, str], bool])`.
- `localdive/intent.py` — `Route(intent: str  # chat|question|task|stop|clarify, reply: str | None, tool_calls: list[dict], needs_vision: bool, task_text: str, creative: bool, confidence: float, lang: str)`; `route(text: str, llm, context: dict) -> Route` (bilingual rules first; otherwise one text-only constrained-JSON LLM call that does intent + tool selection together); `answer(llm, text: str, history: list[dict], creative: bool) -> str` (text-only; temperature 0.7 when creative, else 0.3; short answers, same language as the user).
- No voice output; replies are shown in the island only.
- `llm.LLM.chat(..., temperature: float = 0.0)` — new optional parameter.
- `Agent.run_tools(tool_calls: list[dict], said_text: str) -> RunResult` (executes tool calls with policy + verification; returns ok/fail so the service can fall back to `Agent.run` vision loop with the same command). `Agent.run` calls the planner only for multi-part commands (contains "ve/and/sonra/then/," with ≥2 verbs) — otherwise single goal.
- Protocol additions (service → UI): `{"type":"intent","intent":str,"label":str}` (e.g. label "Sohbet", "Görev: YouTube'da ara"), `{"type":"reply","text":str,"lang":str}` (assistant answer; UI shows it in the bar). UI → service unchanged.
- `Speech` keeps its constructor/callbacks; partials become non-blocking (separate ASR worker, latest-only queue, stable-prefix commit), endpointing = Silero VAD (faster_whisper asset `silero_vad_v6.onnx`, CPU) + completeness check; mic audio is never dropped while transcribing.

## Workstreams (parallel, disjoint files)
1. Tools + conditional planning — `localdive/tools/*`, `localdive/agent/loop.py`, `localdive/agent/planner.py`.
2. Intent router + answers + service routing — `localdive/intent.py`, `localdive/llm.py` (temperature), `localdive/service.py`, `localdive/protocol.py`.
3. Streaming speech — `localdive/speech.py`.
4. UI — `localdive/ui/*`: minimal mode unless the user clicks (user request), intent chip, reply text.
5. Later (after 1–3): speculative preparation while talking (resolve app/window/target, prebuilt tool calls, prompt-cache pre-warm with the current screenshot), invalidated on correction; event-based completion instead of fixed settle waits.

## Not now
Bigger "thinking" model (14B / 30B MoE with CPU offload) as an explicit slow mode — benchmark later. Optional cloud brain — only opt-in, later. Remote-PC inference — parked.
