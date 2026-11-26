#!/usr/bin/env python3
"""Оффлайн-переводчик выделенного текста EN -> RU для KDE Wayland.

Meta+Y (глобальная горячая клавиша KDE) работает как переключатель:
  * первое нажатие запускает фоновый режим: любое выделение английского
    текста сразу показывает перевод во всплывающем окне;
  * повторное нажатие выключает его.

Перевод делается локально: модель Argos Translate en->ru (OPUS-MT,
формат CTranslate2) + SentencePiece. Если модели нет, используется
Google Translate через curl.

Окно: левый клик скрывает, правый копирует перевод в буфер обмена,
пока курсор над окном, оно не исчезает.
"""
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

BASE = Path(__file__).resolve().parent
MODEL_DIR = BASE / "models" / "en_ru"
PIDFILE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "hotkey-translator.pid"

DST_LANG = "ru"
POSITION = "top-right"      # top-right | top-left | bottom-right | bottom-left
DEBOUNCE_MS = 350           # ждать, пока выделение «устаканится»
MAX_CHARS = 3000
DELIM = "\x1e"              # разделитель событий от wl-paste --watch


# ---------------------------------------------------------------- переключатель

def running_pid() -> int | None:
    try:
        pid = int(PIDFILE.read_text())
        os.kill(pid, 0)
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        return pid if b"translate.py" in cmdline else None
    except (OSError, ValueError):
        return None


def notify(title: str, body: str = "") -> None:
    subprocess.run(["notify-send", "-a", "Переводчик", "-i", "accessories-dictionary",
                    "-t", "2500", title, body], check=False)


# ---------------------------------------------------------------- переводчики

class OfflineTranslator:
    def __init__(self) -> None:
        import ctranslate2
        import sentencepiece

        self.sp = sentencepiece.SentencePieceProcessor(
            model_file=str(MODEL_DIR / "sentencepiece.model"))
        self.tr = ctranslate2.Translator(str(MODEL_DIR / "model"), device="cpu",
                                         compute_type="int8", intra_threads=4)

    def translate(self, text: str) -> str:
        lines = text.split("\n")
        # предложения внутри каждой строки, чтобы сохранить переносы
        chunks = [[s for s in re.split(r"(?<=[.!?])\s+", ln.strip()) if s] for ln in lines]
        flat = [s for ch in chunks for s in ch]
        if not flat:
            return ""
        res = self.tr.translate_batch([self.sp.encode(s, out_type=str) for s in flat],
                                      beam_size=2, max_decoding_length=512)
        out = iter(self.sp.decode(r.hypotheses[0]) for r in res)
        return "\n".join(" ".join(next(out) for _ in ch) for ch in chunks)


def google_translate(text: str) -> str:
    # curl, а не urllib: на запросы из Python Google часто отвечает 429
    url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
        {"client": "gtx", "sl": "auto", "tl": DST_LANG, "dt": "t", "q": text})
    out = subprocess.run(["curl", "-sf", "-m", "10", url],
                         capture_output=True, text=True, check=True).stdout
    return "".join(p[0] for p in json.loads(out)[0] if p[0])


def make_translator():
    try:
        return OfflineTranslator().translate, "оффлайн"
    except Exception as exc:
        print("оффлайн-модель недоступна:", exc, file=sys.stderr)
        return google_translate, "Google"


def looks_english(text: str) -> bool:
    latin = len(re.findall(r"[A-Za-z]", text))
    cyr = len(re.findall(r"[А-Яа-яЁё]", text))
    return latin >= 2 and latin > cyr


# ---------------------------------------------------------------- окно

