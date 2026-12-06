"""LLM chat integration (PLAN.md §9)."""

from app.llm.backend import create_chat_service
from app.llm.service import ChatService

__all__ = ["ChatService", "create_chat_service"]
