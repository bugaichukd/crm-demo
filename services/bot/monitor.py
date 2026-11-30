"""Сторож сайтів: чи відповідають, і повідомлення в групу, коли ні.

Замінює окремого бота замовника (`sites/bot.py`). Той код не переносився
дослівно — на відміну від інвойсів, за ним не стоїть спільна з кимось
база чи журнал, тільки тридцять рядків навколо HTTP-запиту. Дослівне
перенесення означало б другий токен, другий цикл опитування Telegram і
другий процес поруч — заради того самого результату.

Чотири речі зроблено інакше, і кожна з них — про хибну тривогу або про
пропущену.

**Двічі поспіль, а не один раз.** Мережа кліпає. Одна невдала спроба —
це майже завжди не падіння сайту, а секунда на маршруті, і бот, який
кричить про кожну, привчає не читати його повідомлень.

**Перший цикл теж говорить.** У них після старту перша перевірка мовчала
завжди: не було з чим порівнювати. Отже сайт, який ліг під час
перезапуску, лишався непоміченим — він «завжди був такий». Тут стан «не
знаю» і стан «був живий» розрізняються, і з першого в «лежить» перехід
теж вважається падінням.

**Поки лежить — нагадує щоранку.** Одне повідомлення на початку й тиша
на три доби читаються як «саме розсмокталось». Раз на добу, а не раз на
годину: щогодинні нагадування про один мертвий сайт — це двадцять чотири
однакові рядки, з яких вісім уночі.

**Перевіряється тільки код відповіді.** Це свідомо лишилось як у них:
сторінка з написом «технічні роботи» і кодом 200 вважається живою.
Перевірка вмісту — окрема розмова, у неї свої хибні спрацювання.
"""

import asyncio
import time
from datetime import datetime
from datetime import time as dt_time
from html import escape
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from fxcore.config import settings
from fxcore.logging import get_logger

log = get_logger("bot.monitor")

# Скільки невдач поспіль вважати падінням. Два — це компроміс: одна дає
# хибні тривоги на кожному кліпанні мережі, три відкладають звістку на
# три інтервали, тобто на чверть години при типових п'яти хвилинах.
FAIL_STREAK = 2

# Нагадування, поки сайт лежить, — раз на добу, вранці (SITES_DAILY_AT).
# Щогодинні прибрано свідомо: один мертвий сайт давав би близько двадцяти
# чотирьох повідомлень на добу, вісім із них уночі, і група, яку читають
# уранці, зустрічала б людину стіною однакових рядків.

# Час у зведенні — київський, а не серверний: сервер живе в UTC, і «зведення
# о дев'ятій» приходило б о дванадцятій.
KYIV = ZoneInfo("Europe/Kyiv")


class _Site:
    """Що ми знаємо про один сайт. Пам'ять, а не база.

    Перезапуск бота обнуляє знання — і це навмисно не страшно: стан
    «не знаю» веде себе як «перевір і скажи, якщо погано», тому падіння
    після перезапуску буде помічене, а не проковтнуте.
    """

    __slots__ = ("url", "healthy", "fails", "down_since")

    def __init__(self, url: str) -> None:
        self.url = url
        self.healthy: bool | None = None   # None — ще не знаємо
        self.fails = 0
        self.down_since: float | None = None


# Сайти, додані командою /fx_site_add, лежать у налаштуваннях групи
# сторожа (tg_chats.settings), а не в .env: так новий сайт додається з
# Telegram без правки сервера й перезапуску (26.11).
EXTRA = "extra_sites"
REMOVED = "removed_sites"


def norm(url: str) -> str:
    """Одна адреса — одне написання: без «/» у кінці, зі схемою."""
    u = (url or "").strip().rstrip("/")
    if u and "://" not in u:
        u = "https://" + u
    return u


def base_urls() -> list[str]:
    """Список із налаштування SITES (.env)."""
    return [norm(u) for u in settings.sites.split(",") if u.strip()]


_extra: list[str] = []
_removed: set[str] = set()


def urls() -> list[str]:
    """Усі сайти: з .env плюс додані командою, мінус прибрані командою."""
    out: list[str] = []
    for u in base_urls() + _extra:
        if u not in out and u not in _removed:
            out.append(u)
    return out


