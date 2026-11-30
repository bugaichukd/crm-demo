#!/usr/bin/env python3
"""Чи існує насправді все, що модулі імпортують одне з одного.

Навіщо окрема перевірка. `python -m py_compile` перевіряє граматику, а не
сенс: файл, з якого вирізали половину функцій, лишається синтаксично
бездоганним. Помилка вилазить лише під час запуску — на сервері, у вигляді
контейнера в нескінченному рестарті.

Саме так і сталося 2026-08-20: правка `processor.py` зрізала все після
`_refresh_stale`, разом із `build_debouncer` і `recover_pending`. Локальні
перевірки пройшли, бот на сервері не піднявся.

Справжній `import` тут не годиться — він тягне aiogram, sqlalchemy й
підключення до бази. Тому розбираємо AST: для кожного `from <наш модуль>
import X` перевіряємо, що `X` у тому модулі дійсно оголошено.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Куди дивитись: наші пакети, не сторонні бібліотеки
PREFIXES = ("fxcore", "services")
SEARCH_PATHS = (ROOT / "packages", ROOT)


def _exact(path: Path, root: Path) -> bool:
    """Чи справді файл називається саме так, аж до регістру.

    Перевірка потрібна через macOS: там файлова система не розрізняє
    регістр, і `Path("base.py")` знаходиться за запитом «Base.py». Через
    це `from fxcore.models import Base` виглядав як імпорт підмодуля
    fxcore.models.Base, і `Base.metadata` оголошувалось помилкою — на
    сервері, під Linux, нічого такого немає.
    """
    cur = path
    while cur != root and cur.parent != cur:
        try:
            if cur.name not in {e.name for e in cur.parent.iterdir()}:
                return False
        except OSError:
            return False
        cur = cur.parent
    return True


def module_file(dotted: str) -> Path | None:
    """fxcore.repositories.deal → packages/fxcore/repositories/deal.py"""
    rel = Path(*dotted.split("."))
    for base in SEARCH_PATHS:
        for candidate in (base / rel.with_suffix(".py"), base / rel / "__init__.py"):
            if candidate.is_file() and _exact(candidate, base):
                return candidate
    return None


def is_package(dotted: str) -> Path | None:
    rel = Path(*dotted.split("."))
    for base in SEARCH_PATHS:
        if (base / rel).is_dir():
            return base / rel
    return None


def defined_names(path: Path) -> set[str]:
    """Імена верхнього рівня, які модуль реально оголошує."""
    names: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            # Розпаковані теж рахуються: «PAGE_W, PAGE_H = 596.0, 842.0»
            # оголошує два імені, і раніше перевірка їх не бачила — а
            # потім звітувала, що модуль їх «не має». Помилка в самій
            # перевірці гірша за відсутню перевірку: вона посилає
            # шукати неіснуючу поломку.
            for t in node.targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        names.add(n.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            # реекспорт: from .base import Base робить Base доступним і тут
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.Try):
            # умовні імпорти в try/except — беремо все, що там оголошується
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for a in sub.names:
                        names.add(a.asname or a.name.split(".")[0])
    return names


import builtins

BUILTINS = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__package__"}


def _bound_inside(node: ast.AST) -> set[str]:
    """Імена, які оператор оголошує сам усередині себе.

    Змінна циклу в генераторі та аргумент lambda існують лише там і не
    мають рахуватись за звертання до чогось зовнішнього.
    """
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for gen in sub.generators:
                for t in ast.walk(gen.target):
                    if isinstance(t, ast.Name):
                        out.add(t.id)
        elif isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            # Присвоєння всередині того самого оператора. `for … : table =
            # …; use(table)` на верхньому рівні читалось як звертання до
            # неоголошеного імені: оператор ще не завершився, тому до
            # списку оголошених воно потрапляло запізно.
            targets = (sub.targets if isinstance(sub, ast.Assign)
                       else [sub.target])
            for t in targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        out.add(n.id)
        elif isinstance(sub, ast.NamedExpr):
            # «Морж»: `while (step := next()) is not None:` оголошує step
            # просто в умові. Доти перевірка цього не бачила й звітувала,
            # що імені немає, — тобто посилала шукати поломку там, де її
            # нема. Помилка в перевірці гірша за відсутню перевірку.
            for n in ast.walk(sub.target):
                if isinstance(n, ast.Name):
                    out.add(n.id)
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            # `except X as exc:` оголошує exc усередині того ж оператора
            # try. Без цього рядок, який ним користується, читався як
            # звертання до неоголошеного імені.
            out.add(sub.name)
        elif isinstance(sub, (ast.For, ast.AsyncFor)):
            # Змінна циклу оголошується самим циклом. Без цього рядок
            # `for r, num in (...)` на верхньому рівні читався як
            # звертання до неоголошених r і num.
            for t in ast.walk(sub.target):
                if isinstance(t, ast.Name):
                    out.add(t.id)
        elif isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                if item.optional_vars is not None:
                    for t in ast.walk(item.optional_vars):
                        if isinstance(t, ast.Name):
                            out.add(t.id)
        elif isinstance(sub, ast.Lambda):
            a = sub.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
                out.add(arg.arg)
            for extra in (a.vararg, a.kwarg):
                if extra is not None:
                    out.add(extra.arg)
    return out


def _reads(node: ast.AST) -> list[tuple[str, int]]:
    """Імена, які цей оператор прочитає ПІД ЧАС імпорту.

    Тіло функції сюди не входить — воно виконається колись потім. А от
    декоратори, значення аргументів за замовчуванням і анотації
    обчислюються одразу, тому їх беремо.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        parts: list[ast.AST] = list(node.decorator_list)
        if isinstance(node, ast.ClassDef):
            parts += list(node.bases)
        else:
            a = node.args
            parts += [d for d in [*a.defaults, *a.kw_defaults] if d is not None]
        nodes = parts
    else:
        nodes = [node]

    skip = set().union(*(_bound_inside(n) for n in nodes)) if nodes else set()
    out = []
    for n in nodes:
        for sub in ast.walk(n):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                if sub.id not in skip:
                    out.append((sub.id, sub.lineno))
    return out


