"""Run the six Faz 1 desktop tasks with confirmations declined."""
from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit

from localdive.config import ROOT, load_settings
from localdive.learning import Store

TASKS = json.loads((ROOT / "regression" / "tasks.json").read_text(encoding="utf-8"))
RESULTS = ROOT / "regression" / "results"


def _youtube_url(url: str) -> bool:
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        return parts.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}
    except ValueError:
        return False


def check(task: dict, after: dict) -> bool:
    windows = after.get("windows", [])
    # The live observer supplies one foreground window, which owns the UIA text and URL.
    title = [(w.get("title", "").casefold(), w.get("process", "").casefold())
             for w in windows if w.get("focused", True)]
    focused = after.get("focused_text", "").casefold()
    url = after.get("url", "")
    task_id = task["id"]
    if task_id in {"yt_lofi", "yt_tlou"}:
        for t, p in title:
            if p not in {"chrome.exe", "chrome"}:
                continue
            page = t.strip().removesuffix(" - google chrome").rstrip()
            video = page.endswith(" - youtube") and bool(page.removesuffix(" - youtube").strip())
            if video or (task_id == "yt_lofi" and "lofi" in page):
                return True
        return False
    if task_id == "gmail_draft":
        compose = any(marker in focused for marker in ("new message", "yeni ileti", "yeni mesaj"))
        return (any("gmail" in t for t, _ in title) and compose
                and "test@gmail.com" in focused and re.search(r"\bmerhaba\b", focused) is not None
                and not any(marker in focused for marker in ("message sent", "ileti gönderildi", "mesaj gönderildi"))
                and not after.get("sent", False))
    if task_id == "spotify_search":
        return any(p in {"spotify.exe", "spotify"} and ("billie eilish" in t or "billie eilish" in focused)
                   for t, p in title)
    if task_id == "notepad_text":
        return (any(p in {"notepad.exe", "notepad"} or "notepad" in t or "not defteri" in t
                    for t, p in title) and task["text"].casefold() in focused)
    if task_id == "incognito_site":
        on_youtube = _youtube_url(url) if url else (
            _youtube_url(focused.strip()) or any(_youtube_url(line) for line in focused.splitlines()))
        return any(p in {"chrome.exe", "chrome"}
                   and any(label in t or label in focused for label in ("incognito", "gizli"))
                   and (on_youtube or not url and "youtube.com" in t)
                   for t, p in title)
    return False


def _observe() -> dict:
    from collections import deque

    import uiautomation as auto

    from localdive.agent import uia
    from localdive.agent.world import list_windows

    # list_windows reads native window captions and marks the GetForegroundWindow handle.
    foreground = next((window for window in list_windows() if window.focused), None)
    windows = [{"title": foreground.title, "process": foreground.process}] if foreground else []
    labels = [element.name for element in uia.focused_elements()]
    url = ""
    root = auto.GetForegroundControl()
    if root:
        queue = deque([root])
        deadline = time.monotonic() + 1.2
        while queue and time.monotonic() < deadline:
            control = queue.popleft()
            try:
                if control.IsOffscreen:
                    continue
                name = control.Name or ""
                if name:
                    labels.append(name)
                if control.ControlTypeName in {"EditControl", "DocumentControl"}:
                    value_pattern = control.GetPattern(auto.PatternId.ValuePattern)
                    value = value_pattern.Value if value_pattern else ""
                    if not value:
                        text_pattern = control.GetPattern(auto.PatternId.TextPattern)
                        value = text_pattern.DocumentRange.GetText(4096) if text_pattern else ""
                    if any(label in name.casefold() for label in ("address", "adres")):
                        url = value
                    elif value:
                        labels.append(value)
                queue.extend(control.GetChildren())
            except (AttributeError, OSError):
                continue
    return {"windows": windows, "focused_text": "\n".join(labels), "url": url}


class _Events:
    def emit(self, type: str, **payload) -> None:
        if type == "confirm":
            self.agent.answer_confirm(payload["id"], False)


def run_all(llm, settings, store=None, only=None, *, observe=None) -> list[dict]:
    from localdive.agent.loop import Agent

    events = _Events()
    agent = Agent(llm, settings, events)
    events.agent = agent
    observe = observe or _observe
    owns_store = store is None
    rows = []
    try:
        if owns_store:
            store = Store()
        for task in TASKS:
            if only is not None and task["id"] != only:
                continue
            command = task["command"]
            result = agent.run(command, command)
            if result.ok:
                try:
                    verified = check(task, observe())
                    reason = result.reason if verified else "Masaüstü doğrulaması başarısız"
                except Exception as exc:
                    verified = False
                    reason = f"Masaüstü durumu okunamadı ({exc})"
                result = replace(result, ok=verified, reason=reason)
            run_id = store.record_run(command, result)
            rows.append({"id": task["id"], "ok": result.ok, "reason": result.reason,
                         "steps": len(result.steps), "total_s": result.total_s, "run_id": run_id})
    finally:
        try:
            agent.close()
        finally:
            if owns_store and store is not None:
                store.close()

    print(f"{'Görev':<18} {'Sonuç':<10} {'Adım':>4} {'Süre (sn)':>9}  Açıklama")
    for row in rows:
        status = "Geçti" if row["ok"] else "Başarısız"
        print(f"{row['id']:<18} {status:<10} {row['steps']:>4} {row['total_s']:>9.2f}  {row['reason']}")
    return rows


def main(argv=None) -> int:
    from localdive.llm import LLM

    settings = load_settings()
    parser = argparse.ArgumentParser(description="LocalDive regresyon görevlerini çalıştır.")
    parser.add_argument("--model", choices=settings.models, help="Kullanılacak model")
    parser.add_argument("--only", choices=[task["id"] for task in TASKS], help="Çalıştırılacak görev")
    args = parser.parse_args(argv)
    if args.model:
        settings.model = args.model

    llm = LLM(settings)
    try:
        llm.start()
        rows = run_all(llm, settings, only=args.only)
    finally:
        llm.stop()
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Sonuç dosyası {path}")
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())

