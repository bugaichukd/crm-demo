"""Усі ORM-моделі. Імпорт тут потрібен, щоб Alembic їх бачив."""

from fxcore.models.attachment import Attachment
from fxcore.models.base import Base
from fxcore.models.chat import TgChat
from fxcore.models.deal import (
    Deal,
    DealComment,
    DealFieldSource,
    DealMessage,
    DealRevision,
)
from fxcore.models.invoice import Invoice, InvoicePreset
from fxcore.models.lexicon import LexiconCandidate, LexiconTerm
from fxcore.models.message import TgMessage
from fxcore.models.saved_text import SavedText
from fxcore.models.state import StaffState
from fxcore.models.tariff import ClientTariff
from fxcore.models.user import Session, User

__all__ = [
    "Base",
    "User",
    "Session",
    "TgChat",
    "TgMessage",
    "Deal",
    "DealComment",
    "DealFieldSource",
    "DealRevision",
    "DealMessage",
    "Attachment",
    "SavedText",
    "Invoice",
    "InvoicePreset",
    "LexiconTerm",
    "LexiconCandidate",
    "StaffState",
    "ClientTariff",
]
