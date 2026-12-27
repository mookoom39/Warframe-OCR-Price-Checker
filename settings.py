"""Настройки скорости запросов: хранятся в settings.json рядом с программой."""
import json
import os

import config

_PATH = os.path.join(config.BASE_DIR, "settings.json")


def load():
    values = {"rps": config.REQUESTS_PER_SECOND, "workers": config.PRICE_WORKERS}
    try:
        with open(_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        if saved.get("rps") in config.RPS_CHOICES:
            values["rps"] = saved["rps"]
        if saved.get("workers") in config.WORKER_CHOICES:
            values["workers"] = saved["workers"]
    except (OSError, ValueError, AttributeError, TypeError):
        pass                                    # нет файла или он испорчен
    return values


def save(values):
    try:
        with open(_PATH, "w", encoding="utf-8") as f:
            json.dump(values, f)
    except OSError:
        pass
