import json
import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class Intent(str, Enum):
    KNOWLEDGE = "knowledge_question"
    CREATE_TICKET = "create_ticket"
    CHECK_TICKET = "check_ticket_status"
    UPDATE_TICKET = "update_ticket_status"
    SEARCH_ASSETS = "search_assets"
    CLARIFY = "clarify"


class Route(BaseModel):
    """Validated shape of the router LLM's JSON output."""

    model_config = ConfigDict(extra="ignore")
    intent: Intent
    arguments: dict[str, Any] = Field(default_factory=dict)
    clarification: str | None = None

    @field_validator("arguments", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return {} if v is None else v

    @field_validator("clarification", mode="before")
    @classmethod
    def _clean_clarification(cls, v):
        return v.strip()[:300] if isinstance(v, str) and v.strip() else None


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_route(text: str) -> Route | None:
    """Parse the router output. Returns None for anything malformed — the caller then falls back
    to the safe read-only default (a knowledge question), never to an action."""
    t = _FENCE.sub("", text.strip())
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return Route.model_validate(json.loads(t[start : end + 1]))
    except (ValueError, ValidationError):
        return None
