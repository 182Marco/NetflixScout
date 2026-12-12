from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ConversationCreated(BaseModel):
    conversation_id: str
    created_at: str


class ConversationInfo(BaseModel):
    """`busy`: a turn is still running (also when its client left); `turns_completed`: turns whose
    history is committed, which tells a client that lost its stream whether to send again."""

    conversation_id: str
    busy: bool
    turns_completed: int


class ConversationCancelled(BaseModel):
    """How the Stop ended. `status`: `cancelled` (stopped, partial answer committed), `completed` (the turn had
    already finished: `answer` is its full text), `pending` (the turn has not started or is still winding down:
    the Stop is kept for it) or `none` (nothing to stop). `persisted`: the exchange is in the archive."""

    conversation_id: str
    status: str
    persisted: bool = True
    answer: str | None = None
    # The film and show cards of a completed turn, the same `lists` the stream sent (empty otherwise).
    lists: list[dict[str, Any]] = Field(default_factory=list)
    busy: bool
    turns_completed: int


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorBody(BaseModel):
    error: ErrorDetail
