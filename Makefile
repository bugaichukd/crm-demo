.DEFAULT_GOAL := help
.PHONY: help init up down logs ps restart build health shell psql redis clean \
        migrate migrate-down migration tables smoke bot-logs messages attachments chats \
        deals lexicon gate reload threads clean \
        prod-up prod-down prod-deploy prod-logs prod-migrate prod-config prod-backup \
        prod-version prod-restore-test

# Прод-запуск = базовий compose + оверлей. Один список у змінній, щоб
# не переплутати файли в якійсь із команд і не запустити dev-конфіг на сервері.
PROD := -f docker-compose.yml -f docker-compose.prod.yml

help:  ## Показати доступні команди
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

init:  ## Створити .env з шаблону (перший запуск)
	@test -f .env || (cp .env.example .env && echo "Створено .env — впишіть паролі перед запуском")

up: init  ## Підняти всі сервіси
	docker compose up -d --build --remove-orphans

down:  ## Зупинити сервіси
	docker compose down --remove-orphans

build:  ## Перезібрати образи
	docker compose build --no-cache

logs:  ## Логи всіх сервісів
	docker compose logs -f --tail=100

bot-logs:  ## Логи тільки бота
	docker compose logs -f --tail=50 bot

threads:  ## Гілки розмов і прив'язка до угод
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT m.id, m.tg_message_id AS tg_id, m.reply_to_tg_id AS «відповідь_на», \
		 m.thread_key AS гілка, left(m.text,32) AS текст, m.is_noise AS шум \
		 FROM tg_messages m ORDER BY m.id DESC LIMIT 12"
	@echo "── відкриті угоди по гілках ──"
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT public_no, status, thread_key AS гілка, from_amount, from_currency, revision \
		 FROM deals WHERE status IN ('NEW','REQUIRES_REVIEW','IN_PROGRESS')"

gate:  ## Як фільтр оцінив кожне повідомлення
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT m.id, left(m.text,40) AS текст, m.signal_score AS оцінка, \
		 m.is_noise AS шум, array_to_string(m.gate_reasons,',') AS причини \
		 FROM tg_messages m ORDER BY m.id DESC LIMIT 15"

deals:  ## Створені угоди
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT d.public_no, d.status, d.operation_type, d.from_amount, d.from_currency, \
		 d.to_currency, d.rate, d.city, d.confidence_score AS conf, d.revision, c.title \
		 FROM deals d JOIN tg_chats c ON c.id=d.chat_id ORDER BY d.id DESC LIMIT 10"

lexicon:  ## Стан словника
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT category, count(*) AS термінів, sum(hit_count) AS спрацювань \
		 FROM lexicon_terms WHERE is_active GROUP BY category ORDER BY 2 DESC"
	@echo "── незнайомі слова ──"
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT term_norm, occurrences FROM lexicon_candidates \
		 WHERE NOT dismissed ORDER BY occurrences DESC LIMIT 15"

attachments:  ## Збережені чеки та їх дублікати
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT a.id, c.title, a.mime_type, a.size_bytes, a.width, a.height, \
		 left(a.sha256,12) AS sha, a.ocr_status, a.created_at \
		 FROM attachments a JOIN tg_chats c ON c.id=a.chat_id ORDER BY a.id DESC LIMIT 10"
	@echo "── однакові файли (кандидати на повторно використаний чек) ──"
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT left(sha256,12) AS sha, count(*) AS разів, array_agg(id) AS ids \
		 FROM attachments GROUP BY sha256 HAVING count(*) > 1"

messages:  ## Останні збережені повідомлення
	docker compose exec postgres psql -U fxcrm -d fxcrm -c \
		"SELECT m.id, c.title, m.sender_name, left(m.text,40) AS text, \
		 m.has_media, m.thread_key, m.sent_at \
		 FROM tg_messages m JOIN tg_chats c ON c.id=m.chat_id \
		 ORDER BY m.id DESC LIMIT 15" -P pager=off

chats:  ## Стан підключених чатів
	docker compose exec postgres psql -U fxcrm -d fxcrm -P pager=off -c \
		"SELECT id, tg_chat_id, title, is_enabled, window_size, last_message_at FROM tg_chats"

ps:  ## Статус контейнерів
	docker compose ps

restart:  ## Перезапустити бота (БЕЗ перечитування .env)
	docker compose restart bot

reload:  ## Застосувати зміни в коді та .env — ГАРАНТОВАНО перезапускає процеси
	docker compose up -d --force-recreate
	@echo "✓ контейнери перестворено, код і .env перечитано"

