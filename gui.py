"""Окна программы: сканер (CTk), блокнот и выбор палитры (CTkToplevel)."""
import os
import queue
import re
import threading
import time
import traceback
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from tkinter import colorchooser

import customtkinter as ctk
import pytesseract

import config
import database
import i18n
import market_api
import matcher
import ocr_engine
import settings
import theme

INSTRUCTION = "Сделай скриншот (Win+Shift+S) -> Кликни сюда -> Ctrl+V"
UI_FONT = "Segoe UI"
MONO_FONT = "Consolas"
CTRL_MASK = 0x4                                   # клавиша Ctrl в event.state
# Коды клавиш Windows: не зависят от раскладки (работают и на русской)
KEY_V, KEY_C, KEY_X, KEY_A, KEY_Z, KEY_Y = 86, 67, 88, 65, 90, 89
SLOW_REQUEST_SECONDS = 6                         # дольше — считаем запрос Market медленным
LINK_RE = re.compile(r"https?://[^\s<>\"']+")
NAV_KEYS = ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next")


# ------------------------------------------------------------- общие помощники
def _clipboard_set(widget, text):
    widget.clipboard_clear()
    widget.clipboard_append(text)


def _url_at(tb, event):
    """Ссылка (тег «link») под курсором мыши или None."""
    idx = tb.index(f"@{event.x},{event.y}")
    rng = tb.tag_prevrange("link", f"{idx}+1c")
    if rng and tb.compare(rng[1], ">", idx):
        return tb.get(*rng)
    return None


def _style_text_widget(box, pal):
    """Цвета CTkTextbox и его внутреннего поля (курсор, выделение)."""
    box.configure(fg_color=pal["field"], text_color=pal["text"], border_color=pal["border"],
                  border_width=1, corner_radius=12,
                  scrollbar_button_color=pal["border"], scrollbar_button_hover_color=pal["accent"])
    box._textbox.configure(insertbackground=pal["text"], selectbackground=pal["accent"],
                           selectforeground=pal["text"], inactiveselectbackground=pal["accent"])


def _variants(orders):
    """Что показывать у предмета: [(подпись, ранг)] — ранг 0 и максимальный у модов, иначе одна строка."""
    ranks = market_api.ranks_of(orders)
    if not ranks:
        return [("", None)]
    return [(f"ранг {r}" + (" (макс.)" if r == ranks[-1] and len(ranks) > 1 else ""), r)
            for r in dict.fromkeys([ranks[0], ranks[-1]])]


# ----------------------------------------------------------------- Блокнот
class NotesWindow(ctk.CTkToplevel):
    def __init__(self, master, pal):
        super().__init__(master)
        self.title(i18n.tr("Блокнот"))
        self.geometry("360x480+40+60")
        self.textbox = ctk.CTkTextbox(self, wrap="word", font=(UI_FONT, 14), undo=True)
        self.textbox.pack(fill="both", expand=True, padx=10, pady=10)
        self._save_job = None
        self._load()
        inner = self.textbox._textbox
        inner.edit_modified(False)
        inner.bind("<<Modified>>", self._on_modified)
        inner.bind("<Control-Key>", self._on_ctrl)
        inner.tag_bind("link", "<Enter>", lambda e: inner.config(cursor="hand2"))
        inner.tag_bind("link", "<Leave>", lambda e: inner.config(cursor="xterm"))
        inner.tag_bind("link", "<ButtonRelease-1>", self._open_link)
        self.apply_palette(pal)
        self._highlight_links()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(250, self.lift)

    def apply_palette(self, pal):
        self.configure(fg_color=pal["bg"])
        _style_text_widget(self.textbox, pal)
        self.textbox._textbox.tag_config("link", foreground=pal["link"], underline=True)

    def _load(self):
        if os.path.exists(config.NOTES_PATH):
            try:
                with open(config.NOTES_PATH, "r", encoding="utf-8") as f:
                    self.textbox.insert("1.0", f.read())
            except OSError:
                pass

    def _highlight_links(self):
        """Подсвечивает http(s)-ссылки в тексте; по клику они открываются в браузере."""
        tb = self.textbox._textbox
        tb.tag_remove("link", "1.0", "end")
        text = tb.get("1.0", "end-1c")
        for m in LINK_RE.finditer(text):
            url = m.group(0).rstrip(".,;:!?)]}")
            tb.tag_add("link", f"1.0+{m.start()}c", f"1.0+{m.start() + len(url)}c")

    def _open_link(self, event):
        tb = self.textbox._textbox
        if tb.tag_ranges("sel"):          # выделяете текст — ссылку не открываем
            return
        url = _url_at(tb, event)
        if url:
            webbrowser.open(url)

    def _on_ctrl(self, event):
        """Ctrl+C/V/X/A/Z/Y по коду клавиши — работает и на русской раскладке."""
        tb = self.textbox._textbox
        virtual = {KEY_V: "<<Paste>>", KEY_C: "<<Copy>>", KEY_X: "<<Cut>>"}.get(event.keycode)
        if virtual:
            tb.event_generate(virtual)
            return "break"
        if event.keycode == KEY_A:
            tb.tag_add("sel", "1.0", "end-1c")
            return "break"
        if event.keycode in (KEY_Z, KEY_Y):
            try:
                tb.edit_undo() if event.keycode == KEY_Z else tb.edit_redo()
            except tk.TclError:
                pass
            return "break"

    def _on_modified(self, _event):
        inner = self.textbox._textbox
        if inner.edit_modified():
            inner.edit_modified(False)
            self._highlight_links()
            if self._save_job:
                self.after_cancel(self._save_job)
            self._save_job = self.after(500, self.save)

    def save(self):
        self._save_job = None
        try:
            with open(config.NOTES_PATH, "w", encoding="utf-8") as f:
                f.write(self.textbox.get("1.0", "end-1c"))
        except OSError:
            pass

    def close(self):
        self.save()
        self.destroy()


