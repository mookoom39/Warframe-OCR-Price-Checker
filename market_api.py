"""Клиент Warframe.Market (публичное API v2, при ошибке доступа — v1)."""
import statistics
import threading
import time
import requests

import config


class MarketError(Exception):
    pass


class MarketHTTPError(MarketError):
    """Сервер ответил, но с кодом ошибки (можно попробовать запасное API)."""


class ItemNotFound(MarketError):
    pass


class Cancelled(Exception):
    """Пользователь нажал «Стоп»."""


_session = requests.Session()             # одно соединение на много запросов
_rate_lock = threading.Lock()
_next_slot = 0.0
_interval = 1 / config.REQUESTS_PER_SECOND


def set_rate(per_second):
    global _interval
    _interval = 1 / min(max(float(per_second), 0.5), 3.0)


def _pause(seconds, cancel):
    if cancel is None:
        time.sleep(seconds)
    elif cancel.wait(seconds):
        raise Cancelled()


def _throttle(cancel):
    """Общая очередь: ВСЕ запросы (и повторы, и v1) стартуют не чаще лимита."""
    global _next_slot
    while True:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        with _rate_lock:
            now = time.monotonic()
            wait = _next_slot - now
            if wait <= 0:
                _next_slot = now + _interval
                return
        _pause(min(wait, 0.1), cancel)


def item_url(slug: str) -> str:
    return f"{config.SITE_BASE}/{slug}"


def _get_json(url, headers=None, timeout=None, cancel=None):
    resp = None
    for attempt in range(3):          # до 3 попыток при таймауте/обрыве
        # Зависший запрос лучше быстро повторить: ждём 5, затем 8 и 12 секунд
        wait = timeout or config.REQUEST_TIMEOUT * (1, 1.6, 2.4)[attempt]
        _throttle(cancel)
        try:
            resp = _session.get(url, headers=headers or config.HEADERS, timeout=wait)
            if resp.status_code in (429, 509) and attempt < 2:
                _pause(1.0 * (attempt + 1), cancel)      # сервер просит притормозить
                continue
            break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if attempt == 2:
                if isinstance(e, requests.exceptions.Timeout):
                    raise MarketError("Таймаут: сервер Warframe.Market не ответил вовремя.")
                raise MarketError("Нет соединения с интернетом или сервер недоступен.")
            _pause(0.3, cancel)
        except requests.exceptions.RequestException as e:
            raise MarketError(f"Ошибка сети: {e}")

    code = resp.status_code
    if code == 404:
        raise ItemNotFound(url)
    # 403 и 429 — это отказ, а не поломка v2: запрос в v1 только добавил бы нагрузку
    if code in (429, 509):
        raise MarketError("Слишком много запросов (429). Подождите пару секунд.")
    if code == 403:
        raise MarketError("Сервер вернул HTTP 403 (доступ запрещён). Возможно, "
                              "блокировка защиты сайта: попробуйте позже, другую сеть или VPN.")
    if code != 200:
        raise MarketHTTPError(f"Сервер вернул HTTP {code}.")
    try:
        return resp.json()
    except ValueError:
        raise MarketError("Неожиданный формат ответа API.")


def _orders_from(data):
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):                 # v2
            return data["data"]
        payload = data.get("payload")                          # v1
        if isinstance(payload, dict) and isinstance(payload.get("orders"), list):
            return payload["orders"]
    raise MarketError("Неожиданный формат ответа API.")


def _ducats(value):
    """Дукаты из ответа API: целое > 0 или None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _items_from(data, language):
    """[(название, slug, дукаты)] из ответа API v2 или v1."""
    out = []
    if isinstance(data, dict) and isinstance(data.get("data"), list):       # v2
        for it in data["data"]:
            i18n = it.get("i18n") or {}
            entry = i18n.get(language) or i18n.get("ru") or i18n.get("en") or {}
            if entry.get("name") and it.get("slug"):
                out.append((entry["name"], it["slug"], _ducats(it.get("ducats"))))
        return out
    payload = data.get("payload") if isinstance(data, dict) else None        # v1
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        for it in payload["items"]:
            if it.get("item_name") and it.get("url_name"):
                out.append((it["item_name"], it["url_name"], None))
        return out
    raise MarketError("Неожиданный формат списка предметов.")


def _v2_or_v1(call_v2, call_v1, keep_not_found=False):
    """Основной запрос к API v2; если сайт ответил ошибкой — пробуем v1."""
    try:
        return call_v2()
    except MarketHTTPError as first:
        try:
            return call_v1()
        except ItemNotFound:
            if keep_not_found:
                raise
            raise first
        except MarketError:
            raise first


def fetch_orders(slug: str, cancel=None) -> list:
    return _v2_or_v1(
        lambda: _orders_from(_get_json(f"{config.API_V2}/orders/item/{slug}", cancel=cancel)),
        lambda: _orders_from(_get_json(f"{config.API_V1}/items/{slug}/orders", cancel=cancel)),
        keep_not_found=True,
    )


def fetch_all_items(language: str = "ru"):
    """Полный список предметов Market: [(название на языке, slug, дукаты), ...]."""
    headers = dict(config.HEADERS)
    headers["Language"] = language
    return _v2_or_v1(
        lambda: _items_from(_get_json(f"{config.API_V2}/items", headers, 30), language),
        lambda: _items_from(_get_json(f"{config.API_V1}/items", headers, 30), language),
    )


# ---------- анализ ----------
def _otype(o):
    return o.get("type") or o.get("order_type")


def _rank(o):
    r = o.get("rank")
    return o.get("mod_rank") if r is None else r


def ranks_of(orders: list):
    """Для модов/арканов: отсортированный список рангов, иначе []."""
    return sorted({_rank(o) for o in orders if _rank(o) is not None})


def analyze(orders: list, rank=None):
    """Фильтр: sell + ingame (+ранг). Возвращает статистику или None."""
    prices = sorted(
        o["platinum"]
        for o in orders
        if _otype(o) == "sell"
        and o.get("visible", True)
        and (o.get("user") or {}).get("status") == "ingame"
        and isinstance(o.get("platinum"), (int, float))
        and (rank is None or _rank(o) == rank)
    )
    if not prices:
        return None
    top = prices[: config.TOP_N_AVG]
    return {
        "count": len(prices),
        "min": prices[0],
        "median": statistics.median(prices),
        "avg_top": sum(top) / len(top),
        "top_n": len(top),
    }
