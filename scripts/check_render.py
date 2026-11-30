#!/usr/bin/env python3
"""Чи складається рахунок КОЖНИМ макетом, який є в системі.

Навіщо. Макетів уже три сімейства й десять профілів, і живуть вони на
спільному коді: один довідник, одна модель компанії, один вхід у
складання. Будь-яка правка заради нового бланка проходить тим самим
кодом, яким малюються старі — а переконатись у старих можна лише
зібравши їх.

Саме цього бракувало щоразу. Нову компанію перевіряли на ній самій,
старі — ніколи, і про поломку дізнавались із чату: «а чого не працює».

Перевірка свідомо дурна: для кожної компанії з прикладу довідника
збирається PDF і дивиться, що це справді PDF і що він не порожній. Вона
не ловить рядок, що з'їхав на два пункти — для цього є звірка з
оригіналом, яку роблять руками один раз. Вона ловить те, що ламається
насправді: виняток усередині складання.

Потрібен reportlab, тому запускається в контейнері:

    docker compose ... exec -T invoicebot python scripts/check_render.py

Без reportlab (на Маці, на хості) мовчки пропускається — інакше вона
просто заважала б решті перевірок.
"""

from __future__ import annotations

import sys
import types
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))

# Справжній логер тягне за собою конфіг і pydantic. У контейнері вони є,
# і тоді беремо справжній; деінде підставляємо затичку. Саме в такому
# порядку: підміняти те, що працює, означало б перевіряти не ту систему.
try:
    import fxcore.logging  # noqa: F401
except Exception:  # noqa: BLE001
    _log = types.ModuleType("fxcore.logging")
    _log.get_logger = lambda *a, **k: types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None,
        error=lambda *a, **k: None, debug=lambda *a, **k: None)
    sys.modules["fxcore.logging"] = _log

try:
    import fxcore.invoices as invoices
    from fxcore.invoices import banner, catalog, models, render
except Exception as exc:  # noqa: BLE001
    print(f"(складання недоступне тут — {type(exc).__name__}: {exc}; "
          f"перевірка пропущена, вона пройде в контейнері)")
    sys.exit(0)

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


# Приклад довідника, а не справжній: справжній лежить лише на сервері, а
# зламатись однаково може будь-який. У прикладі мають бути всі макети —
# це його друге призначення, окрім документації.
rows = catalog.load(ROOT / "secrets/companies.example.yml")
have = {c.layout for c in rows}
known = {"classic"} | set(banner.PROFILES)
want("у прикладі довідника представлені всі макети", sorted(known - have), [])

PLACE = ROOT / "assets/invoice"

LINES = (
    models.Line(name="Software license, 1 year",
                cost=Decimal("1200.00"), quantity=Decimal("3"),
                total=Decimal("3600.00")),
    models.Line(name="Implementation and staff training",
                cost=Decimal("850.50"), quantity=Decimal("2"),
                total=Decimal("1701.00")),
)

# Платник із тих, що бувають насправді: довга назва, кілька рядків,
# пошта. Короткий платник сховав би половину проблем переносу.
NAME = "BRIGHTWATER TRADING LIMITED"
ABOUT = ("Company number: 14982233\n"
         "1 Example Street, Soho\n"
         "London, WC2H 9JQ, United Kingdom\n"
         "finance@brightwater-trading.example")

seen = 0
# Реквізити для компаній, які питають їх на кожен рахунок. У довіднику
# їх немає й бути не повинно — їх вписує оператор, — тому тут підставляємо
# такі самі, які зібрав би бот із вставленого блоку.
TYPED = models.Preset(
    label="реквизиты этого счёта", currency="EUR",
    notes="Example banka, a.s.\nSK0000000000000000000000\nEXMPSKBX")

for company in rows:
    if company.ask_requisites:
        preset = TYPED
    elif company.presets:
        preset = company.presets[0]
    else:
        print(f"⚠ {company.code}: у прикладі немає реквізитів, пропускаю")
        continue

    draft = invoices.prepare(
        company, preset, f"010126/01{company.code}",
        NAME, ABOUT, Decimal("18450.50"), date(2026, 1, 1),
        lines=LINES if company.items == "lines" else ())

    label = f"{company.code} ({company.layout}/{company.items})"
    try:
        pdf = render.to_pdf(draft, PLACE)
    except Exception as exc:  # noqa: BLE001
        want(f"{label}: складається", f"{type(exc).__name__}: {exc}", "")
        continue

    seen += 1
    # Порожня сторінка теж «складається». Нижня межа взята з найлегшого
    # справжнього рахунка із запасом: менше означає, що не намалювалось
    # нічого, крім самої сторінки.
    want(f"{label}: вийшов PDF на {len(pdf) // 1024} КБ",
         pdf[:5] == b"%PDF-" and len(pdf) > 3000, True)

want("перевірено хоч щось", seen >= 2, True)


# ── Багато позицій (20.11): низ не лізе на підвал, а переходить на 2-й аркуш ──
from dataclasses import replace as _replace  # noqa: E402
import re as _re  # noqa: E402

