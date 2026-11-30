-- Виконується один раз при першій ініціалізації БД.
-- Усі розширення нижче входять до стандартної поставки PostgreSQL (contrib),
-- тому працюють і на Linux, і на Windows без додаткових встановлень.

CREATE EXTENSION IF NOT EXISTS pg_trgm;     -- нечіткий пошук по тексту чатів
CREATE EXTENSION IF NOT EXISTS unaccent;    -- нормалізація діакритики
CREATE EXTENSION IF NOT EXISTS pgcrypto;    -- gen_random_uuid, HMAC для маскування реквізитів
CREATE EXTENSION IF NOT EXISTS btree_gin;
