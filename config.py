"""Глобальные настройки приложения."""
import os
import sys

# в собранном exe файлы данных (база, заметки) лежат рядом с exe, а не во временной папке
BASE_DIR = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "items.db")
NOTES_PATH = os.path.join(BASE_DIR, "notes.txt")

# --- OCR ---
TESSERACT_CMD = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
# Только русский распознаётся заметно чище, чем "rus+eng" (английская модель
# подсовывает мусорные слова). Для англоязычного клиента игры поставьте "eng".
# Движок распознавания: "auto" (RapidOCR, а если он не установлен — Tesseract),
# "rapidocr" или "tesseract".
OCR_ENGINE = "auto"
OCR_LANG = "rus"
# Необязательно: положите rus.traineddata из tessdata_best в папку tessdata рядом
# с программой — точность распознавания станет выше. Папка подхватится сама.


def _short_path(path):
    """Windows: путь с кириллицей -> короткий ASCII-путь (Tesseract плохо читает юникод)."""
    if os.name != "nt" or path.isascii():
        return path
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024)
        return buf.value if n else path
    except Exception:
        return path


_best = os.path.join(BASE_DIR, "tessdata")
if os.path.exists(os.path.join(_best, "rus.traineddata")):
    # через переменную окружения: так нет проблем с кавычками и пробелами в пути
    os.environ["TESSDATA_PREFIX"] = _short_path(_best)

# --- Warframe.Market ---
# Основное API — v2; если оно недоступно, программа пробует v1
API_V2 = "https://api.warframe.market/v2"
API_V1 = "https://api.warframe.market/v1"  # запасной вариант
SITE_BASE = "https://warframe.market/items"
HEADERS = {
    # Правила Warframe.Market: честно называть свою программу и НЕ притворяться браузером.
    # Желательно добавить ссылку: "WFClipboardPriceChecker/1.2 (+https://github.com/ВАШ_НИК/репозиторий)"
    "User-Agent": "WFClipboardPriceChecker/1.2",
    "Platform": "pc",
    "Language": "en",
    "Crossplay": "true",
    "Accept": "application/json",
}
REQUEST_TIMEOUT = 5      # секунд
# Значения по умолчанию; меняются в окне программы (сохраняются в settings.json)
REQUESTS_PER_SECOND = 2.5  # лимит API — не больше 3 в секунду
PRICE_WORKERS = 3          # сколько запросов могут ждать ответа одновременно
RPS_CHOICES = (1.0, 1.5, 2.0, 2.5, 3.0)
WORKER_CHOICES = (1, 2, 3, 4, 5)
TOP_N_AVG = 5             # сколько самых дешёвых лотов усреднять

# --- Сопоставление названий ---
FUZZY_CUTOFF = 0.85
