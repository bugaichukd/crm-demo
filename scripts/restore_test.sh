#!/usr/bin/env bash
# Чи справді з бекапу можна відновитись.
#
# Щоденний бекап перевіряє тільки цілісність архіву: gzip -t каже, що
# файл не битий. Це не те саме, що «база підніметься». Дамп, зроблений
# із помилкою прав, обірваний на середині таблиці або зроблений із
# порожньої бази, проходить ту перевірку бездоганно.
#
# Тому раз на місяць варто розгортати останній дамп у тимчасову базу
# й дивитись, чи на місці рядки. Це єдиний спосіб дізнатись правду
# ДО того, як бекап знадобиться по-справжньому.
#
#   bash scripts/restore_test.sh
#
# Тимчасова база створюється поруч, у тому самому Postgres, і
# видаляється в кінці. Робочої бази скрипт не торкається — див. нижче,
# там на цьому стоїть окрема перевірка.

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/opt/fxcrm}"
cd "$PROJECT_DIR"
# Із .env беремо рівно два значення — ім'я бази й користувача.
#
# Раніше тут стояло `. ./.env`, тобто файл виконувався як скрипт. Це
# ламалось на будь-якому значенні з пробілом: рядок
# INVOICE_SHEET_CURRENT=Учёт инвойсов оболонка читала як команду «Учёт»
# з аргументом, і бекап падав з «command not found» — при тому що з
# базою все гаразд, а винен рядок, який до неї не має стосунку.
#
# Бекап не має залежати від того, що ще лежить у .env. Дістаємо два
# ключі й знімаємо лапки, якщо вони є.
env_value() {
    sed -n "s/^$1=//p" ./.env | tail -n1 | sed -e 's/^"//' -e "s/^'//" \
                                               -e 's/"$//' -e "s/'$//"
}
POSTGRES_USER="$(env_value POSTGRES_USER)"
POSTGRES_DB="$(env_value POSTGRES_DB)"

PROD="-f docker-compose.yml -f docker-compose.prod.yml"
TEST_DB="fxcrm_restore_check"

# Найголовніший рядок у файлі.
#
# Дамп зроблений із --clean --if-exists, тобто починається з DROP усього.
# Якщо його залити в робочу базу, вона буде знищена й замінена вчорашньою.
# Тому ім'я тимчасової бази звіряється з робочою, і збіг — це зупинка,
# а не попередження.
if [ "$TEST_DB" = "$POSTGRES_DB" ]; then
    echo "ЗУПИНКА: тимчасова база збіглася з робочою ($POSTGRES_DB)." >&2
    exit 1
fi

if [ -z "${BACKUP_DIR:-}" ]; then
    if [ -d /srv/data/backups ]; then
        BACKUP_DIR=/srv/data/backups
    else
        BACKUP_DIR=/var/backups/fxcrm
    fi
fi

LATEST="$(ls -1t "$BACKUP_DIR"/db-*.sql.gz 2>/dev/null | head -1 || true)"
if [ -z "$LATEST" ]; then
    echo "ПОМИЛКА: у $BACKUP_DIR немає жодного бекапу." >&2
    echo "Перевірте, чи стоїть у cron: crontab -l | grep backup" >&2
    exit 1
fi

AGE_DAYS=$(( ( $(date +%s) - $(stat -c %Y "$LATEST") ) / 86400 ))
echo "── останній бекап: $(basename "$LATEST"), $(du -h "$LATEST" | cut -f1), вік ${AGE_DAYS} дн"
if [ "$AGE_DAYS" -gt 2 ]; then
    echo "⚠️  бекапу більше двох діб — схоже, cron не працює"
fi

psql() { docker compose $PROD exec -T postgres psql -U "$POSTGRES_USER" "$@"; }

cleanup() {
    psql -d postgres -q -c "DROP DATABASE IF EXISTS $TEST_DB" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "── розгортаю у тимчасову базу $TEST_DB…"
cleanup
psql -d postgres -q -c "CREATE DATABASE $TEST_DB"

# Помилки не ковтаємо, але й не падаємо на першій: у дампі є DROP для
# об'єктів, яких у порожній базі ще немає, і це нормально.
if ! gunzip -c "$LATEST" | psql -d "$TEST_DB" -q -v ON_ERROR_STOP=0 >/dev/null 2>/tmp/restore.err; then
    echo "❌ psql завершився помилкою:" >&2
    tail -5 /tmp/restore.err >&2
    exit 1
fi

echo "── що відновилось:"
FAIL=0
for table in deals tg_chats tg_messages tg_staff; do
    n=$(psql -d "$TEST_DB" -tAc "SELECT count(*) FROM $table" 2>/dev/null || echo "нет")
    printf "   %-14s %s\n" "$table" "$n"
    [ "$n" = "нет" ] && FAIL=1
done

# Заявки — головне, заради чого все це. Порожня таблиця deals у бекапі
# робочої системи означає, що дамп знято не з тієї бази.
DEALS=$(psql -d "$TEST_DB" -tAc "SELECT count(*) FROM deals" 2>/dev/null || echo 0)
if [ "$FAIL" = "1" ] || [ "${DEALS:-0}" -lt 1 ]; then
    echo "❌ бекап неповний: відновити з нього систему не вийде" >&2
    exit 1
fi

echo "✅ бекап робочий: з нього піднімається база з $DEALS заявками"
