from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .model_adapter import ModelMediaInput, ModelMediaType, ModelMessage, ModelRequest
from .model_capabilities import ModelCapability, ModelFinish
from .tool_registry import ToolDefinition


@dataclass(frozen=True, slots=True)
class CapabilityProbeResult:
    available: bool
    error_code: str | None = None


class CapabilityProbe:
    """Small, non-destructive checks run only when a user tests a connection."""

    TIMEOUT_SECONDS = 10
    MAX_TOKENS = 32
    _TOOL_NAME = "capability_probe"
    _IMAGE = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDAT\x08\xd7c\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    _AUDIO = (
        b"RIFF&\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x40\x1f\x00\x00"
        b"\x80>\x00\x00\x02\x00\x10\x00data\x02\x00\x00\x00\x00\x00"
    )

    def __init__(self, model: object) -> None:
        self._model = model

    async def verify(self, capability: ModelCapability) -> CapabilityProbeResult:
        try:
            async with asyncio.timeout(self.TIMEOUT_SECONDS):
                response = await self._model.complete(self._request(capability))
        except asyncio.TimeoutError:
            return CapabilityProbeResult(False, "MODEL_TIMEOUT")
        except Exception as exc:
            code = getattr(exc, "code", None)
            return CapabilityProbeResult(False, code if isinstance(code, str) else "MODEL_CAPABILITY_NOT_VERIFIED")
        return self._validate(capability, response)

    def _request(self, capability: ModelCapability) -> ModelRequest:
        if capability is ModelCapability.TOOL_CALLING:
            return ModelRequest(
                messages=[ModelMessage(
                    role="user",
                    content="Call capability_probe with {\"ok\": true}. Do not explain.",
                )],
                max_tokens=self.MAX_TOKENS,
                tools=[ToolDefinition(
                    name=self._TOOL_NAME,
                    description="A connection capability check. It is never executed.",
                    inputSchema={
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"}},
                        "required": ["ok"],
                        "additionalProperties": False,
                    },
                )],
            )
        if capability is ModelCapability.STRUCTURED_OUTPUT:
            return ModelRequest(
                messages=[ModelMessage(role="user", content="Return the required JSON object only.")],
                max_tokens=self.MAX_TOKENS,
                responseSchema={
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"],
                    "additionalProperties": False,
                },
            )
        if capability is ModelCapability.VISION:
            return ModelRequest(
                messages=[ModelMessage(
                    role="user",
                    content="What is the dominant color of the attached image? Reply with one uppercase word.",
                )],
                max_tokens=self.MAX_TOKENS,
                media=[ModelMediaInput(mediaType=ModelMediaType.IMAGE, mimeType="image/png", data=self._IMAGE)],
            )
        if capability is ModelCapability.AUDIO_INPUT:
            return ModelRequest(
                messages=[ModelMessage(
                    role="user",
                    content="What is the sample rate in Hz of the attached WAV? Reply with only the integer.",
                )],
                max_tokens=self.MAX_TOKENS,
                media=[ModelMediaInput(mediaType=ModelMediaType.AUDIO, mimeType="audio/wav", data=self._AUDIO)],
            )
        return ModelRequest(
            messages=[ModelMessage(role="user", content="Reply with exactly OK.")],
            max_tokens=self.MAX_TOKENS,
        )

    def _validate(self, capability: ModelCapability, response: object) -> CapabilityProbeResult:
        finish = getattr(response, "finish", None)
        if capability is ModelCapability.TOOL_CALLING:
            calls = getattr(response, "tool_calls", ())
            matched = any(
                getattr(call, "name", None) == self._TOOL_NAME
                and getattr(call, "arguments", None) == {"ok": True}
                for call in calls
            )
            if finish is ModelFinish.TOOL_CALL and matched:
                return CapabilityProbeResult(True)
            return CapabilityProbeResult(False, "MODEL_CAPABILITY_NOT_VERIFIED")
        if finish is not ModelFinish.COMPLETE:
            return CapabilityProbeResult(False, "MODEL_CAPABILITY_NOT_VERIFIED")
        if capability is ModelCapability.STRUCTURED_OUTPUT:
            if getattr(response, "structured_output", None) == {"ok": True}:
                return CapabilityProbeResult(True)
            return CapabilityProbeResult(False, "MODEL_CAPABILITY_NOT_VERIFIED")
        expected = {
            ModelCapability.VISION: "RED",
            ModelCapability.AUDIO_INPUT: "8000",
            ModelCapability.TEXT: "OK",
        }[capability]
        text = str(getattr(response, "text", "")).strip()
        if capability is ModelCapability.TEXT:
            text = text.rstrip(".!。！").strip()
        if text == expected:
            return CapabilityProbeResult(True)
        return CapabilityProbeResult(False, "MODEL_CAPABILITY_NOT_VERIFIED")
