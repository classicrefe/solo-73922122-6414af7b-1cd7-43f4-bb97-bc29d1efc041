"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

Op = Literal["add", "update", "delete"]


class EntryChangeIn(BaseModel):
    op: Op
    term: str = Field(min_length=1)
    new_reading: Optional[str] = Field(default=None)


class TicketSubmitIn(BaseModel):
    changes: List[EntryChangeIn] = Field(min_length=1)
    note: Optional[str] = None


class EntryOut(BaseModel):
    term: str
    reading: str
    version: int
    updated_at: str


class TokenOut(BaseModel):
    surface: str
    reading: str


class SentenceReadingOut(BaseModel):
    program_code: str
    sentence_no: int
    text: str
    reading: str
    tokens: List[TokenOut]


class PreviewSentenceOut(BaseModel):
    program_code: str
    sentence_no: int
    text: str
    old_reading: str
    new_reading: str
    old_tokens: List[TokenOut]
    new_tokens: List[TokenOut]


class ChangeOut(BaseModel):
    op: Op
    term: str
    old_reading: Optional[str]
    new_reading: Optional[str]
    old_version: Optional[int]


class EntryDiff(BaseModel):
    term: str
    op: Op
    expected: Optional[str]
    actual: Optional[str]
    kind: str  # value_changed | term_missing | term_already_exists | version_changed


class SentenceDiff(BaseModel):
    program_code: str
    sentence_no: int
    text: Optional[str]
    preview_old_reading: Optional[str]
    preview_new_reading: Optional[str]
    current_old_reading: Optional[str]
    current_new_reading: Optional[str]
    kind: str  # old_changed | new_changed | newly_affected | missing


class TicketOut(BaseModel):
    ticket_no: str
    status: str
    note: Optional[str]
    created_at: str
    confirmed_at: Optional[str]
    reject_reason: Optional[str]
    changes: List[ChangeOut]
    affected_sentences: List[PreviewSentenceOut]
    diff: Optional[dict] = None