async def reload(session=None) -> list[str]:
    """Перечитати додані й прибрані командою сайти з бази."""
    global _extra, _removed
    if not settings.sites_chat_id:
        return urls()
    from fxcore.repositories import chat as chat_repo
    if session is None:
        from fxcore.db import session_scope
        async with session_scope() as s:
            chat = await chat_repo.get_by_tg_id(s, settings.sites_chat_id)
            data = dict(chat.settings or {}) if chat else {}
    else:
        chat = await chat_repo.get_by_tg_id(session, settings.sites_chat_id)
        data = dict(chat.settings or {}) if chat else {}
    _extra = [norm(u) for u in data.get(EXTRA) or [] if u]
    _removed = {norm(u) for u in data.get(REMOVED) or [] if u}
    return urls()


def enabled() -> bool:
    return bool(settings.sites_chat_id)


async def _probe(client: httpx.AsyncClient, url: str) -> tuple[bool, str, int]:
    """Один запит. Повертає (живий, що показати людині, мілісекунди)."""
    started = time.perf_counter()
    try:
        r = await client.get(url, follow_redirects=True)
        ms = round((time.perf_counter() - started) * 1000)
        ok = 200 <= r.status_code < 400
        return ok, f"HTTP {r.status_code}", ms
    except Exception as exc:  # noqa: BLE001
        ms = round((time.perf_counter() - started) * 1000)
        # Назва класу, а не текст: у httpx текст помилки буває на три
        # рядки з адресою всередині, і в групі це нечитабельно.
        return False, type(exc).__name__, ms


def _host(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0]


