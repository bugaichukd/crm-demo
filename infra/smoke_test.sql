-- Димовий тест схеми: перевіряє, що ключові правила працюють на рівні БД.
-- Запуск: make smoke
-- Наприкінці все відкочується — дані в БД не лишаються.

BEGIN;

\echo '── 1. Створення чату й повідомлення ──'
INSERT INTO tg_chats (tg_chat_id, title, chat_type, is_enabled)
VALUES (-1001234567890, 'Тест: Обмін Київ', 'supergroup', true);

INSERT INTO tg_messages (chat_id, tg_message_id, tg_user_id, sender_name, text, sent_at)
SELECT id, 1, 555, 'Іван', 'хто дасть 12к зелені налом за моно?', now()
FROM tg_chats WHERE tg_chat_id = -1001234567890;
\echo '   ✓ чат і повідомлення створені'

\echo ''
\echo '── 2. Ідемпотентність повідомлень ──'
\echo '   очікуємо помилку унікальності (chat_id, tg_message_id):'
SAVEPOINT sp1;
INSERT INTO tg_messages (chat_id, tg_message_id, sender_name, text, sent_at)
SELECT id, 1, 'Дубль', 'те саме повідомлення', now()
FROM tg_chats WHERE tg_chat_id = -1001234567890;
ROLLBACK TO SAVEPOINT sp1;

\echo ''
\echo '── 3. Автогенерація номера угоди ──'
INSERT INTO deals (chat_id, operation_type, from_currency, from_amount, from_method,
                   to_currency, to_method, rate, city, confidence_score)
SELECT id, 'EXCHANGE', 'USD', 12000, 'CASH', 'UAH', 'BANK_UAH', 41.35, 'Київ', 0.88
FROM tg_chats WHERE tg_chat_id = -1001234567890;

SELECT public_no, status, operation_type, from_amount, from_currency,
       to_currency, rate, confidence_score
FROM deals;

\echo ''
\echo '── 4. ★ Антидублікатний констрейнт ──'
\echo '   очікуємо помилку: друга ВІДКРИТА угода на той самий чат+гілку'
SAVEPOINT sp2;
INSERT INTO deals (chat_id, operation_type, from_currency, from_amount, from_method, confidence_score)
SELECT id, 'EXCHANGE', 'USD', 500, 'CASH', 0.9
FROM tg_chats WHERE tg_chat_id = -1001234567890;
ROLLBACK TO SAVEPOINT sp2;

\echo ''
\echo '── 5. Після закриття угоди нова створюється вільно ──'
UPDATE deals SET status = 'DONE', closed_at = now();
INSERT INTO deals (chat_id, operation_type, from_currency, from_amount, from_method, confidence_score)
SELECT id, 'CASHOUT', 'USD', 500, 'CASH', 0.9
FROM tg_chats WHERE tg_chat_id = -1001234567890;
SELECT public_no, status, operation_type FROM deals ORDER BY id;
\echo '   ✓ дві угоди в одному чаті: одна закрита, одна відкрита'

\echo ''
\echo '── 5b. Гранично довгі значення (ширина колонок) ──'
\echo '   USDT, USDC, MATIC мають поміщатися у валютні колонки'
UPDATE deals SET status='DONE', closed_at=now() WHERE closed_at IS NULL;
INSERT INTO deals (chat_id, thread_key, operation_type, from_currency, from_amount,
                   from_method, to_currency, to_method, confidence_score)
SELECT id, 'crypto-test', 'EXCHANGE', 'MATIC', 500, 'USDT_TRC20', 'USDT', 'CASH', 0.8
FROM tg_chats WHERE tg_chat_id = -1001234567890;

SELECT public_no, from_currency, to_currency, from_method
FROM deals WHERE thread_key = 'crypto-test';
\echo '   ✓ криптовалютні тікери записались'

\echo ''
\echo '── 6. Констрейнт узгодженості closed_at ──'
\echo '   очікуємо помилку: статус DONE без closed_at'
SAVEPOINT sp3;
UPDATE deals SET status = 'DONE', closed_at = NULL WHERE status <> 'DONE';
ROLLBACK TO SAVEPOINT sp3;

\echo ''
\echo '── 7. Констрейнт довіри (0..1) ──'
\echo '   очікуємо помилку: confidence_score = 1.5'
SAVEPOINT sp4;
UPDATE deals SET confidence_score = 1.5;
ROLLBACK TO SAVEPOINT sp4;

ROLLBACK;

\echo ''
\echo '════════════════════════════════════════════════════'
\echo ' Якщо вище було рівно 4 помилки (кроки 2, 4, 6, 7)'
\echo ' і крок 5b пройшов без помилки — схема правильна.'
\echo ' Дані відкочені.'
\echo '════════════════════════════════════════════════════'
