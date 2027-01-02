"""Tests for OpenAIAdapter — the real OpenAI SDK against an httpx mock transport.

Driving the actual ``openai.AsyncOpenAI`` client (instead of mocking the SDK)
pins the wire format: the JSON body Spectra sends to ``/v1/responses`` and
the response shape it parses back.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx
import openai
import pytest

from spectra.entities.errors import SpectraRetryError
from spectra.entities.models import CacheUsage
from spectra.infrastructure.openai_adapter import _REASONING_HEADROOM_TOKENS, OpenAIAdapter

_KEY = "sk-test-0123456789abcdef0123456789"


_DEFAULT_USAGE: dict[str, object] = {
    "input_tokens": 1200,
    "input_tokens_details": {"cached_tokens": 1024},
    "output_tokens": 300,
    "output_tokens_details": {"reasoning_tokens": 200},
    "total_tokens": 1500,
}


def _message(text: str) -> dict[str, object]:
    """One assistant message output item carrying ``text``."""
    content = [{"type": "output_text", "text": text, "annotations": []}]
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": content}


def _response_body(
    text: str = '{"findings": []}',
    *,
    status: str = "completed",
    usage: dict[str, object] | None = None,
) -> dict[str, object]:
    """Minimal ``/v1/responses`` payload with one assistant message."""
    body: dict[str, object] = {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6.3-astra",
        "status": status,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "output": [_message(text)],
        "usage": usage or _DEFAULT_USAGE,
    }
    if status == "incomplete":
        body["incomplete_details"] = {"reason": "max_output_tokens"}
    return body


class _Recorder:
    """httpx handler that records requests and replays one canned response."""

    def __init__(self, status_code: int = 200, body: dict[str, object] | None = None) -> None:
        self.status_code = status_code
        self.body = body if body is not None else _response_body()
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status_code, json=self.body)

    @property
    def last_json(self) -> dict[str, object]:
        return json.loads(self.requests[-1].content)


async def _adapter_with(handler: Callable[[httpx.Request], httpx.Response]) -> OpenAIAdapter:
    """Build an adapter whose client talks to ``handler`` instead of the network."""
    adapter = OpenAIAdapter(api_key=_KEY)
    await adapter.close()  # drop the real pool built by __init__
    adapter._client = openai.AsyncOpenAI(
        api_key=_KEY,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    adapter._closed = False
    return adapter


class TestConstruction:
    @pytest.mark.parametrize("key", ["", "   ", "your-key-here", "sk-your-key-here"])
    def test_rejects_missing_or_placeholder_key(self, key: str) -> None:
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            OpenAIAdapter(api_key=key)

    async def test_sdk_retries_disabled_so_retry_decorator_owns_backoff(self) -> None:
        adapter = OpenAIAdapter(api_key=_KEY)
        try:
            assert adapter._client.max_retries == 0
        finally:
            await adapter.close()


class TestRequestShape:
    async def test_maps_gateway_call_onto_responses_api(self) -> None:
        recorder = _Recorder()
        adapter = await _adapter_with(recorder)
        try:
            text = await adapter.analyze("SYSTEM", "USER", "gpt-6.3-astra", 80_000, effort="xhigh")
        finally:
            await adapter.close()

        assert text == '{"findings": []}'
        assert recorder.requests[-1].url.path == "/v1/responses"
        body = recorder.last_json
        assert body["model"] == "gpt-6.3-astra"
        assert body["instructions"] == "SYSTEM"
        assert body["input"] == "USER"
        assert body["reasoning"] == {"effort": "xhigh"}
        assert body["max_output_tokens"] == 80_000 + _REASONING_HEADROOM_TOKENS
        assert body["store"] is False
        assert "prompt_cache_key" not in body

    async def test_omits_reasoning_when_no_effort(self) -> None:
        recorder = _Recorder()
        adapter = await _adapter_with(recorder)
        try:
            await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert "reasoning" not in recorder.last_json

    @pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
    async def test_every_spectra_effort_level_is_sent_verbatim(self, effort: str) -> None:
        recorder = _Recorder()
        adapter = await _adapter_with(recorder)
        try:
            await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000, effort=effort)
        finally:
            await adapter.close()
        assert recorder.last_json["reasoning"] == {"effort": effort}

    async def test_cache_breakpoint_becomes_stable_prompt_cache_key(self) -> None:
        recorder = _Recorder()
        adapter = await _adapter_with(recorder)
        try:
            await adapter.analyze("PREFIX|run-a", "U", "gpt-6.3-astra", 1_000, cache_breakpoint_index=6)
            await adapter.analyze("PREFIX|run-b", "U", "gpt-6.3-astra", 1_000, cache_breakpoint_index=6)
            await adapter.analyze("OTHER!|run-a", "U", "gpt-6.3-astra", 1_000, cache_breakpoint_index=6)
        finally:
            await adapter.close()
        keys = [json.loads(r.content)["prompt_cache_key"] for r in recorder.requests]
        assert keys[0] == keys[1]  # same cacheable prefix, different dynamic suffix
        assert keys[0] != keys[2]
        assert keys[0].startswith("spectra-")

    async def test_thinking_call_uses_same_request_and_ignores_task_budget(self) -> None:
        recorder = _Recorder()
        adapter = await _adapter_with(recorder)
        try:
            text = await adapter.analyze_with_thinking(
                "S", "U", "gpt-6.3-astra", 64_000, effort="high", task_budget_tokens=80_000
            )
        finally:
            await adapter.close()
        body = recorder.last_json
        assert text == '{"findings": []}'
        assert body["reasoning"] == {"effort": "high"}
        assert "thinking" not in body
        assert "task_budget" not in json.dumps(body)


class TestUsage:
    async def test_records_tokens_and_cache_reads(self) -> None:
        adapter = await _adapter_with(_Recorder())
        try:
            await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert adapter.last_usage == (1200, 300)
        assert adapter.last_cache_usage == CacheUsage(creation_tokens=0, read_tokens=1024)

    async def test_missing_usage_resets_to_zero(self) -> None:
        body = _response_body()
        body["usage"] = None
        adapter = await _adapter_with(_Recorder(body=body))
        try:
            await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert adapter.last_usage == (0, 0)
        assert adapter.last_cache_usage == CacheUsage()

    async def test_incomplete_response_logs_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        adapter = await _adapter_with(_Recorder(body=_response_body("partial", status="incomplete")))
        try:
            with caplog.at_level(logging.WARNING, logger="spectra.adapter"):
                text = await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert text == "partial"
        assert "max_output_tokens" in caplog.text


class TestErrorMapping:
    async def test_rate_limit_maps_to_spec_003(self) -> None:
        adapter = await _adapter_with(_Recorder(429, {"error": {"message": "slow down"}}))
        try:
            with pytest.raises(SpectraRetryError) as info:
                await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert info.value.error.code == "SPEC-003"

    async def test_server_error_maps_to_spec_002(self) -> None:
        adapter = await _adapter_with(_Recorder(500, {"error": {"message": "boom"}}))
        try:
            with pytest.raises(SpectraRetryError) as info:
                await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert info.value.error.code == "SPEC-002"

    async def test_connection_error_maps_to_spec_002(self) -> None:
        def _refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        adapter = await _adapter_with(_refuse)
        try:
            with pytest.raises(SpectraRetryError) as info:
                await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
        assert info.value.error.code == "SPEC-002"

    async def test_bad_key_raises_value_error_naming_env_var(self) -> None:
        adapter = await _adapter_with(_Recorder(401, {"error": {"message": "bad key"}}))
        try:
            with pytest.raises(ValueError, match="OPENAI_API_KEY"):
                await adapter.analyze("S", "U", "gpt-6.3-astra", 1_000)
        finally:
            await adapter.close()