def _binds(node: ast.AST) -> set[str]:
    """Що цей оператор робить доступним далі по файлу."""
    out: set[str] = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.add(node.name)
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        for a in node.names:
            out.add(a.asname or a.name.split(".")[0])
    elif isinstance(node, ast.Assign):
        for t in node.targets:
            for sub in ast.walk(t):
                if isinstance(sub, ast.Name):
                    out.add(sub.id)
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        out.add(node.target.id)
    elif isinstance(node, (ast.If, ast.Try, ast.For, ast.While, ast.With)):
        for sub in ast.walk(node):
            if sub is not node:
                out |= _binds(sub)
    return out


def dangling_names(path: Path) -> list[str]:
    """Звертання на верхньому рівні до того, чого ще (або вже) немає.

    Саме цей клас помилок двічі клав бота на сервері: функцію
    перейменували чи прибрали, а згадка про неї лишилась у словнику на
    верхньому рівні. Синтаксис цілий, імпорти цілі, падає на запуску.

    Порядок тут важливий: на верхньому рівні ім'я має бути оголошене ДО
    рядка, який його читає. Тому йдемо по файлу згори вниз і питаємо не
    «чи є взагалі», а «чи є вже».
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    known = set(BUILTINS)
    problems = []
    for node in tree.body:
        for name, line in _reads(node):
            if name not in known:
                problems.append(f"{path.name}:{line}: «{name}» ще не оголошено")
        known |= _binds(node)
    return problems


def _all_bound(tree: ast.AST) -> set[str]:
    """Усі імена, які модуль десь оголошує — на будь-якій глибині.

    Свідомо без розбору областей видимості. Точний аналіз відрізнив би
    змінну сусідньої функції від своєї, але ціна цьому — власний
    інтерпретатор Python у перевірці. Нам потрібне інше й простіше:
    ім'я, якого в модулі немає ВЗАГАЛІ, — це напевно помилка.
    """
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(node.name)
            a = node.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
                out.add(arg.arg)
            for extra in (a.vararg, a.kwarg):
                if extra is not None:
                    out.add(extra.arg)
        elif isinstance(node, ast.ClassDef):
            out.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                out.add(al.asname or al.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            out.add(node.name)
        elif isinstance(node, ast.Global):
            out.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            out.update(node.names)
        elif isinstance(node, ast.Lambda):
            a = node.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
                out.add(arg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            out.add(node.id)
    return out


def undefined_names(path: Path) -> list[str]:
    """Імена, яких у модулі немає ніде.

    Саме так упав бот 2026-08-28: у repositories/deal.py дописали три
    виклики `log.info`, а самого `log` у тому модулі не було. Синтаксис
    цілий, імпорти цілі, верхній рівень цілий — падає лише тоді, коли
    справа дійде до тієї гілки коду. У нашому випадку — коли людина
    натисне кнопку.
    """
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))

    # from x import * робить видимим невідомо що — перевіряти нема від чого
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            return []

    known = _all_bound(tree) | BUILTINS
    seen: set[str] = set()
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in known and node.id not in seen:
                seen.add(node.id)
                problems.append(f"{path.name}:{node.lineno}: «{node.id}» ніде не оголошено")
    return problems


def _scope_binds(node: ast.AST, own: set[str]) -> None:
    """Що ця область видимості оголошує сама, не залазячи у вкладені.

    Вкладені функції та класи мають власні області й розбираються окремо —
    сюди від них потрапляє лише ім'я.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            own.add(child.name)
            continue
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            for al in child.names:
                own.add(al.asname or al.name.split(".")[0])
        elif isinstance(child, ast.ExceptHandler) and child.name:
            own.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            own.update(child.names)
        for sub in ast.walk(child):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                break
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
                own.add(sub.id)
        _scope_binds(child, own)