def hide_keyboard() -> InlineKeyboardMarkup:
    """Кнопка, яка прибирає повідомлення."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Скрыть сообщение", callback_data="sm:x")]])


async def _say(bot: Bot, text: str) -> None:
    try:
        await bot.send_message(settings.sites_chat_id, text,
                               reply_markup=hide_keyboard())
    except Exception as exc:  # noqa: BLE001
        # Не даємо впасти сторожу через одну невдалу відправку: наступний
        # цикл спробує знову, а мовчазна смерть циклу означала б, що про
        # справжнє падіння ніхто не дізнається.
        log.error("monitor.send_failed", error=f"{type(exc).__name__}: {exc}")


async def check_all(client: httpx.AsyncClient,
                    sites: dict[str, _Site]) -> list[tuple[_Site, bool, str, int]]:
    results = await asyncio.gather(*(_probe(client, s.url) for s in sites.values()))
    return [(s, ok, detail, ms)
            for s, (ok, detail, ms) in zip(sites.values(), results)]


async def check_now() -> list[tuple[_Site, bool, str, int]]:
    """Разова перевірка на вимогу, окремим клієнтом і без пам'яті.

    Свідомо не чіпає стан фонового циклу: команда «покажи зараз» не має
    ані гасити, ані породжувати тривоги — інакше два оператори, що
    натиснули її одночасно, лишили б цикл із чужим уявленням про світ.
    """
    sites = {u: _Site(u) for u in urls()}
    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.site_timeout),
                                 headers={"User-Agent": "FX-CRM/1.0"}) as client:
        return await check_all(client, sites)


def status_text(rows: list[tuple[_Site, bool, str, int]]) -> str:
    """Тільки ті, що не відповідають. Без чисел.

    Двадцять вісім рядків, з яких двадцять вісім зелені, ніхто не читає:
    потрібне тоне в очікуваному.
    """
    dead = [(s, detail, ms) for s, ok, detail, ms in rows if not ok]
    when = f"<i>{datetime.now(KYIV):%H:%M:%S}</i>"

    if not dead:
        return f"🟢 <b>Все сайты отвечают</b>\n{when}"

    lines = ["🔴 <b>Не отвечают</b>"]
    for site, detail, ms in dead:
        lines.append(f"\n{escape(_host(site.url))}\n{escape(detail)} · {ms} мс")
    lines.append(f"\n{when}")
    return "\n".join(lines)


def _how_long(seconds: float) -> str:
    """Скільки вже лежить — словами, грубо й коротко."""
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} мин"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч"
    return f"{hours // 24} сут"


def alert_text(fell: list[tuple[_Site, str, int]],
               still: list[tuple[_Site, str, int, float]],
               rose: list[tuple[_Site, str, int]]) -> str:
    """Одне повідомлення на цикл, а не по одному на сайт.

    Сайтів двадцять вісім, і частина з них цілком може стояти в одного
    хостера. Окремі повідомлення означали б, що в день загальної аварії
    група отримає двадцять вісім сповіщень підряд, а потім ще стільки ж
    щоранку — тобто стане непридатною рівно тоді, коли потрібна.
    """
    parts: list[str] = []

    if fell or still:
        parts.append("🔴 <b>Не отвечают</b>")
        for site, detail, ms in fell:
            parts.append(f"\n{escape(_host(site.url))}\n{escape(detail)} · {ms} мс")
        for site, detail, ms, since in still:
            # Тривалість тільки в повторах: у першому повідомленні вона
            # завжди «2 мин» і лише забирає місце.
            parts.append(f"\n{escape(_host(site.url))}\n"
                         f"{escape(detail)} · {ms} мс · лежит {_how_long(since)}")

    if rose:
        if parts:
            parts.append("")
        parts.append("🟢 <b>Снова отвечают</b>")
        for site, detail, ms in rose:
            parts.append(f"\n{escape(_host(site.url))}\n{escape(detail)} · {ms} мс")

    parts.append(f"\n<i>{datetime.now(KYIV):%H:%M:%S}</i>")
    return "\n".join(parts)


def _daily_at() -> dt_time | None:
    """О котрій слати щоденне зведення. Нерозбірливе значення — не слати."""
    raw = (settings.sites_daily_at or "").strip()
    if not raw:
        return None
    try:
        hh, mm = raw.split(":")
        return dt_time(int(hh), int(mm))
    except ValueError:
        log.error("monitor.bad_daily_at", value=raw)
        return None


async def run(bot: Bot) -> None:
    """Фоновий цикл. Запускається з main.py поряд зі сторожем задач."""
    if not enabled():
        log.info("monitor.off", sites=len(urls()), chat=settings.sites_chat_id)
        return

    try:
        await reload()
    except Exception:  # noqa: BLE001
        log.exception("monitor.reload_failed")
    sites = {u: _Site(u) for u in urls()}
    log.info("monitor.start", sites=list(sites), every=settings.site_check_interval)

    daily_at = _daily_at()
    # Якщо бот піднявся вже після ранкової години, сьогоднішнє зведення
    # вважаємо відправленим. Інакше кожен перезапуск удень слав би ще
    # одне «доброго ранку» — і зведення швидко стало б шумом.
    kyiv_now = datetime.now(KYIV)
    last_daily = kyiv_now.date() if daily_at and kyiv_now.time() >= daily_at else None

    timeout = httpx.Timeout(settings.site_timeout)
    async with httpx.AsyncClient(timeout=timeout,
                                 headers={"User-Agent": "FX-CRM/1.0"}) as client:
        while True:
            try:
                # Список міг змінитись командою: нові сайти додаємо,
                # прибрані — забуваємо. Стан решти зберігається.
                try:
                    await reload()
                except Exception:  # noqa: BLE001
                    log.exception("monitor.reload_failed")
                current = urls()
                for u in current:
                    sites.setdefault(u, _Site(u))
                for u in [u for u in sites if u not in current]:
                    sites.pop(u)

                now = time.monotonic()
                fell: list[tuple[_Site, str, int]] = []
                still: list[tuple[_Site, str, int, float]] = []
                rose: list[tuple[_Site, str, int]] = []

                rows = await check_all(client, sites)
                for site, ok, detail, ms in rows:
                    if ok:
                        if site.healthy is False:
                            rose.append((site, detail, ms))
                        site.healthy, site.fails = True, 0
                        site.down_since = None
                        continue

                    site.fails += 1
                    if site.fails < FAIL_STREAK:
                        # Ще не падіння: одна невдача — це найчастіше мережа.
                        log.info("monitor.blip", url=site.url, detail=detail)
                        continue

                    if site.healthy is not False:
                        site.down_since = now
                        fell.append((site, detail, ms))
                    site.healthy = False

                if fell or rose:
                    await _say(bot, alert_text(fell, still, rose))

                # Ранкове нагадування про те, що досі лежить.
                #
                # Стан беремо з цієї ж перевірки, а не робимо ще одну:
                # зайвий обхід двадцяти восьми адрес заради тих самих
                # даних — це просто ще один шанс упасти.
                #
                # Мовчить, коли все живе. Ціна відома й прийнята: тиша в
                # групі означає одночасно «все добре» і «сторож помер», а
                # побачити різницю можна лише командою /fx_sites.
                kyiv = datetime.now(KYIV)
                if (daily_at and kyiv.date() != last_daily
                        and kyiv.time() >= daily_at):
                    last_daily = kyiv.date()
                    lying = [(s, detail, ms, now - (s.down_since or now))
                             for s, ok, detail, ms in rows
                             if not ok and s.healthy is False
                             and (s, detail, ms) not in fell]
                    if lying:
                        await _say(bot, alert_text([], lying, []))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("monitor.cycle_failed")

            await asyncio.sleep(settings.site_check_interval)
