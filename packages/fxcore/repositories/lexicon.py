"""Доступ до словника + кеш із часом життя.

Словник читається на кожне вікно повідомлень, але змінюється рідко.
Тому тримаємо його в пам'яті й перечитуємо раз на TTL — база не навантажується,
а правки менеджера підхоплюються самі протягом хвилини.
"""

import time

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.extraction.rules import Lexicon, norm
from fxcore.extraction.seed import Term
from fxcore.logging import get_logger
from fxcore.models.lexicon import LexiconCandidate, LexiconTerm

log = get_logger("lexicon")

CACHE_TTL = 60.0

_cache: Lexicon | None = None
_cached_at: float = 0.0


async def sync_seed(session: AsyncSession) -> int:
    """Долити у БД терміни, яких там ще немає.

    Словник читається з бази, а поповнюється двома шляхами: через інтерфейс
    і через seed.py у коді. Без цієї синхронізації нові терміни з коду
    ніколи б не дійшли до працюючої системи — саме так загубилось «нужна».

    Викликається при старті бота. Наявні терміни не чіпає: правки менеджерів
    важливіші за значення за замовчуванням.
    """
    from fxcore.extraction.seed import as_rows

    seen: set[tuple[str, str]] = set()
    added = 0

    for r in as_rows():
        # seed.py не може імпортувати norm() — вийшов би цикл імпортів,
        # тому нормалізуємо тут, тією ж функцією, якою потім і шукаємо.
        term_norm = norm(r["term"])
        key = (term_norm, r["category"])
        if key in seen:
            continue
        seen.add(key)

        stmt = (
            insert(LexiconTerm)
            .values(
                term=r["term"],
                term_norm=term_norm,
                category=r["category"],
                maps_to=r["maps_to"],
                bank_hint=r["bank_hint"],
                weight=r["weight"],
            )
            .on_conflict_do_nothing(constraint="uq_lexicon")
            .returning(LexiconTerm.id)
        )
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            added += 1

    if added:
        invalidate()
        log.info("lexicon.seed_synced", added=added)
    return added


async def load(session: AsyncSession, force: bool = False) -> Lexicon:
    """Словник із БД. Між перечитуваннями віддає кеш."""
    global _cache, _cached_at

    if not force and _cache is not None and (time.monotonic() - _cached_at) < CACHE_TTL:
        return _cache

    res = await session.execute(
        select(LexiconTerm).where(LexiconTerm.is_active.is_(True))
    )
    terms = [
        Term(
            term=r.term,
            category=r.category,
            maps_to=r.maps_to,
            bank_hint=r.bank_hint or "",
            weight=float(r.weight),
        )
        for r in res.scalars()
    ]

    if not terms:
        # БД ще не наповнена — працюємо на вбудованому словнику
        log.warning("lexicon.empty_db", hint="виконайте міграцію 003")
        _cache = Lexicon()
    else:
        _cache = Lexicon(terms)
    _cached_at = time.monotonic()
    log.info("lexicon.loaded", terms=len(terms))
    return _cache


def invalidate() -> None:
    """Скинути кеш — викликати після правки словника через інтерфейс."""
    global _cache, _cached_at
    _cache, _cached_at = None, 0.0


async def record_candidates(session: AsyncSession, terms: list[str],
                            sample: str | None = None) -> None:
    """Невідомі слова → черга на модерацію. Частота показує, що варто додати."""
    if not terms:
        return

    for t in {norm(x) for x in terms if 2 < len(x) < 32}:
        stmt = (
            insert(LexiconCandidate)
            .values(
                term_norm=t,
                sample_texts=[sample[:200]] if sample else [],
                occurrences=1,
            )
            .on_conflict_do_update(
                index_elements=[LexiconCandidate.term_norm],
                set_={
                    "occurrences": LexiconCandidate.occurrences + 1,
                    "last_seen": func.now(),
                },
            )
        )
        await session.execute(stmt)


async def top_candidates(session: AsyncSession, limit: int = 30) -> list[LexiconCandidate]:
    """Найчастіші невідомі слова — це і є план поповнення словника."""
    res = await session.execute(
        select(LexiconCandidate)
        .where(LexiconCandidate.dismissed.is_(False))
        .order_by(LexiconCandidate.occurrences.desc())
        .limit(limit)
    )
    return list(res.scalars())


async def add_term(session: AsyncSession, *, term: str, category: str, maps_to: str,
                   bank_hint: str | None = None, weight: float = 1.0,
                   created_by: int | None = None) -> LexiconTerm:
    row = LexiconTerm(
        term=term.strip(),
        term_norm=norm(term),
        category=category,
        maps_to=maps_to,
        bank_hint=bank_hint,
        weight=weight,
        created_by=created_by,
    )
    session.add(row)
    await session.flush()
    # слово розпізнано — прибираємо з черги кандидатів
    await session.execute(
        update(LexiconCandidate)
        .where(LexiconCandidate.term_norm == row.term_norm)
        .values(dismissed=True)
    )
    invalidate()
    return row


async def bump_hits(session: AsyncSession, terms: list[str]) -> None:
    """Лічильник використань — показує, які слова реально працюють."""
    if not terms:
        return
    await session.execute(
        update(LexiconTerm)
        .where(LexiconTerm.term_norm.in_({norm(t) for t in terms}))
        .values(hit_count=LexiconTerm.hit_count + 1)
    )


async def stats(session: AsyncSession) -> dict:
    res = await session.execute(
        select(LexiconTerm.category, func.count())
        .where(LexiconTerm.is_active.is_(True))
        .group_by(LexiconTerm.category)
    )
    by_cat = dict(res.all())
    pending = await session.execute(
        select(func.count()).select_from(LexiconCandidate)
        .where(LexiconCandidate.dismissed.is_(False))
    )
    return {"terms": by_cat, "total": sum(by_cat.values()),
            "candidates": pending.scalar_one()}