def _own_scope(fn: ast.AST) -> set[str]:
    own: set[str] = set()
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = fn.args
        for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
            own.add(arg.arg)
        for extra in (a.vararg, a.kwarg):
            if extra is not None:
                own.add(extra.arg)
    for child in ast.iter_child_nodes(fn):
        if child is getattr(fn, "args", None):
            continue
        _scope_binds(ast.Module(body=[child], type_ignores=[]), own)
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            own.add(child.name)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            own.add(child.id)
    return own


def stray_names(path: Path) -> list[str]:
    """Ім'я, яке є в модулі, але не в тій функції, що його читає.

    `undefined_names` знає лише «є в модулі чи ні», і саме тому пропустив
    2026-08-31 виклик `notify.flash(bot, …)` у `cmd_team()`, де параметра
    `bot` немає: у сусідніх тридцяти функціях того ж файлу він є. Команда
    /fx_team мовчала — не помилкою, а зовсім, — і мовчала б доти, доки
    хтось не поскаржився.

    Тут області видимості вже справжні: своя, всі зовнішні по ланцюжку,
    рівень модуля, вбудовані імена.
    """
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            return []

    module_scope: set[str] = set()
    _scope_binds(tree, module_scope)

    problems: list[str] = []
    seen: set[tuple[str, str]] = set()

    def visit(node: ast.AST, chain: list[set[str]], where: str) -> None:
        own = _own_scope(node)
        known = set(BUILTINS) | module_scope | own
        for outer in chain:
            known |= outer

        for child in ast.iter_child_nodes(node):
            if child is getattr(node, "args", None):
                continue
            for sub in ast.walk(child):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef,
                                    ast.Lambda, ast.ClassDef)):
                    break
                if (isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load)
                        and sub.id not in known and (where, sub.id) not in seen):
                    seen.add((where, sub.id))
                    problems.append(
                        f"{path.name}:{sub.lineno}: «{sub.id}» немає в {where}()")

        for sub in ast.walk(node):
            if sub is node or not isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            visit(sub, [*chain, own], sub.name)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit(node, [], node.name)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(sub, [], f"{node.name}.{sub.name}")
    return problems



def _module_map(tree: ast.AST) -> dict[str, str]:
    """Локальне ім'я → наш модуль, на який воно вказує.

    `from fxcore import invoices` робить `invoices` іменем пакета
    fxcore.invoices; `import services.bot.desk as desk` — те саме іншим
    записом. Далі по файлу через ці імена звертаються до вмісту.
    """
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level:
            mod = node.module or ""
            if not mod.startswith(PREFIXES):
                continue
            for alias in node.names:
                dotted = f"{mod}.{alias.name}"
                if module_file(dotted) is not None:
                    out[alias.asname or alias.name] = dotted
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(PREFIXES):
                    out[alias.asname or alias.name.split(".")[0]] = (
                        alias.name if alias.asname else alias.name.split(".")[0])
    return out