class Popup:
    BG, FG, DIM, CARD = "#1e1e2e", "#eeeeee", "#8a8aa0", "#2a2a3c"
    HINT = "ЛКМ — скрыть · ПКМ — копировать"

    def __init__(self, root, engine_name: str) -> None:
        import tkinter as tk

        self.root = root
        root.overrideredirect(True)        # без рамки и без кражи фокуса
        root.attributes("-topmost", True)
        root.configure(bg=self.BG, highlightthickness=1, highlightbackground="#44445a")
        root.withdraw()

        self.head = tk.Label(root, fg=self.DIM, bg=self.BG, font=("Sans", 9), anchor="w")
        self.head.pack(fill="x", padx=10, pady=(6, 0))
        self.body = tk.Label(root, fg=self.FG, bg=self.CARD, font=("Sans", 12),
                             wraplength=440, justify="left", anchor="w", padx=8, pady=6)
        self.body.pack(fill="both", expand=True, padx=10, pady=(2, 4))
        self.foot = tk.Label(root, text=self.HINT, fg="#5e5e75", bg=self.BG,
                             font=("Sans", 8), anchor="e")
        self.foot.pack(fill="x", padx=10, pady=(0, 6))

        self.engine = engine_name
        self.text = ""
        self.hide_job = None
        self.hover = False
        for w in (root, self.head, self.body, self.foot):
            w.bind("<Button-1>", lambda e: self.hide())
            w.bind("<Button-3>", lambda e: self.copy())
        root.bind("<Enter>", lambda e: self._set_hover(True))
        root.bind("<Leave>", lambda e: self._set_hover(False))

    def show(self, original: str, translated: str) -> None:
        self.text = translated
        preview = original.replace("\n", " ")
        preview = preview if len(preview) <= 60 else preview[:57] + "…"
        self.head.configure(text=f"EN → RU · {self.engine} · {preview}")
        self.body.configure(text=translated)
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        m = 24
        x = sw - w - m if "right" in POSITION else m
        y = sh - h - m - 48 if "bottom" in POSITION else m
        self.root.geometry(f"+{x}+{y}")
        self.root.deiconify()
        self.root.lift()
        self._schedule_hide(max(6, min(25, len(translated) // 12)))

    def hide(self) -> None:
        self._cancel_hide()
        self.hover = False
        self.root.withdraw()

    def copy(self) -> None:
        subprocess.run(["wl-copy"], input=self.text, text=True, check=False)
        self.foot.configure(text="Скопировано ✓")
        self.root.after(1200, lambda: self.foot.configure(text=self.HINT))

    def _set_hover(self, on: bool) -> None:
        self.hover = on
        if on:
            self._cancel_hide()
        elif self.root.state() == "normal":
            self._schedule_hide(3)

    def _schedule_hide(self, seconds: int) -> None:
        self._cancel_hide()
        if not self.hover:
            self.hide_job = self.root.after(seconds * 1000, self.hide)

    def _cancel_hide(self) -> None:
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None


# ---------------------------------------------------------------- фоновый режим

def watch_selection(events: "queue.Queue[str]", proc_box: list) -> None:
    """Читает поток выделений от wl-paste --primary --watch."""
    proc = subprocess.Popen(
        ["wl-paste", "--primary", "--watch", "sh", "-c", f"cat; printf '{DELIM}'"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    proc_box.append(proc)
    buf = b""
    first = True
    while chunk := proc.stdout.read1(4096):
        buf += chunk
        while DELIM.encode() in buf:
            item, buf = buf.split(DELIM.encode(), 1)
            if first:          # текущее выделение на момент запуска пропускаем
                first = False
                continue
            events.put(item.decode("utf-8", "replace"))


def run_daemon() -> None:
    import tkinter as tk

    PIDFILE.write_text(str(os.getpid()))
    translate, engine = make_translator()
    notify("Переводчик включён", f"Выделяй текст. Движок: {engine}. Meta+Y — выключить.")

    root = tk.Tk()
    root.title("Переводчик")
    popup = Popup(root, engine)

    events: queue.Queue[str] = queue.Queue()
    results: queue.Queue[tuple[str, str]] = queue.Queue()
    wl_proc: list = []
    threading.Thread(target=watch_selection, args=(events, wl_proc), daemon=True).start()

    state = {"pending": None, "job": None, "last": "", "stop": False}

    def worker(text: str) -> None:
        try:
            results.put((text, translate(text[:MAX_CHARS])))
        except Exception as exc:
            results.put((text, f"[ошибка перевода: {exc}]"))

    def fire() -> None:
        state["job"] = None
        text = state["pending"]
        if text and text != state["last"]:
            state["last"] = text
            threading.Thread(target=worker, args=(text,), daemon=True).start()

    def poll() -> None:
        if state["stop"]:
            root.destroy()
            return
        while not events.empty():
            text = events.get().strip()
            if text and looks_english(text):
                state["pending"] = text
                if state["job"]:
                    root.after_cancel(state["job"])
                state["job"] = root.after(DEBOUNCE_MS, fire)
        while not results.empty():
            original, translated = results.get()
            if original == state["last"]:     # не показываем устаревшие
                popup.show(original, translated)
        root.after(80, poll)

    def on_term(*_):
        state["stop"] = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    root.after(80, poll)
    try:
        root.mainloop()
    finally:
        for p in wl_proc:
            p.terminate()
        PIDFILE.unlink(missing_ok=True)


def main() -> None:
    pid = running_pid()
    if pid:
        os.kill(pid, signal.SIGTERM)
        notify("Переводчик выключен")
        return
    run_daemon()


if __name__ == "__main__":
    main()
