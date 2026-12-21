# LocalDive: model server + clients over Tailscale

Goal: the PC with the GPU hosts the heavy models; any Windows 11 PC of the same Tailscale user runs LocalDive
fully (microphone, island UI, screen capture, agent loop, clicks, confirmations, stop) and only calls the models remotely.

Approaches considered: (1) stream the client's screen to the host and run the agent there: slower, and "stop" depends on
the network; (2) point clients straight at llama-server and ship Whisper to each client: exposes an unauthenticated
server and needs a GPU per client; (3) **chosen**: a small authenticated gateway on the host for both models.

## Roles (`config/settings.json`, machine-specific, not in git)
- `role: "local"` (default): everything in one app, as before.
- `role: "client"`: no model processes, no CUDA. `server_url` points at the gateway.
- `role: "host"`: the gateway runs on this PC; its own LocalDive app is a client of `http://127.0.0.1:8770`, so both
  PCs share one copy of the models in VRAM.

## Gateway (`python -m localdive.server`, 127.0.0.1:8770, stdlib HTTP/1.1, never bound to another address)
Published to the tailnet only with `tailscale serve --bg --http=8770 http://127.0.0.1:8770` (WireGuard-encrypted, no
firewall rule, not on the internet; Funnel is never used).
Auth: a request is accepted when `Tailscale-User-Login` (set by tailscaled, which overwrites spoofed values) equals the
host's own login, or when `X-LocalDive-Token` equals the local random token in `data/server_token` (host app).
Everything else gets 401. Requests with an `Origin` header are refused (no browser pages).
- `GET /health` → `{app, version, models: "unloaded|loading|ready|error", model, available, error, gpu_used_mb, gpu_total_mb}`
- `POST /wake` → start loading, returns the health body at once
- `POST /keepalive` → marks a client as open
- `POST /model {"name"}` → switch model
- `POST /v1/chat/completions` → proxied to llama-server; client disconnect closes the upstream request
- `POST /asr?mode=final|quick&languages=tr,en` body = int16 LE mono 16 kHz → `{text, lang}`
Screenshots cross the network once: the gateway keeps the last 12 (24 MB, memory only, forgotten on unload) and advertises
`"image_refs": true` in `/health`; the client then sends `localdive-image:<sha256>` for a picture it already sent. An unknown
reference gives 409 with `missing_images` and the client repeats the request in full. The model receives the same request.
Each chat writes one line of sizes and times to `logs/server.log`; the client's trace has `sent_kb` and `first_s`.
Models load on the first wake/request and unload 10 minutes after the last keepalive/request, so the GPU is free when
nobody uses LocalDive. The gateway never listens to a microphone and never touches the screen.
