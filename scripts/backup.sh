#!/usr/bin/env bash
# Щоденний бекап FX-CRM: база.
#
# Файлів система більше не зберігає — чеки прибрані з конвеєра,
# тому бекапити нічого, крім PostgreSQL.
#
# Ставиться в cron:
#   0 3 * * *  /opt/fxcrm/scripts/backup.sh >> /var/log/fxcrm-backup.log 2>&1
#
# Бекап без перевірки відновлення — це не бекап, а надія. Тому скрипт
# після кожного дампу перевіряє, що файл читається і не порожній.

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/opt/fxcrm}"
KEEP_DAYS="${KEEP_DAYS:-14}"

# Диск даних, якщо він змонтований, інакше системний.
# Кореневий розділ зазвичай невеликий, і бекапи бази заповнять його за кілька місяців —
# разом із базою, яку вони мали б рятувати.
if [ -z "${BACKUP_DIR:-}" ]; then
    if mountpoint -q /srv/data 2>/dev/null || [ -d /srv/data ]; then
        BACKUP_DIR=/srv/data/backups
    else
        BACKUP_DIR=/var/backups/fxcrm
    fi
fi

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

STAMP="$(date +%Y%m%d-%H%M)"

if ! mkdir -p "$BACKUP_DIR" 2>/dev/null; then
    echo "ПОМИЛКА: немає прав створити $BACKUP_DIR" >&2
    echo "Виконайте один раз:" >&2
    echo "  sudo mkdir -p $BACKUP_DIR && sudo chown \$USER:\$USER $BACKUP_DIR" >&2
    exit 1
fi

DB_FILE="$BACKUP_DIR/db-$STAMP.sql.gz"

# ── База ────────────────────────────────────────────────────────────────────
docker compose exec -T postgres \
    pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists \
    | gzip -9 > "$DB_FILE"

# gzip -t ловить обрізаний дамп: якщо контейнер помер на середині,
# файл існує й важить кілька мегабайт, але відновити з нього нічого не можна.
gzip -t "$DB_FILE"
if [ "$(stat -c%s "$DB_FILE")" -lt 4096 ]; then
    echo "ПОМИЛКА: дамп бази підозріло малий ($DB_FILE)" >&2
    exit 1
fi

# ── Ротація ─────────────────────────────────────────────────────────────────
find "$BACKUP_DIR" -name 'db-*.sql.gz'      -mtime +"$KEEP_DAYS" -delete

echo "$(date '+%F %T')  бекап готовий: $(du -h "$DB_FILE" | cut -f1)"

# ⚠️ Бекапи лежать на тому ж сервері, що й дані. Якщо диск помре — зникне все.
# Копію треба забирати назовні: rsync/rclone на окреме сховище.
# Для конфіденційних даних — тільки зашифрований канал і шифрування at rest.