def _chain(node: ast.Attribute) -> list[str] | None:
    """a.b.c → ['a', 'b', 'c']. None, якщо в основі не просте ім'я."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    parts.append(cur.id)
    return list(reversed(parts))


def missing_attrs(path: Path, tree: ast.AST,
                  cache: dict[str, set[str]]) -> list[str]:
    """Звертання до того, чого в модулі немає: `layout.BILL_MAX_LINES`.

    Саме цей клас помилок не ловила жодна з перевірок вище. Імпорт
    цілий — імпортується пакет; синтаксис цілий; падає лише тоді, коли
    рядок справді виконається. У боті це означає: людина натиснула
    кнопку, обробник упав, і вона не побачила взагалі нічого.

    Так і сталося з блоком платника: константу прибрали з layout.py,
    залишивши два звертання до неї в обробнику. Компіляція мовчала,
    перевірка імпортів мовчала, а крок «кому выставляем счёт» помер.

    Перевіряємо лише повністю статичні ланцюжки від імені нашого
    модуля. Усе інше — чужі бібліотеки, поля обʼєктів, динаміка — нас
    тут не стосується, і чіпати його означало б потонути в хибних
    спрацюваннях.
    """
    names = _module_map(tree)
    if not names:
        return []

    problems: list[str] = []
    seen: set[tuple[str, int]] = set()

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts = _chain(node)
        if parts is None or parts[0] not in names:
            continue

        # Спускаємось ланцюжком, поки він веде по модулях.
        dotted = names[parts[0]]
        for attr in parts[1:]:
            deeper = f"{dotted}.{attr}"
            if module_file(deeper) is not None:
                dotted = deeper
                continue

            target = module_file(dotted)
            if target is None:
                break
            if dotted not in cache:
                cache[dotted] = defined_names(target)
            if attr not in cache[dotted]:
                key = (f"{dotted}.{attr}", node.lineno)
                if key not in seen:
                    seen.add(key)
                    problems.append(
                        f"{path.name}:{node.lineno}: "
                        f"у {dotted} немає «{attr}»")
            break

    return problems


def main() -> int:
    problems: list[str] = []
    cache: dict[str, set[str]] = {}

    # maker — чужий проєкт замовника, який лежить поруч для довідки.
    # Ми його не збираємо й не запускаємо; перевіряти чужі скрипти
    # означало б зупиняти власне розгортання через чужі недоліки.
    files = [
        p for p in ROOT.rglob("*.py")
        if not any(part in {".git", "__pycache__", ".venv", "build", "maker"}
                   for part in p.parts)
    ]

    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            problems.append(f"{path.relative_to(ROOT)}: синтаксис — {exc}")
            continue

        problems += [f"{path.relative_to(ROOT).parent}/{p}"
                     for p in dangling_names(path) + undefined_names(path)
                     + stray_names(path) + missing_attrs(path, tree, cache)]

        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level:
                continue
            mod = node.module or ""
            if not mod.startswith(PREFIXES):
                continue

            target = module_file(mod)
            if target is None:
                problems.append(f"{path.relative_to(ROOT)}: немає модуля {mod}")
                continue

            if mod not in cache:
                cache[mod] = defined_names(target)
            available = cache[mod]
            pkg_dir = is_package(mod)

            for alias in node.names:
                if alias.name == "*":
                    continue
                if alias.name in available:
                    continue
                # from fxcore.repositories import deal — це підмодуль пакета
                if pkg_dir and (
                    (pkg_dir / f"{alias.name}.py").is_file()
                    or (pkg_dir / alias.name / "__init__.py").is_file()
                ):
                    continue
                problems.append(
                    f"{path.relative_to(ROOT)}:{node.lineno}: "
                    f"{mod} не має «{alias.name}»"
                )

    if problems:
        print("Зламані імпорти:", file=sys.stderr)
        for p in sorted(set(problems)):
            print(f"  {p}", file=sys.stderr)
        return 1

    print(f"✓ імпорти узгоджені ({len(files)} файлів)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
