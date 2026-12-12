from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MessageRequest(BaseModel):
    """Body of `POST /conversations/{id}/messages`. The maximum length is a setting, checked by the route.

    `preferences` is deliberately untyped here: its fields are validated one by one by
    `preferences.resolve_preferences`, so a wrong value never turns the request into a 422.
    """

    model_config = ConfigDict(extra="forbid")

    content: str
    preferences: Any = None
    # Client-chosen token of this turn: a Stop names it, so it cannot hit another turn or get lost.
    turn_id: str | None = Field(default=None, max_length=64)

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must not be blank")
        return value


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: str | None = Field(default=None, max_length=64)
