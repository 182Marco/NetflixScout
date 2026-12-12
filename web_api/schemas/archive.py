"""Bodies of the archive endpoints (`web_api/contracts/archive.md`)."""
from __future__ import annotations

from pydantic import BaseModel


class ChatSummary(BaseModel):
    chat_id: str
    title: str
    created_at: str
    updated_at: str
    turns: int
    live: bool


class ChatList(BaseModel):
    chats: list[ChatSummary]
    max_chats: int


class ChatMessage(BaseModel):
    seq: int
    role: str
    content: str
    created_at: str
    interrupted: bool = False


class ChatDetail(ChatSummary):
    messages: list[ChatMessage]


class ConversationResumed(BaseModel):
    conversation_id: str
    turns_completed: int
    resumed: bool
