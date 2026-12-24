"""Strict input models for the MCP tools. They are the single source of truth: the same models
validate calls in the gateway and generate the JSON schemas the MCP server advertises.
Note there is deliberately NO tenant/user field anywhere — identity comes from the signed context."""
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Priority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class AssetType(str, Enum):
    LAPTOP = "laptop"
    MONITOR = "monitor"
    PHONE = "phone"
    PRINTER = "printer"
    OTHER = "other"


class AssetStatus(str, Enum):
    IN_USE = "in_use"
    IN_STOCK = "in_stock"
    REPAIR = "repair"
    RETIRED = "retired"


class TicketStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateTicketInput(_Strict):
    title: str = Field(min_length=5, max_length=120, description="Short summary of the problem")
    description: str = Field(min_length=10, max_length=2000, description="What happened, and what was tried")
    priority: Priority = Priority.MEDIUM


class TicketStatusInput(_Strict):
    ticket_ref: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9]{2,30}-\d{1,8}$",
        description="Ticket reference such as ACME-00012. Omit to list your recent tickets.",
    )


class AssetSearchInput(_Strict):
    query: str | None = Field(default=None, max_length=100, description="Matches asset tag, model or serial number")
    asset_type: AssetType | None = None
    status: AssetStatus | None = None
    limit: int = Field(default=10, ge=1, le=25)


class UpdateTicketStatusInput(_Strict):
    ticket_ref: str = Field(pattern=r"^[A-Za-z0-9]{2,30}-\d{1,8}$", description="Ticket reference such as ACME-00012")
    status: TicketStatus
