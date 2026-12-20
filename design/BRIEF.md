# Project brief — LocalDive on-screen overlay

Client: LocalDive, a private AI assistant that runs entirely on the user's own GPU and controls a Windows 11 PC in real time by voice or text (it watches the screen, then clicks, types and scrolls for the user). The overlay is the on-screen interface that floats on top of whatever the user is doing.

Audience: the owner, a technical Turkish-speaking power user who keeps it running all day while working.

Mock the overlay on top of a realistic Windows 11 desktop scene (wallpaper, taskbar, one open app window such as File Explorer or an email client), drawn with HTML/CSS/SVG. No screenshots or stock images.

The overlay must show:
- Assistant state: boşta (idle) / dinliyor (listening, live mic level) / düşünüyor (thinking) / uyguluyor (acting) / onay bekliyor (waiting for confirmation) / duraklatıldı (paused).
- Live transcript of the Turkish voice command, e.g. "Masaüstündeki Raporlar klasörünü aç, son PDF'i Ayşe'ye e-postayla gönder".
- The current plan with step progress (e.g. 3/5) and the action being executed (e.g. tıkla: "Gönder").
- The agent's ghost cursor and on-screen annotations: a highlight around the target element with a short label.
- A confirmation prompt for risky actions (sending an email, deleting files): Onayla / İptal with a few-second countdown.
- An always-visible stop control with the hint "Esc Esc: durdur", and a hint that moving the mouse takes over control.
- Small technical status: model (e.g. "GUI-Owl 8B · yerel"), latency per action (~0,8 sn), GPU memory (9,4 / 12 GB).
- A text input fallback for typed commands.

Requirements:
- It must not get in the way of the user's work: compact, legible over any background, translucent only where it helps.
- Turkish UI copy throughout.
- Add a small preview switcher in a corner, visually separate from the design and labeled "Önizleme durumu", with buttons and keys 1–6 for the six states. Default state: uyguluyor (acting). Animate state changes subtly; respect prefers-reduced-motion.
- Target size: 1920x1080 desktop.

User taste: wants a modern design; likes strong colors and strong illustration; dislikes layouts that look interesting but are awkward to use, and experimental fonts that hurt readability.


