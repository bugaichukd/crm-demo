#!/usr/bin/env bash
# Відправити зміни з ноутбука в репозиторій.
#
#   bash scripts/ship.sh "короткий опис змін"
#
# Далі на сервері:  cd /opt/fxcrm && make prod-deploy
#
# Замінює разовий commit_and_push.sh: цю петлю доведеться крутити десятки
# разів, і кожен раз редагувати текст усередині скрипта — вірний спосіб
# рано чи пізно запушити не те.

set -euo pipefail
cd "$(dirname "$0")/.."

MSG="${1:-}"
if [ -z "$MSG" ]; then
    echo "Вкажіть опис: bash scripts/ship.sh \"що змінилось\"" >&2
    exit 1
fi

# Індекс міг лишитись залоченим після перерваного git — прибираємо самі,
# інакше кожен запуск падає з незрозумілим "another git process is running".
[ -f .git/index.lock ] && rm -f .git/index.lock

# ── Запобіжники ─────────────────────────────────────────────────────────────
if git ls-files --cached --others --exclude-standard | grep -qx ".env"; then
    echo "ЗУПИНКА: .env потрапляє в коміт. Перевірте .gitignore" >&2
    exit 1
fi

# Пастка, яка вже коштувала нам вечора: тека з кодом мовчки ігнорується,
# на сервері з'являється ModuleNotFoundError, локально все працює.
#
# Шукаємо саме вихідний код, а не будь-що ігноране: кеші, .DS_Store і
# віртуальні оточення ігноруються за призначенням. Ознака справжньої
# проблеми — .py поза __pycache__ усередині ігнорованого шляху.
#
# Чужий код — окремий випадок. `maker/` це бот замовника, який лежить у
# нас для довідки: там повно .py, і всі вони ігноруються навмисно.
# Запобіжник має ловити НАШ код, що не доїхав, а не чужий, який і не мав.
# Список свідомий і короткий: додавати сюди теку означає обіцяти, що на
# сервері вона не потрібна.
IGNORED_ON_PURPOSE='maker/?|greeter-bot/?'
BAD=""
while IFS= read -r path; do
    [ -n "$path" ] || continue
    if [ -d "$path" ]; then
        found=$(find "$path" -name '*.py' -not -path '*/__pycache__/*' -print -quit 2>/dev/null)
    else
        case "$path" in *.py) found="$path" ;; *) found="" ;; esac
    fi
    [ -n "$found" ] && BAD="$BAD$path"$'\n'
done < <(
    git status --ignored --porcelain 2>/dev/null \
        | sed -n 's/^!! //p' \
        | grep -Ev '(__pycache__|\.DS_Store|\.venv|\.pytest_cache|\.ruff_cache|\.mypy_cache|\.egg-info)' \
        | grep -Evx "$IGNORED_ON_PURPOSE" \
        || true
)

if [ -n "$BAD" ]; then
    echo "ЗУПИНКА: цей код ігнорується git і не доїде на сервер:" >&2
    printf '%s' "$BAD" >&2
    echo "Перевірте .gitignore — шаблон без / на початку матчить теку на будь-якій глибині." >&2
    exit 1
fi

# Синтаксис — найдешевша перевірка з усіх. Зламаний файл на сервері
# означає бот у нескінченному рестарті.
python3 -m py_compile $(git ls-files '*.py') || {
    echo "ЗУПИНКА: синтаксична помилка в Python" >&2
    exit 1
}

# Але синтаксису мало: файл, з якого зникла половина функцій, лишається
# бездоганним для py_compile. Перевіряємо, що імена, які модулі імпортують
# одне з одного, справді існують.
python3 scripts/check_imports.py || {
    echo "ЗУПИНКА: імпорти не сходяться" >&2
    exit 1
}

git add -A
if git diff --cached --quiet; then
    echo "Нічого відправляти — змін немає."
    exit 0
fi

git status --short
echo
git commit -q -m "$MSG"
git push -q origin main

echo "✓ відправлено: $MSG"
echo "  Тепер на сервері:  cd /opt/fxcrm && make prod-deploy"
