# Карта проекта

## Как идут данные
Ctrl+V → gui.py → ocr_engine.py (картинка → подписи) → matcher.py (подписи → предметы из items.db)
→ market_api.py (запросы цен, лимит скорости) → gui.py (вывод и общий итог)

## Файлы
| Файл | Что делает |
|---|---|
| main.pyw / main.py | запуск (без консоли / с консолью), проверка Tesseract |
| gui.py | окно, кнопки, «Стоп», настройки скорости, блокнот, палитра, вывод |
| ocr_engine.py | буфер обмена, RapidOCR и Tesseract, сборка слов в подписи |
| matcher.py | нечёткий поиск предметов по названию |
| market_api.py | запросы к Warframe.Market v2 (v1 запасной), лимит, подсчёт цен |
| database.py | SQLite: названия, slug, дукаты |
| config.py | адреса, заголовки (User-Agent), таймауты, значения по умолчанию |
| settings.py | сохранение настроек скорости в settings.json |
| i18n.py | перевод RU / EN |
| theme.py | цвета интерфейса |

## Данные и служебное
| Файл | Что это |
|---|---|
| items.db | база предметов |
| notes.txt, lang.txt, theme.txt, settings.json | личные настройки и заметки |
| tessdata/ | русская модель для Tesseract |
| requirements.txt | библиотеки Python |
| WF_Price_Checker.spec | сборка .exe (PyInstaller) |
| .gitignore | что не загружать на GitHub |
| _.gitignore | похоже на лишнюю копию .gitignore |
| __pycache__/ | кэш Python, можно удалять |
| README.md | описание для GitHub |

## Где что менять
- Скорость запросов: в окне программы; пределы — config.py (RPS_CHOICES, WORKER_CHOICES)
- Имя программы для сервера: config.py → HEADERS["User-Agent"]
- Тексты и перевод: i18n.py
