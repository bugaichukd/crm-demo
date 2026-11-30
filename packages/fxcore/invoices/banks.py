"""Розбір банківських реквізитів із вільного тексту."""

from __future__ import annotations

import re

_LABELS = (
    ("iban", re.compile(r"^\s*IBAN\b", re.IGNORECASE)),
    ("swift", re.compile(r"^\s*(SWIFT|BIC)\b", re.IGNORECASE)),
    ("bank", re.compile(r"^\s*(Banka|Bank\s*name|Bank)\b", re.IGNORECASE)),
)

# Рядки, які не є назвою банку, навіть якщо починаються схоже.
_SKIP = re.compile(
    r"^\s*(Beneficiary|Account|Routing|ABA|Recipient|Получател|Назначени"
    r"|Bank\s*address|Адрес)", re.IGNORECASE)

# Як виглядає IBAN: дві літери країни, дві цифри, далі від 11 до 30
# літер і цифр. Пробіли всередині не рахуються — їх ставлять для
# читабельності.
_IBAN = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")

# Як виглядає SWIFT (він же BIC): шість літер, дві літери або цифри, і
# необовʼязкові ще три.
_SWIFT = re.compile(r"^[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?$")


def _looks_iban(value: str) -> bool:
    return bool(_IBAN.match(re.sub(r"[\s-]", "", value).upper()))


def _looks_swift(value: str) -> bool:
    return bool(_SWIFT.match(re.sub(r"[\s-]", "", value).upper()))


def bank(notes: str) -> dict[str, str]:
    """Витягти IBAN, SWIFT і назву банку з набору реквізитів.

    Реквізити зберігаються вільним текстом — так, як їх вставив оператор,
    бо в різних компаній цей блок різний (див. Preset). Тут єдине місце,
    де вільний текст розбирається на поля.

    Два проходи, і порядок має значення. Спершу беремо те, що підписано:
    підпис — це пряма вказівка людини, і сперечатися з нею нема про що.
    Потім, для рядків без підпису, дивимось на вигляд самого значення:
    IBAN і SWIFT ні з чим не сплутаєш, а те, що лишилось і не схоже ні
    на що, — назва банку.

    Другий прохід потрібен тому, що людина, яку попросили «вставити
    реквізити», вставляє їх так, як вони лежать у неї: три рядки без
    жодних підписів. Вимагати підписи означає вимагати ручної роботи
    рівно там, де ми її прибираємо.

    Чого не знайшлося, те лишається порожнім.
    """
    found: dict[str, str] = {}
    rest: list[str] = []

    for raw in notes.splitlines():
        line = raw.strip()
        if not line:
            continue
        # Відсів іде ПЕРЕД розбором підписів, а не після. «Bank address»
        # починається з «Bank», і підпис банку ловив його першим — у
        # документ ішла адреса замість назви банку. Чуже відкидаємо
        # одразу, щоб воно взагалі не доходило до розбору.
        if _SKIP.match(line):
            continue
        for key, pattern in _LABELS:
            if not pattern.match(line):
                continue
            _, sep, value = line.partition(":")
            value = (value if sep else line.split(maxsplit=1)[-1]).strip()
            if value and key not in found:
                found[key] = value
            break
        else:
            rest.append(line)

    for line in rest:
        # Підпис, який ми не знаємо («Account holder's name: …»), теж не
        # має потрапити в назву банку цілим рядком.
        value = line.partition(":")[2].strip() or line
        if "iban" not in found and _looks_iban(value):
            found["iban"] = value
        elif "swift" not in found and _looks_swift(value):
            found["swift"] = value
        elif "bank" not in found and ":" not in line:
            found["bank"] = line

    return found