# ----------------------------------------------------------- Выбор палитры
class PaletteDialog(ctk.CTkToplevel):
    """Выбор цвета фона: готовые пресеты или свой оттенок.
    Все остальные цвета программа вычисляет сама (см. theme.py)."""

    def __init__(self, master, pal, current, on_pick):
        super().__init__(master)
        self.title(i18n.tr("Палитра"))
        self.resizable(False, False)
        self.configure(fg_color=pal["bg"])
        self._current, self._on_pick = theme.normalize(current), on_pick

        ctk.CTkLabel(self, text=i18n.tr("Выберите цвет фона"), font=(UI_FONT, 14, "bold"),
                     text_color=pal["text"]).grid(row=0, column=0, columnspan=2, padx=16, pady=(14, 8))
        for i, (_key, ru, en, color) in enumerate(theme.PRESETS):
            label = ru if i18n.LANG == "ru" else en
            ink = theme.readable_on(color, "#ffffff", "#000000")
            ctk.CTkButton(
                self, text=label, width=140, height=38, corner_radius=10,
                fg_color=color, hover_color=theme.mix(color, ink, 0.18), text_color=ink,
                border_width=2,
                border_color=pal["accent"] if color == self._current else pal["border"],
                command=lambda c=color: self._pick(c),
            ).grid(row=1 + i // 2, column=i % 2, padx=8, pady=5)
        ctk.CTkButton(
            self, text=i18n.tr("Свой оттенок…"), height=36, corner_radius=10, border_width=1,
            fg_color=pal["button"], hover_color=pal["button_hover"], text_color=pal["text"],
            border_color=pal["button_border"], command=self._custom,
        ).grid(row=1 + (len(theme.PRESETS) + 1) // 2, column=0, columnspan=2,
               padx=8, pady=(8, 14), sticky="ew")
        self.geometry(f"+{master.winfo_rootx() + 60}+{master.winfo_rooty() + 60}")
        self.after(200, self.lift)

    def _pick(self, color):
        self._on_pick(color)
        self.destroy()

    def _custom(self):
        _rgb, chosen = colorchooser.askcolor(color=self._current, parent=self,
                                             title=i18n.tr("Свой оттенок…"))
        if chosen:
            self._pick(theme.normalize(chosen))


class ScanJob:
    """Всё, что относится к одному скану (чтобы отменённый не мешал новому)."""

    def __init__(self, totals):
        self.cancel = threading.Event()
        self.prefetch = {}
        self.slow = []                            # (slug, секунд) медленных запросов
        self.totals = totals

    def check(self):
        if self.cancel.is_set():
            raise market_api.Cancelled()


# ------------------------------------------------------------ Главное окно
class MainWindow(ctk.CTk):
    def __init__(self, items, startup_warnings=None):
        super().__init__()
        self.title("Warframe: OCR Price Checker")
        self.geometry("800x620+420+60")
        self.matcher = matcher.Matcher(items)
        self.ducats = database.load_ducats()      # slug -> дукаты
        self.base_color = theme.load_base()
        self.pal = theme.build_palette(self.base_color)
        self.updating = False
        self.busy = False
        self.q = queue.Queue()
        self.job = None                           # текущий скан
        self._local = threading.local()           # какой скан выполняет этот поток
        self._ocr_lock = threading.Lock()         # распознавание — строго по одному
        self.settings = settings.load()
        market_api.set_rate(self.settings["rps"])
        self._copy_buttons = []                   # кнопки «Копировать» внутри вывода
        self.totals = {}                          # slug -> (мин, медиана, топ-5) для общего итога

        self._build_ui()
        self.bind("<Escape>", self.stop_scan)

        # Ctrl+V: латинская и русская раскладки (keycode 86 = клавиша V в Windows)
        self.bind("<Control-v>", self.on_paste)
        self.bind("<Control-V>", self.on_paste)
        self.bind("<Control-Key>", self._on_ctrl_key)
        self.bind("<Button-1>", self._on_click, add="+")
        tb = self.textbox._textbox
        tb.bind("<Key>", self._on_text_key)
        tb.bind("<<Paste>>", lambda e: "break")
        tb.tag_bind("link", "<Button-1>", self._on_output_link)
        tb.tag_bind("link", "<Enter>", lambda e: tb.config(cursor="hand2"))
        tb.tag_bind("link", "<Leave>", lambda e: tb.config(cursor=""))

        self.notes = NotesWindow(self, self.pal)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.apply_palette()

        for w in (startup_warnings or []):
            self._insert(w + "\n", "warn")
        self._insert("Готов к работе. Вставьте скриншот через Ctrl+V.\n", "info")
        self.focus_set()
        self.after(100, self._poll)
        threading.Thread(target=self._warmup, daemon=True).start()
        if not database.is_synced():
            self._insert("Первый запуск: загружаю полный список предметов Market...\n", "info")
            self.after(500, self.update_db)
        elif not database.has_ducats():           # база от версии без дукатов — обновим один раз
            self._insert("Обновляю базу: добавляю дукаты...\n", "info")
            self.after(500, self.update_db)

    def report_callback_exception(self, exc, value, tb):
        """Ошибки интерфейса не теряются (в main.pyw нет консоли): пишем в окно и error.log."""
        try:
            with open(os.path.join(config.BASE_DIR, "error.log"), "a", encoding="utf-8") as f:
                f.write("".join(traceback.format_exception(exc, value, tb)))
            self._insert(f"Непредвиденная ошибка: {value}\n", "err")
        except Exception:
            pass

    # --- построение окна (сетка прежняя)
    def _build_ui(self):
        self.header = ctk.CTkFrame(self, corner_radius=12, height=40, border_width=1)
        self.header.pack(fill="x", padx=12, pady=(12, 8))
        self.header.pack_propagate(False)
        self.palette_btn = ctk.CTkButton(self.header, text=i18n.tr("Палитра"), width=90, height=26,
                                         command=self.open_palette)
        self.palette_btn.pack(side="right", padx=(6, 8), pady=6)
        self.hint = ctk.CTkLabel(self.header, text=i18n.tr(INSTRUCTION),
                                 font=(UI_FONT, 15, "bold"), fg_color="transparent")
        self.hint.pack(side="left", fill="both", expand=True, padx=(16, 4), pady=5)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=12)
        for col in range(4):
            bar.grid_columnconfigure(col, weight=1, uniform="btn")
        opts = dict(height=36)

        def button(text, command, column):
            b = ctk.CTkButton(bar, text=i18n.tr(text), command=command, **opts)
            b.grid(row=0, column=column, padx=3, sticky="ew")
            return b

        self.paste_btn = button("Вставить из буфера", self.on_paste, 0)
        self.update_btn = button("Обновить базу", self.update_db, 1)
        self.copy_btn = button("Копировать всё", self.copy_all, 2)
        self.clear_btn = button("Очистить", self.clear, 3)
        self._buttons = [self.paste_btn, self.update_btn, self.copy_btn, self.clear_btn,
                         self.palette_btn]
        self.append_var = ctk.BooleanVar(value=False)
        self.switch = ctk.CTkSwitch(bar, text=i18n.tr("Копить результаты (не очищать между сканами)"),
                                    variable=self.append_var)
        self.switch.grid(row=1, column=0, columnspan=2, padx=3, pady=(10, 0), sticky="w")
        self.sort_var = ctk.BooleanVar(value=False)
        self.sort_switch = ctk.CTkSwitch(bar, text=i18n.tr("Сначала дорогие"), variable=self.sort_var)
        self.sort_switch.grid(row=1, column=2, padx=3, pady=(10, 0), sticky="e")
        self.lang_btn = ctk.CTkSegmentedButton(bar, values=["RU", "EN"], width=90,
                                               command=self._on_lang_change)
        self.lang_btn.set(i18n.LANG.upper())
        self.lang_btn.grid(row=1, column=3, padx=3, pady=(10, 0), sticky="e")

        speed = ctk.CTkFrame(bar, fg_color="transparent")
        speed.grid(row=2, column=0, columnspan=4, padx=3, pady=(10, 0), sticky="ew")
        self.stop_btn = ctk.CTkButton(speed, text=i18n.tr("Стоп (Esc)"), command=self.stop_scan,
                                      width=130, height=30, state="disabled")
        self.stop_btn.pack(side="right")

        def choice(text, values, current, command):
            label = ctk.CTkLabel(speed, text=i18n.tr(text))
            label.pack(side="left", padx=(0, 6))
            menu = ctk.CTkOptionMenu(speed, values=[f"{v:g}" for v in values], width=70,
                                     command=command)
            menu.set(f"{current:g}")
            menu.pack(side="left", padx=(0, 18))
            return label, menu

        self.rps_label, self.rps_menu = choice(
            "Запросов в секунду:", config.RPS_CHOICES, self.settings["rps"], self._on_rps)
        self.workers_label, self.workers_menu = choice(
            "Одновременно:", config.WORKER_CHOICES, self.settings["workers"], self._on_workers)

        self.textbox = ctk.CTkTextbox(self, wrap="word", font=(MONO_FONT, 14))
        self.textbox.pack(fill="both", expand=True, padx=12, pady=12)

    # --- палитра
    def open_palette(self):
        PaletteDialog(self, self.pal, self.base_color, self.set_base_color)

    def set_base_color(self, color):
        self.base_color = theme.normalize(color)
        theme.save_base(self.base_color)          # запоминаем до следующего запуска
        self.pal = theme.build_palette(self.base_color)
        self.apply_palette()

    def apply_palette(self):
        """Раскрашивает все слои интерфейса по текущей палитре."""
        pal = self.pal
        self.configure(fg_color=pal["bg"])
        self.header.configure(fg_color=pal["card"], border_color=pal["border"])
        self.hint.configure(text_color=pal["text"])
        for b in self._buttons:
            b.configure(fg_color=pal["button"], hover_color=pal["button_hover"],
                        text_color=pal["text"], border_color=pal["button_border"],
                        border_width=1, corner_radius=10)
        for sw in (self.switch, self.sort_switch):
            sw.configure(text_color=pal["text"], fg_color=pal["track"],
                         progress_color=pal["accent"], button_color=pal["knob"],
                         button_hover_color=pal["knob_hover"])
        self.lang_btn.configure(fg_color=pal["button"], selected_color=pal["accent"],
                                selected_hover_color=pal["accent_hover"],
                                unselected_color=pal["button"],
                                unselected_hover_color=pal["button_hover"], text_color=pal["text"])
        self.stop_btn.configure(fg_color=pal["button"], hover_color=pal["button_hover"],
                                text_color=pal["text"], border_color=pal["button_border"],
                                border_width=1, corner_radius=10)
        for label in (self.rps_label, self.workers_label):
            label.configure(text_color=pal["text"])
        for menu in (self.rps_menu, self.workers_menu):
            menu.configure(fg_color=pal["button"], button_color=pal["button"],
                           button_hover_color=pal["button_hover"], text_color=pal["text"],
                           dropdown_fg_color=pal["card"], dropdown_text_color=pal["text"],
                           dropdown_hover_color=pal["button_hover"])
        _style_text_widget(self.textbox, pal)
        self._configure_tags()
        for b in self._copy_buttons:
            self._style_copy_button(b)
        if getattr(self, "notes", None) is not None:
            self.notes.apply_palette(pal)

    def _configure_tags(self):
        pal, tb = self.pal, self.textbox._textbox
        tb.tag_config("info", foreground=pal["muted"])
        tb.tag_config("ok", foreground=pal["ok"])
        tb.tag_config("warn", foreground=pal["warn"])
        tb.tag_config("err", foreground=pal["err"])
        tb.tag_config("head", foreground=pal["head"])
        tb.tag_config("link", foreground=pal["link"], underline=True)
        tb.tag_config("card", background=pal["item_card"])
        tb.tag_config("badge", background=pal["badge_bg"], foreground=pal["badge_fg"],
                      font=(MONO_FONT, 14, "bold"))
        tb.tag_raise("badge")                     # плашка поверх фона карточки
        tb.tag_raise("sel")                       # выделение всегда сверху

    def _style_copy_button(self, btn):
        pal = self.pal
        btn.configure(bg=pal["accent"], fg=pal["text"], activebackground=pal["accent_hover"],
                      activeforeground=pal["text"])

    # --- служебное
    def close(self):
        try:
            self.notes.save()
        except Exception:
            pass
        self.destroy()

    def _on_ctrl_key(self, event):
        if event.keycode == KEY_V:
            return self.on_paste()

    def _on_click(self, event):
        # клик по тексту не должен отбирать фокус (иначе нельзя выделять и копировать)
        if event.widget is not self.textbox._textbox:
            self.focus_set()

    def _on_output_link(self, event):
        url = _url_at(self.textbox._textbox, event)
        if url:
            webbrowser.open(url)

    def _on_text_key(self, event):
        """Поле только для чтения: копировать можно, печатать нельзя.
        Работает на любой раскладке (по коду клавиши Windows)."""
        tb = self.textbox._textbox
        ctrl = bool(event.state & CTRL_MASK)
        if ctrl and event.keycode == KEY_V:       # Ctrl+V -> скан буфера
            self.on_paste()
            return "break"
        if ctrl and event.keycode == KEY_C:
            try:
                _clipboard_set(self, tb.get("sel.first", "sel.last"))
            except tk.TclError:                   # ничего не выделено
                pass
            return "break"
        if ctrl and event.keycode == KEY_A:
            tb.tag_add("sel", "1.0", "end-1c")
            return "break"
        if event.keysym in NAV_KEYS:
            return None
        return "break"

    def _copy_text(self, text):
        _clipboard_set(self, text)
        self._flash_warning("Скопировано в буфер обмена")

    def copy_all(self):
        self._copy_text(self.textbox._textbox.get("1.0", "end-1c"))

    def clear(self):
        self.totals = {}                          # новый словарь: старый скан пишет в старый
        for b in self._copy_buttons:              # не оставляем «осиротевшие» кнопки
            b.destroy()
        self._copy_buttons.clear()
        self.textbox._textbox.delete("1.0", "end")

    # --- вывод в текстовое поле
    def _insert(self, text, tag=None, card=False):
        tb = self.textbox._textbox
        follow = tb.yview()[1] >= 0.98            # следим за концом, только если вы и так внизу
        tags = tuple(t for t in (tag, "card" if card else None) if t)
        tb.insert("end", i18n.tr(text), tags)
        if follow:
            tb.see("end")

    def _insert_copy_button(self, text, card=True):
        tb = self.textbox._textbox
        follow = tb.yview()[1] >= 0.98
        copy = i18n.tr(text)
        btn = tk.Button(tb, text=i18n.tr("Копировать"), command=lambda: self._copy_text(copy),
                        relief="flat", bd=0, padx=10, pady=2, cursor="hand2", font=(UI_FONT, 9))
        self._style_copy_button(btn)
        self._copy_buttons.append(btn)
        start = tb.index("end-1c")
        tb.window_create("end", window=btn)
        tb.insert("end", "\n")
        if card:
            tb.tag_add("card", start, "end-1c")
        if follow:
            tb.see("end")

    def _on_lang_change(self, value):
        i18n.set_lang(value)
        self.apply_language()

    def apply_language(self):
        self.hint.configure(text=i18n.tr(INSTRUCTION))
        self.paste_btn.configure(text=i18n.tr("Вставить из буфера"))
        if not self.updating:
            self.update_btn.configure(text=i18n.tr("Обновить базу"))
        self.copy_btn.configure(text=i18n.tr("Копировать всё"))
        self.clear_btn.configure(text=i18n.tr("Очистить"))
        self.palette_btn.configure(text=i18n.tr("Палитра"))
        self.switch.configure(text=i18n.tr("Копить результаты (не очищать между сканами)"))
        self.sort_switch.configure(text=i18n.tr("Сначала дорогие"))
        self.stop_btn.configure(text=i18n.tr("Стоп (Esc)"))
        self.rps_label.configure(text=i18n.tr("Запросов в секунду:"))
        self.workers_label.configure(text=i18n.tr("Одновременно:"))
        self.notes.title(i18n.tr("Блокнот"))

    # --- настройки скорости
    def _on_rps(self, value):
        self.settings["rps"] = float(value)
        market_api.set_rate(self.settings["rps"])   # действует сразу
        settings.save(self.settings)

    def _on_workers(self, value):
        self.settings["workers"] = int(value)       # со следующего скана
        settings.save(self.settings)

    # --- остановка скана
    def _set_busy(self, busy):
        self.busy = busy
        self.stop_btn.configure(state="normal" if busy else "disabled")

    def stop_scan(self, _event=None):
        if not self.busy or self.job is None:
            return
        self.job.cancel.set()
        self._set_busy(False)
        self.hint.configure(text=i18n.tr(INSTRUCTION), text_color=self.pal["text"])
        self._insert("Остановлено.\n", "warn")

    def _put(self, *msg):
        self.q.put((getattr(self._local, "job", None), msg))

    def _flash_warning(self, text):
        self.hint.configure(text=i18n.tr(text), text_color=self.pal["warn"])
        self.after(3000, lambda: self.hint.configure(text=i18n.tr(INSTRUCTION),
                                                     text_color=self.pal["text"]))

    # --- очередь сообщений из фоновых потоков (GUI трогаем только здесь)
    def _poll(self):
        try:
            while True:
                job, (kind, *rest) = self.q.get_nowait()
                if job is not None and job.cancel.is_set():
                    continue                      # остатки отменённого скана не выводим
                if kind == "text":
                    self._insert(*rest)
                elif kind == "parts":             # одна строка из нескольких кусков (цена + плашка)
                    parts, card = rest
                    for text, tag in parts:
                        self._insert(text, tag, card)
                elif kind == "link":
                    url, card = rest
                    self._insert(url, "link", card)
                    self._insert("\n", None, card)
                elif kind == "copybtn":
                    self._insert_copy_button(*rest)
                elif kind == "progress":          # «Получаю цены: 7/24» в шапке
                    done, total = rest
                    self.hint.configure(
                        text=f"{i18n.tr('Получаю цены')}: {done}/{total}" if total else i18n.tr(INSTRUCTION),
                        text_color=self.pal["text"])
                elif kind == "busy":
                    self._set_busy(rest[0])
                elif kind == "updating":
                    self.updating = rest[0]
                    self.update_btn.configure(
                        state="disabled" if rest[0] else "normal",
                        text=i18n.tr("Загрузка...") if rest[0] else i18n.tr("Обновить базу"))
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _log(self, text, tag=None, card=False):
        self._put("text", text + "\n", tag, card)

    # --- обработка Ctrl+V
    def on_paste(self, _event=None):
        try:
            img = ocr_engine.grab_image()
        except Exception as e:
            img = None
            self._insert(f"Ошибка чтения буфера: {e}\n", "err")
        if img is None:
            self._flash_warning("В буфере нет изображения!")
            self._insert(f"[{datetime.now():%H:%M:%S}] В буфере обмена нет изображения. "
                         "Сделайте скриншот через Win+Shift+S.\n", "warn")
            return "break"
        if self.busy and self.job is not None:
            self.job.cancel.set()                 # новый скриншот прерывает старый скан
        if not self.append_var.get():
            self.clear()
        self.job = ScanJob(self.totals)
        self._set_busy(True)
        threading.Thread(target=self._worker, args=(self.job, img, self.sort_var.get()),
                         daemon=True).start()
        return "break"

    # --- фоновый поток
    def _worker(self, job, img, sort_desc=False):
        self._local.job = job
        locked = False
        try:
            self._log(f"[{datetime.now():%H:%M:%S}] Распознаю текст...", "info")
            # если прошлый (отменённый) скан ещё распознаёт картинку — ждём его
            while not self._ocr_lock.acquire(timeout=0.1):
                job.check()
            locked = True
            job.check()
            t0 = time.monotonic()
            labels = ocr_engine.extract_labels(img)
            job.check()
            self._log(f"Распознавание заняло {time.monotonic() - t0:.1f} с", "info")
            if ocr_engine.last_note:
                self._log(ocr_engine.last_note, "warn")
            self._log(f"Движок: {ocr_engine.last_engine}", "info")
            if not labels:  # запасной вариант: обычное распознавание целиком
                cleaned = ocr_engine.clean_text(ocr_engine.extract_text(img))
                labels = [[ln] for ln in cleaned.splitlines()]
            if not labels:
                self._log("Текст не распознан. Попробуйте выделить область крупнее.", "warn")
                return
            self._log("Распознанный текст:", "head")
            self._log("\n".join(" ".join(l) for l in labels) + "\n", "info")

            job.check()
            matches, unmatched = self.matcher.find_labels(labels)
            if any(len(u) >= 10 for u in unmatched) and ocr_engine.last_engine == "rapidocr":
                self._log("Часть надписей не распознана — пробую ещё раз (другой масштаб и контраст)...",
                          "info")
                try:
                    m2, u2 = self.matcher.find_labels(ocr_engine.extract_labels(img, variant=1))
                    have = {m["slug"] for m in matches}
                    covered = [matcher.source_tokens(m["source"]) for m in matches]
                    extra = [m for m in m2 if m["slug"] not in have and not any(
                        matcher.is_fragment_of(matcher.source_tokens(m["source"]), c) for c in covered)]
                    if extra:
                        matches = matches + extra
                        self._log(f"Во втором проходе найдено ещё: {len(extra)}", "ok")
                    if len([u for u in u2 if len(u) >= 10]) < len([u for u in unmatched if len(u) >= 10]):
                        unmatched = u2
                except Exception as e:
                    self._log(f"Второй проход не удался: {e}", "warn")
            job.check()
            self._ocr_lock.release()              # дальше только сеть
            locked = False
            unmatched = [u for u in unmatched if len(u) >= 10]
            if unmatched:
                self._log("Не найдено в базе (пропущено):", "warn")
                self._log("\n".join("  - " + u for u in unmatched) + "\n", "warn")
            if not matches:
                self._log("Предметы из базы не найдены. Попробуйте выделить область точнее "
                          "или нажмите «Обновить базу».", "warn")
                return
            # цены запрашиваем параллельно (сколько потоков — в настройках; частоту держит market_api),
            # а выводим по порядку — как только очередной предмет готов
            self._log(f"Запрашиваю цены: {len(matches)} предм....", "info")
            t_prices = time.monotonic()
            pool = ThreadPoolExecutor(max_workers=self.settings["workers"])
            try:
                for m in matches:
                    job.prefetch[m["slug"]] = pool.submit(
                        self._fetch_limited, job, m["slug"])
                # «Сначала дорогие»: ждём все цены и выводим от дорогих к дешёвым
                order = self._by_price_desc(job, matches) if sort_desc else matches
                for i, m in enumerate(order, 1):
                    self._report(job, m)
                    if not sort_desc:
                        self._put("progress", i, len(matches))
            finally:
                # не ждём зависшие запросы, а ещё не начатые — отменяем
                pool.shutdown(wait=False, cancel_futures=True)
                job.prefetch = {}
                self._put("progress", 0, 0)
            self._print_total(job, matches)
            self._log(f"Цены получены за {time.monotonic() - t_prices:.1f} с", "info")
            if job.slow:
                self._log("Медленные запросы Market:\n" + "\n".join(
                    f"  {slug} : {took:.0f} с" for slug, took in job.slow), "warn")
            self._log(f"Готово за {time.monotonic() - t0:.1f} с", "info")
        except market_api.Cancelled:
            pass
        except pytesseract.TesseractNotFoundError:
            self._log("Tesseract не найден. Установите его и проверьте путь "
                      "TESSERACT_CMD в config.py.", "err")
        except pytesseract.TesseractError as e:
            self._log(f"Ошибка Tesseract: {e}", "err")
            self._log("Проверьте, что установлен русский язык (rus), а если вы клали "
                      "rus.traineddata в папку tessdata — что файл не повреждён.", "warn")
        except Exception as e:
            self._log(f"Непредвиденная ошибка: {e}", "err")
        finally:
            if locked:
                self._ocr_lock.release()
            self._put("busy", False)

    def _fetch_limited(self, job, slug):
        """Запрос цен; паузу между запросами держит market_api."""
        started = time.monotonic()
        try:
            return market_api.fetch_orders(slug, cancel=job.cancel)
        finally:
            took = time.monotonic() - started
            if took > SLOW_REQUEST_SECONDS:
                job.slow.append((slug, took))

    def _get_orders(self, job, slug):
        fut = job.prefetch[slug]
        while not wait([fut], timeout=0.1).done:    # ждём, но следим за «Стоп»
            job.check()
        job.check()
        return fut.result()

    def _by_price_desc(self, job, matches):
        """Предметы от дорогих к дешёвым по медиане цены (как в общем итоге).
        Предметы без цены остаются в конце в прежнем порядке."""
        def median(m):
            try:
                orders = self._get_orders(job, m["slug"])      # ждём ответ; ошибки покажет _report
            except market_api.MarketError:
                return None
            for _label, rank in _variants(orders):
                stats = market_api.analyze(orders, rank)
                if stats:
                    return stats["median"]
            return None

        priced = []
        for i, m in enumerate(matches, 1):
            priced.append((median(m), m))
            self._put("progress", i, len(matches))
        return [m for _p, m in sorted(priced, key=lambda x: (x[0] is None, -(x[0] or 0)))]

    def _report(self, job, m):
        """Блок одного предмета: заголовок, цены (+ плашка дукатов), ссылка, кнопка «Копировать»."""
        slug, name = m["slug"], i18n.item_name(m)
        block = []                                # то же самое текстом — для кнопки «Копировать»

        def emit(text, tag=None):
            block.append(text)
            self._log(text, tag, card=True)

        def emit_price(text, ducats=None):
            """Строка цены; рядом с ней — компактная плашка «[N дукатов]»."""
            if not ducats:
                return emit(text, "ok")
            badge = i18n.ducats_text(ducats)
            block.append(f"{text}  {badge}")
            self._put("parts", [(text, "ok"), ("  ", None), (f" {badge} ", "badge"),
                                  ("\n", None)], True)

        def finish(url=None):
            if url:
                block.append(url)
                self._put("link", url, True)
            self._put("copybtn", "\n".join(block), True)

        self._log("-" * 46, "info")
        pct = f"  (совпадение {m['score']:.0%})" if m["score"] < 0.995 else ""
        emit(f"{name}  [{slug}]{pct}", "head")
        emit(f"  по надписи: «{m['source']}»", "info")
        left = m.get("leftover")
        if left:
            emit("  ВНИМАНИЕ: в надписи остались слова «" + " ".join(left) +
                 "» — возможно, это другой предмет, цена может быть неверной.", "warn")
            sug = self.matcher.suggest(name, left)
            if sug:
                emit("  Похожие в базе: " + "; ".join(sug), "warn")
        try:
            orders = self._get_orders(job, slug)
        except market_api.ItemNotFound:
            emit("Предмет не найден на Market (404).", "warn")
            return finish()
        except market_api.MarketError as e:
            emit(str(e), "err")
            return finish()

        ducats = self.ducats.get(slug)
        for label, rank in _variants(orders):   # у модов — ранг 0 и максимальный
            stats = market_api.analyze(orders, rank)
            if label:
                emit(f"  [{label}]", "head")
            if stats is None:
                emit("  Нет активных продавцов в игре (ingame).", "warn")
                continue
            emit_price(f"  Минимальная цена : {stats['min']:g} pl", ducats)
            ducats = None                         # плашка — один раз, у первой цены предмета
            emit(f"  Медиана          : {stats['median']:g} pl", "ok")
            emit(f"  Среднее (топ-{stats['top_n']})  : {stats['avg_top']:.1f} pl", "ok")
            emit(f"  Продавцов ingame : {stats['count']}", "info")
            # в общий итог идёт первый вариант (у модов — ранг 0)
            job.totals.setdefault(slug, (stats["min"], stats["median"], stats["avg_top"]))
        finish(market_api.item_url(slug))

    def _print_total(self, job, matches):
        t = job.totals
        if not t:
            return
        lines = [f"ИТОГО за {len(t)} предм.:",
                 f"  по минимуму : {sum(v[0] for v in t.values()):g} pl",
                 f"  по медиане  : {sum(v[1] for v in t.values()):g} pl",
                 f"  по топ-5    : {sum(v[2] for v in t.values()):.1f} pl"]
        ducats = sum(self.ducats.get(slug, 0) for slug in t)
        if ducats:
            lines.append(f"  дукатов     : {ducats}")
        skipped = [m for m in matches if m["slug"] not in t]
        if skipped:
            lines.append(f"  (без цены: {len(skipped)})")
        self._log("=" * 46, "info")
        self._log("\n".join(lines) + "\n", "ok")
        self._put("copybtn", "\n".join(lines), False)

    # --- обновление базы предметов
    def update_db(self):
        if self.updating:
            return
        self._put("updating", True)
        self.updating = True
        self._log("Загружаю список предметов с Warframe.Market...", "info")
        threading.Thread(target=self._update_worker, daemon=True).start()

    def _update_worker(self):
        try:
            rows = market_api.fetch_all_items("ru")
            database.bulk_upsert(rows)
            items = database.load_items()
            self.matcher = matcher.Matcher(items)
            self.ducats = database.load_ducats()
            self._log(f"База обновлена: {len(items)} предметов.", "ok")
        except market_api.MarketError as e:
            self._log(f"Не удалось обновить базу: {e}", "err")
        except Exception as e:
            self._log(f"Ошибка обновления базы: {e}", "err")
        finally:
            self._put("updating", False)

    def _warmup(self):
        self._log(ocr_engine.warm_up(), "info")