# ─── Бойовий сервер ─────────────────────────────────────────────────────────

prod-config:  ## Показати підсумкову прод-конфігурацію (перевірка перед запуском)
	docker compose $(PROD) config

prod-up:  ## Запустити на сервері
	docker compose $(PROD) up -d --build
	@echo "✓ запущено. Логи: make prod-logs"

prod-down:  ## Зупинити на сервері (дані лишаються)
	docker compose $(PROD) down

prod-migrate:  ## Накотити міграції на сервері
	docker compose $(PROD) exec api alembic upgrade head

prod-logs:  ## Логи бота на сервері
	docker compose $(PROD) logs -f --tail=100 bot

prod-deploy:  ## Оновити код на сервері: бекап → git pull → перезбірка → міграції
	@# Бекап ПЕРЕД міграцією, а не після: якщо міграція впаде на середині,
	@# відкотити її буває нічим, і база лишається в напівстані.
	./scripts/backup.sh
	git pull --ff-only
	@# Перевірка ПІСЛЯ pull і ДО збірки: саме тут ще нічого не змінено,
	@# і зламаний код зупиняється до того, як стане працюючим ботом.
	@# Ловить те, чого не ловить компіляція: звертання до функції або
	@# константи, якої в модулі вже немає.
	python3 scripts/check_imports.py
	python3 scripts/check_sheet.py
	python3 scripts/check_clients.py
	python3 scripts/check_stages.py
	python3 scripts/check_lines.py
	python3 scripts/check_catalog.py
	python3 scripts/check_links.py
	python3 scripts/check_split.py
	python3 scripts/check_remind.py
	python3 scripts/check_list_order.py
	python3 scripts/check_flip.py
	python3 scripts/check_flow.py
	python3 scripts/check_outbank.py
	python3 scripts/check_fonts.py
	python3 scripts/check_errors.py
	python3 scripts/check_steps.py
	python3 scripts/check_recognition.py
	python3 scripts/check_paypal.py
	python3 scripts/check_cny.py
	python3 scripts/check_ops.py
	python3 scripts/check_cards_html.py
	python3 scripts/check_after_hours.py
	docker compose $(PROD) build
	@# Складання рахунка кожним макетом — у новому образі й ДО того, як
	@# він стане працюючим ботом. Решта перевірок вище йде на хості, де
	@# немає reportlab, тому саме ця єдина може сказати, чи малюються
	@# бланки взагалі. Доти про поломку дізнавались із чату.
	docker compose $(PROD) run --rm -T invoicebot python scripts/check_render.py
	docker compose $(PROD) up -d --force-recreate
	docker compose $(PROD) exec -T api alembic upgrade head
	@# Розгортання закінчується перевіркою, а не словом «готово»:
	@# міграції можуть пройти, контейнер створитись, а бот усередині
	@# крутитись у рестарті — і про це ніхто не дізнається.
	./scripts/after_deploy.sh
	@echo "✓ розгорнуто. Перевірте: make prod-logs"

prod-version:  ## Яка версія коду зараз на сервері
	@git log --oneline -1
	@docker compose $(PROD) exec -T api alembic current 2>/dev/null | tail -1

prod-restore-test:  ## Перевірити, що з бекапу справді відновлюється база
	@# gzip -t каже лише, що архів не битий. Це не те саме, що «база
	@# підніметься»: дамп із порожньої або не тієї бази проходить ту
	@# перевірку бездоганно. Тут дамп реально розгортається поруч.
	./scripts/restore_test.sh

prod-backup:  ## Зняти бекап зараз
	./scripts/backup.sh

health:  ## Перевірити health-check
	@curl -s http://localhost:8000/health | python3 -m json.tool

migrate:  ## Накотити міграції
	docker compose exec api alembic upgrade head

migrate-down:  ## Відкотити останню міграцію
	docker compose exec api alembic downgrade -1

migration:  ## Нова міграція: make migration m="опис"
	docker compose exec api alembic revision --autogenerate -m "$(m)"

tables:  ## Показати створені таблиці
	docker compose exec postgres psql -U fxcrm -d fxcrm -c "\dt"

smoke:  ## Димовий тест схеми (дані відкочуються)
	docker compose exec -T postgres psql -U fxcrm -d fxcrm -v ON_ERROR_STOP=0 \
		< infra/smoke_test.sql

shell:  ## Bash усередині контейнера api
	docker compose exec api bash

psql:  ## Консоль Postgres
	docker compose exec postgres psql -U fxcrm -d fxcrm

clean:  ## ⚠️ Видалити контейнери РАЗОМ З ДАНИМИ
	docker compose down -v