for company in rows:
    if company.layout not in banner.PROFILES or not company.presets:
        continue
    if company.items not in ("lines", "choice"):
        continue
    for n in (1, 16, 25, 50):
        many = tuple(models.Line(
            name=f"Microsoft CSP Office LTSC Professional Plus 2024 #{i}",
            cost=Decimal("594.21"), quantity=Decimal("23"),
            total=Decimal("13666.83")) for i in range(n))
        c = _replace(company, items="lines")
        d = invoices.prepare(c, c.presets[0], f"010126/01{c.code}", NAME,
                             ABOUT, Decimal("100"), date(2026, 1, 1),
                             lines=many)
        try:
            pdf = render.to_pdf(d, PLACE)
            pages = len(_re.findall(rb"/Type\s*/Page[^s]", pdf))
        except Exception as exc:  # noqa: BLE001
            pages = f"{type(exc).__name__}: {exc}"
        want(f"{c.code}: {n} позиций — аркушів {pages}",
             pages in {1: (1,), 16: (1, 2), 25: (1, 2), 50: (2, 3)}[n], True)


# ── кожна картинка профілю має кудись малюватись ─────────────────
#
# У профілях KR, ARC і SOLARIS був прописаний footer.png, файл лежав на
# місці — і не з'являвся в жодному рахунку: у переліку тих, що малюються,
# його просто забули. Унизу їхніх бланків смуга логотипів партнерів, і
# наші рахунки виходили без неї.
#
# Нічого не падало: картинка, яку ніхто не попросив намалювати, мовчить.
# Тому перевіряємо не малюнок, а те, що жодна оголошена картинка не
# лишилась без місця в коді.
import re  # noqa: E402

src = (ROOT / "packages/fxcore/invoices/banner.py").read_text(encoding="utf-8")
drawn = set(re.findall(r'item\.file in \(([^)]*)\)', src))
drawn = {n for group in drawn for n in re.findall(r'"([\w.]+)"', group)}
declared = {name for p in banner.PROFILES.values() for name in
            (img.file for img in p.images)}
want("усі картинки профілів малюються", sorted(declared - drawn), [])
want("малюються тільки оголошені", sorted(drawn - declared - {"watermark.png"}),
     [])


# ── печатка під кутом не має тягнути за собою рамку кадру ─────────
#
# Печатку ставимо під кутом, і разом із нею повертається весь кадр
# картинки. У VERTEX краї кадру були не зовсім прозорі — ледь сірі
# смуги від скану, — і повернутий кадр проступав тонкими лініями біля
# підпису. У SOLARIS фон печатки був білий і непрозорий: повернутий
# білий квадрат закривав усе, що під ним.
#
# На екрані це видно лише під збільшенням, а надрукований рахунок
# виглядає підробленим. Тому перевіряємо самі файли: у повернутої
# картинки краї кадру мають бути переважно прозорі, а білого
# непрозорого фону не має бути зовсім.
try:
    from PIL import Image as _Pil
    import numpy as _np
except Exception:  # noqa: BLE001
    _Pil = None

if _Pil is not None:
    for code, prof in banner.PROFILES.items():
        for img in prof.images:
            if not (img.b or img.c):
                continue
            path = PLACE / code / img.file
            if not path.exists():
                continue
            px = _np.asarray(_Pil.open(path).convert("RGBA"))
            al = px[..., 3]
            edge = _np.concatenate([al[0], al[-1], al[:, 0], al[:, -1]])
            share = float((edge > 0).mean())
            want(f"{code}/{img.file}: край кадру прозорий "
                 f"({share:.0%} непрозорих)", share < 0.25, True)
            white = (px[..., :3].min(axis=2) > 240) & (al > 200)
            want(f"{code}/{img.file}: без білого фону",
                 float(white.mean()) < 0.05, True)


# ── рядок «Payment according …» потрапляє в документ ─────────────────
#
# Бот питав цей рядок у кожному рахунку з позиціями, запам'ятовував — а в
# бланку ARC місця під нього не було, і в документ він не потрапляв.
# Помилки ніхто не бачив: рахунок складався, просто без рядка.
#
# Тому: кожен бланк із номенклатурою мусить мати місце під рядок, а
# рахунок із рядком має бути довшим за той самий рахунок без нього.
for company in rows:
    if company.layout not in banner.PROFILES or not company.presets:
        continue
    prof = banner.PROFILES[company.layout]
    if company.items == "lines":
        want(f"{company.code}: у бланку є місце під «Payment according»",
             prof.footnote_at is not None, True)
    if prof.footnote_at is None:
        continue
    args = (company, company.presets[0], f"010126/02{company.code}", NAME,
            ABOUT, Decimal("18450.50"), date(2026, 1, 1))
    kw = {"lines": LINES if company.items == "lines" else ()}
    bare = render.to_pdf(invoices.prepare(*args, **kw), PLACE)
    noted = render.to_pdf(invoices.prepare(
        *args, footnote="Payment according Agreement No. 1 dated 01.01.2026",
        **kw), PLACE)
    want(f"{company.code}: рядок справді друкується", len(noted) > len(bare),
         True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
