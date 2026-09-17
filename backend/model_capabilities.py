from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class ModelCapability(str, Enum):
    TEXT = "TEXT"
    TOOL_CALLING = "TOOL_CALLING"
    STRUCTURED_OUTPUT = "STRUCTURED_OUTPUT"
    VISION = "VISION"
    AUDIO_INPUT = "AUDIO_INPUT"


class CapabilityStatus(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class ModelFinish(str, Enum):
    COMPLETE = "COMPLETE"
    TRUNCATED = "TRUNCATED"
    CONTENT_FILTERED_OR_REFUSED = "CONTENT_FILTERED_OR_REFUSED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    TOOL_CALL = "TOOL_CALL"


@dataclass(frozen=True, slots=True)
class ModelResourceLimits:
    max_response_bytes: int = 1_048_576
    max_sse_event_bytes: int = 65_536
    max_stream_bytes: int = 1_048_576
    max_media_items: int = 4
    max_media_item_bytes: int = 4 * 1_024 * 1_024
    max_media_total_bytes: int = 8 * 1_024 * 1_024
    max_structured_payload_bytes: int = 65_536
    max_tool_argument_bytes: int = 32_768


DEFAULT_MODEL_RESOURCE_LIMITS = ModelResourceLimits()


class CapabilitySnapshot(BaseModel):
    """A non-secret, in-memory view of one routed capability."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    connection_id: str = Field(alias="connectionId")
    provider: str
    actual_model: str | None = Field(alias="actualModel")
    catalog_version: str | None = Field(alias="catalogVersion")
    capability: ModelCapability
    status: CapabilityStatus
    catalog_declared: bool = Field(alias="catalogDeclared")
    verified_at: str | None = Field(default=None, alias="verifiedAt")
    error_code: str | None = Field(default=None, alias="errorCode")
