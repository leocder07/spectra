"""Tests for AnthropicAdapter — mocked streaming Anthropic API."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spectra.entities.errors import SpectraRetryError
from spectra.infrastructure.anthropic_adapter import AnthropicAdapter


class _FakeStream:
    """Mock async context manager + async iterator for streaming responses."""

    def __init__(self, events: list, error: Exception | None = None):
        self._events = events
        self._error = error

    async def __aenter__(self):
        if self._error:
            raise self._error
        return self

    async def __aexit__(self, *args):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)


def _make_events(
    text: str = "response text",
    input_tokens: int = 100,
    output_tokens: int = 50,
):
    """Build fake streaming events for a standard response."""
    return [
        SimpleNamespace(
            type="message_start",
            message=SimpleNamespace(usage=SimpleNamespace(input_tokens=input_tokens)),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text=text),
        ),
        SimpleNamespace(
            type="message_delta",
            usage=SimpleNamespace(output_tokens=output_tokens),
        ),
    ]


@pytest.fixture
def adapter():
    """Create adapter with mocked client."""
    with patch("spectra.infrastructure.anthropic_adapter.anthropic.AsyncAnthropic") as mock_cls:
        mock_client = MagicMock()
        mock_cls.return_value = mock_client
        a = AnthropicAdapter(api_key="test-key")
        a._client = mock_client
        yield a, mock_client


class TestAnalyze:
    @pytest.mark.asyncio
    async def test_returns_response_text(self, adapter):
        a, client = adapter
        events = _make_events("hello world")
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        result = await a.analyze("system", "user", "model-1", 1000)
        assert result == "hello world"

    @pytest.mark.asyncio
    async def test_passes_params_to_client(self, adapter):
        a, client = adapter
        events = _make_events()
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys prompt", "user prompt", "claude-test", 2000)
        # Check only load-bearing kwargs; tolerate optional kwargs added by
        # adapter (output_config, cache_control, extra_headers, etc.).
        client.messages.stream.assert_called_once()
        call_kwargs = client.messages.stream.call_args.kwargs
        assert call_kwargs["model"] == "claude-test"
        assert call_kwargs["max_tokens"] == 2000
        assert call_kwargs["system"] == "sys prompt"
        assert call_kwargs["messages"] == [{"role": "user", "content": "user prompt"}]

    @pytest.mark.asyncio
    async def test_updates_last_usage(self, adapter):
        a, client = adapter
        events = _make_events(input_tokens=150, output_tokens=75)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_usage == (150, 75)


def _mock_thinking_response(
    text: str = "final answer",
    input_tokens: int = 200,
    output_tokens: int = 100,
):
    """Build a fake response with thinking + text blocks."""
    thinking_block = SimpleNamespace(type="thinking", thinking="reasoning...")
    text_block = SimpleNamespace(type="text", text=text)
    usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens)
    return SimpleNamespace(content=[thinking_block, text_block], usage=usage)


class _FakeThinkingStream:
    """Mock stream that returns a final message via get_final_message()."""

    def __init__(self, response, error=None):
        self._response = response
        self._error = error

    async def __aenter__(self):
        if self._error:
            raise self._error
        return self

    async def __aexit__(self, *args):
        pass

    async def get_final_message(self):
        return self._response


class TestAnalyzeWithThinking:
    @pytest.mark.asyncio
    async def test_returns_text_block(self, adapter):
        a, client = adapter
        resp = _mock_thinking_response("final answer")
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        result = await a.analyze_with_thinking("sys", "user", "model", 4000)
        assert result == "final answer"

    @pytest.mark.asyncio
    async def test_enables_adaptive_thinking(self, adapter):
        a, client = adapter
        resp = _mock_thinking_response()
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        await a.analyze_with_thinking("sys", "user", "model", 4000)
        call_kwargs = client.messages.stream.call_args.kwargs
        # Adaptive thinking is enabled; display mode (e.g. "summarized")
        # may also be configured but is not load-bearing for this test.
        assert call_kwargs["thinking"]["type"] == "adaptive"

    @pytest.mark.asyncio
    async def test_empty_response_returns_empty(self, adapter):
        a, client = adapter
        thinking_only = SimpleNamespace(type="thinking", thinking="hmm")
        usage = SimpleNamespace(input_tokens=50, output_tokens=25)
        resp = SimpleNamespace(content=[thinking_only], usage=usage)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        result = await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert result == ""

    @pytest.mark.asyncio
    async def test_updates_last_usage(self, adapter):
        a, client = adapter
        resp = _mock_thinking_response(input_tokens=300, output_tokens=150)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        await a.analyze_with_thinking("sys", "user", "model", 4000)
        assert a.last_usage == (300, 150)


class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_api_connection_error_becomes_spec002(self, adapter):
        import anthropic

        a, client = adapter
        client.messages.stream = MagicMock(
            return_value=_FakeStream([], error=anthropic.APIConnectionError(request=MagicMock()))
        )
        with pytest.raises(SpectraRetryError) as exc_info:
            await a.analyze("sys", "user", "model", 1000)
        assert exc_info.value.error.code == "SPEC-002"

    @pytest.mark.asyncio
    async def test_rate_limit_error_becomes_spec003(self, adapter):
        import anthropic

        a, client = adapter
        response = MagicMock()
        response.status_code = 429
        response.headers = {}
        client.messages.stream = MagicMock(
            return_value=_FakeStream(
                [],
                error=anthropic.RateLimitError(
                    message="rate limited",
                    response=response,
                    body=None,
                ),
            )
        )
        with pytest.raises(SpectraRetryError) as exc_info:
            await a.analyze("sys", "user", "model", 1000)
        assert exc_info.value.error.code == "SPEC-003"

    @pytest.mark.asyncio
    async def test_api_connection_error_in_thinking_mode(self, adapter):
        import anthropic

        a, client = adapter
        client.messages.stream = MagicMock(
            return_value=_FakeThinkingStream(None, error=anthropic.APIConnectionError(request=MagicMock()))
        )
        with pytest.raises(SpectraRetryError) as exc_info:
            await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert exc_info.value.error.code == "SPEC-002"

    @pytest.mark.asyncio
    async def test_rate_limit_error_in_thinking_mode(self, adapter):
        import anthropic

        a, client = adapter
        response = MagicMock()
        response.status_code = 429
        response.headers = {}
        client.messages.stream = MagicMock(
            return_value=_FakeThinkingStream(
                None,
                error=anthropic.RateLimitError(
                    message="rate limited",
                    response=response,
                    body=None,
                ),
            )
        )
        with pytest.raises(SpectraRetryError) as exc_info:
            await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert exc_info.value.error.code == "SPEC-003"


class TestClose:
    @pytest.mark.asyncio
    async def test_close_calls_client_close(self, adapter):
        a, client = adapter
        client.close = AsyncMock()
        await a.close()
        client.close.assert_called_once()


class TestLastUsage:
    def test_initial_usage_is_zero(self):
        with patch("spectra.infrastructure.anthropic_adapter.anthropic.AsyncAnthropic"):
            a = AnthropicAdapter(api_key="test")
            assert a.last_usage == (0, 0)


# ── Empty / malformed response edge cases ────────────────────


class TestEmptyResponse:
    @pytest.mark.asyncio
    async def test_no_content_blocks_returns_empty(self, adapter):
        a, client = adapter
        events = [
            SimpleNamespace(
                type="message_start",
                message=SimpleNamespace(usage=SimpleNamespace(input_tokens=10)),
            ),
            SimpleNamespace(
                type="message_delta",
                usage=SimpleNamespace(output_tokens=0),
            ),
        ]
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        result = await a.analyze("sys", "user", "model", 1000)
        assert result == ""

    @pytest.mark.asyncio
    async def test_empty_text_delta(self, adapter):
        a, client = adapter
        events = _make_events(text="")
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        result = await a.analyze("sys", "user", "model", 1000)
        assert result == ""

    @pytest.mark.asyncio
    async def test_whitespace_only_response(self, adapter):
        a, client = adapter
        events = _make_events(text="   \n  ")
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        result = await a.analyze("sys", "user", "model", 1000)
        assert result.strip() == ""

    @pytest.mark.asyncio
    async def test_zero_input_tokens(self, adapter):
        a, client = adapter
        events = _make_events(input_tokens=0, output_tokens=0)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_usage == (0, 0)


class TestThinkingEmptyResponse:
    @pytest.mark.asyncio
    async def test_no_text_blocks_returns_empty(self, adapter):
        a, client = adapter
        thinking_only = SimpleNamespace(type="thinking", thinking="deep thought")
        usage = SimpleNamespace(input_tokens=50, output_tokens=25)
        resp = SimpleNamespace(content=[thinking_only], usage=usage)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        result = await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert result == ""

    @pytest.mark.asyncio
    async def test_empty_content_list(self, adapter):
        a, client = adapter
        usage = SimpleNamespace(input_tokens=0, output_tokens=0)
        resp = SimpleNamespace(content=[], usage=usage)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        result = await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert result == ""

    @pytest.mark.asyncio
    async def test_text_block_empty_string(self, adapter):
        a, client = adapter
        text_block = SimpleNamespace(type="text", text="")
        usage = SimpleNamespace(input_tokens=10, output_tokens=5)
        resp = SimpleNamespace(content=[text_block], usage=usage)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        result = await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert result == ""


class TestAuthenticationError:
    @pytest.mark.asyncio
    async def test_authentication_error_raises_value_error(self, adapter):
        """AuthenticationError from Anthropic API raises ValueError with 'Invalid API key'."""
        import anthropic

        a, client = adapter
        response = MagicMock()
        response.status_code = 401
        response.headers = {}
        client.messages.stream = MagicMock(
            return_value=_FakeStream(
                [],
                error=anthropic.AuthenticationError(
                    message="invalid api key",
                    response=response,
                    body=None,
                ),
            )
        )
        with pytest.raises(ValueError, match="Invalid API key"):
            await a.analyze("sys", "user", "model", 1000)

    @pytest.mark.asyncio
    async def test_internal_server_error_raises_retry_error(self, adapter):
        """InternalServerError from Anthropic API raises SpectraRetryError (SPEC-002)."""
        import anthropic

        a, client = adapter
        response = MagicMock()
        response.status_code = 500
        response.headers = {}
        client.messages.stream = MagicMock(
            return_value=_FakeStream(
                [],
                error=anthropic.InternalServerError(
                    message="internal server error",
                    response=response,
                    body=None,
                ),
            )
        )
        with pytest.raises(SpectraRetryError) as exc_info:
            await a.analyze("sys", "user", "model", 1000)
        assert exc_info.value.error.code == "SPEC-002"


class TestMultipleContentBlocks:
    @pytest.mark.asyncio
    async def test_multiple_text_deltas_concatenated(self, adapter):
        a, client = adapter
        events = [
            SimpleNamespace(
                type="message_start",
                message=SimpleNamespace(usage=SimpleNamespace(input_tokens=50)),
            ),
            SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(text="hello "),
            ),
            SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(text="world"),
            ),
            SimpleNamespace(
                type="message_delta",
                usage=SimpleNamespace(output_tokens=10),
            ),
        ]
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        result = await a.analyze("sys", "user", "model", 1000)
        assert result == "hello world"


# ── Prompt caching (ADR-024 Part A) ───────────────────────────


def _make_cache_events(
    text: str = "ok",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
):
    """Build streaming events that include cache-token usage fields."""
    return [
        SimpleNamespace(
            type="message_start",
            message=SimpleNamespace(
                usage=SimpleNamespace(
                    input_tokens=input_tokens,
                    cache_creation_input_tokens=cache_creation_input_tokens,
                    cache_read_input_tokens=cache_read_input_tokens,
                ),
            ),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text=text),
        ),
        SimpleNamespace(
            type="message_delta",
            usage=SimpleNamespace(output_tokens=output_tokens),
        ),
    ]


class TestPromptCacheBreakpoint:
    """Adapter must emit ``cache_control`` markers when a breakpoint is given."""

    @pytest.mark.asyncio
    async def test_no_breakpoint_sends_plain_string_system(self, adapter):
        """Backward-compat: omitting cache_breakpoint_index keeps system as a string."""
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        await a.analyze("plain system prompt", "user", "model", 1000)
        call_kwargs = client.messages.stream.call_args.kwargs
        assert call_kwargs["system"] == "plain system prompt"

    @pytest.mark.asyncio
    async def test_breakpoint_splits_system_into_cached_prefix(self, adapter):
        """When given an index, system becomes a list with cache_control on the prefix."""
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        prompt = "stable preamble.SUFFIX"
        prefix_len = len("stable preamble.")
        await a.analyze(
            system_prompt=prompt,
            user_prompt="user",
            model="model",
            max_tokens=1000,
            cache_breakpoint_index=prefix_len,
        )
        call_kwargs = client.messages.stream.call_args.kwargs
        system_blocks = call_kwargs["system"]
        assert isinstance(system_blocks, list)
        assert system_blocks[0]["text"] == "stable preamble."
        assert system_blocks[0]["cache_control"] == {"type": "ephemeral"}
        # The dynamic suffix follows uncached
        assert system_blocks[1]["text"] == "SUFFIX"
        assert "cache_control" not in system_blocks[1]

    @pytest.mark.asyncio
    async def test_breakpoint_at_end_omits_empty_suffix(self, adapter):
        """If the entire system is cacheable, no empty suffix block is emitted."""
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        prompt = "fully cacheable"
        await a.analyze(
            system_prompt=prompt,
            user_prompt="user",
            model="model",
            max_tokens=1000,
            cache_breakpoint_index=len(prompt),
        )
        call_kwargs = client.messages.stream.call_args.kwargs
        system_blocks = call_kwargs["system"]
        assert len(system_blocks) == 1
        assert system_blocks[0]["text"] == "fully cacheable"
        assert system_blocks[0]["cache_control"] == {"type": "ephemeral"}

    @pytest.mark.asyncio
    async def test_thinking_call_supports_cache_breakpoint(self, adapter):
        """analyze_with_thinking accepts cache_breakpoint_index too."""
        a, client = adapter
        resp = _mock_thinking_response()
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        prompt = "preamble.tail"
        await a.analyze_with_thinking(
            system_prompt=prompt,
            user_prompt="u",
            model="m",
            max_tokens=2000,
            cache_breakpoint_index=len("preamble."),
        )
        call_kwargs = client.messages.stream.call_args.kwargs
        system_blocks = call_kwargs["system"]
        assert isinstance(system_blocks, list)
        assert system_blocks[0]["cache_control"] == {"type": "ephemeral"}

    @pytest.mark.asyncio
    async def test_zero_or_negative_breakpoint_disables_cache(self, adapter):
        """An index of 0 (nothing to cache) falls back to the plain-string form."""
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        await a.analyze(
            system_prompt="prompt",
            user_prompt="user",
            model="model",
            max_tokens=1000,
            cache_breakpoint_index=0,
        )
        call_kwargs = client.messages.stream.call_args.kwargs
        assert call_kwargs["system"] == "prompt"


class TestPromptCacheUsage:
    """Adapter must read cache token counts from the streaming usage block."""

    @pytest.mark.asyncio
    async def test_records_cache_creation_tokens(self, adapter):
        a, client = adapter
        events = _make_cache_events(cache_creation_input_tokens=4000)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_cache_usage.creation_tokens == 4000
        assert a.last_cache_usage.read_tokens == 0

    @pytest.mark.asyncio
    async def test_records_cache_read_tokens(self, adapter):
        a, client = adapter
        events = _make_cache_events(cache_read_input_tokens=3500)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_cache_usage.read_tokens == 3500

    @pytest.mark.asyncio
    async def test_resets_cache_usage_each_call(self, adapter):
        a, client = adapter
        # First call populates
        client.messages.stream = MagicMock(
            return_value=_FakeStream(_make_cache_events(cache_creation_input_tokens=2000)),
        )
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_cache_usage.creation_tokens == 2000
        # Second call without cache fields resets to zero
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        await a.analyze("sys", "user", "model", 1000)
        assert a.last_cache_usage.creation_tokens == 0
        assert a.last_cache_usage.read_tokens == 0

    @pytest.mark.asyncio
    async def test_thinking_call_records_cache_usage(self, adapter):
        a, client = adapter
        usage = SimpleNamespace(
            input_tokens=200,
            output_tokens=100,
            cache_creation_input_tokens=1500,
            cache_read_input_tokens=800,
        )
        text_block = SimpleNamespace(type="text", text="ok")
        resp = SimpleNamespace(content=[text_block], usage=usage)
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(resp))
        await a.analyze_with_thinking("sys", "user", "model", 2000)
        assert a.last_cache_usage.creation_tokens == 1500
        assert a.last_cache_usage.read_tokens == 800

    def test_initial_cache_usage_is_zero(self):
        with patch("spectra.infrastructure.anthropic_adapter.anthropic.AsyncAnthropic"):
            a = AnthropicAdapter(api_key="test")
            assert a.last_cache_usage.creation_tokens == 0
            assert a.last_cache_usage.read_tokens == 0


# ── Unusable replies on always-thinking models (ADR-028) ──────


class TestIncompleteReplies:
    """A refusal or a cut-off reply must say so before SPEC-005 fires."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reason", "details", "expected"),
        [
            ("refusal", SimpleNamespace(category="cyber"), "declined the request (category: cyber)"),
            ("refusal", None, "declined the request (category: none given)"),
            ("max_tokens", None, "cut off at max_tokens"),
        ],
    )
    async def test_both_call_paths_log_the_reason(self, adapter, caplog, reason, details, expected):
        a, client = adapter
        events = _make_events("")
        events[-1].delta = SimpleNamespace(stop_reason=reason, stop_details=details)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "claude-opus-5-5", 1000)
        assert expected in caplog.text

        caplog.clear()
        response = _mock_thinking_response("")
        response.stop_reason, response.stop_details = reason, details
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(response))
        await a.analyze_with_thinking("sys", "user", "claude-opus-5-5", 1000)
        assert expected in caplog.text

    @pytest.mark.asyncio
    async def test_normal_stop_logs_nothing(self, adapter, caplog):
        a, client = adapter
        events = _make_events("ok")
        events[-1].delta = SimpleNamespace(stop_reason="end_turn", stop_details=None)
        client.messages.stream = MagicMock(return_value=_FakeStream(events))
        await a.analyze("sys", "user", "claude-opus-5-5", 1000)
        assert caplog.text == ""

    @pytest.mark.asyncio
    async def test_no_call_sends_a_parameter_opus_5_5_rejects(self, adapter):
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        await a.analyze("sys", "user", "claude-opus-5-5", 1000, effort="medium")
        plain = client.messages.stream.call_args.kwargs
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(_mock_thinking_response()))
        await a.analyze_with_thinking("sys", "user", "claude-opus-5-5", 1000, "medium", 80_000)
        thinking = client.messages.stream.call_args.kwargs
        assert "thinking" not in plain
        assert thinking["thinking"]["type"] == "adaptive"
        for sent in (plain, thinking):
            assert not {"temperature", "top_p", "top_k", "tool_choice"} & set(sent)
            assert sent["output_config"]["effort"] == "medium"
            assert sent["messages"][-1]["role"] == "user"


class TestModelLimits:
    """Requests leave out settings the chosen model answers with a 400."""

    @staticmethod
    async def _analyze(adapter, model: str) -> dict:
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeStream(_make_events()))
        await a.analyze("sys", "user", model, 80_000, effort="high")
        return client.messages.stream.call_args.kwargs

    @staticmethod
    async def _think(adapter, model: str, max_tokens: int = 64_000) -> dict:
        a, client = adapter
        client.messages.stream = MagicMock(return_value=_FakeThinkingStream(_mock_thinking_response()))
        await a.analyze_with_thinking("sys", "user", model, max_tokens, effort="high", task_budget_tokens=80_000)
        return client.messages.stream.call_args.kwargs

    @pytest.mark.asyncio
    async def test_haiku_gets_no_effort_and_capped_output(self, adapter):
        sent = await self._analyze(adapter, "claude-haiku-4-5")
        assert "output_config" not in sent
        assert sent["max_tokens"] == 64_000

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", ["claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-4-6"])
    async def test_other_models_keep_effort_and_output_limit(self, adapter, model):
        sent = await self._analyze(adapter, model)
        assert sent["output_config"] == {"effort": "high"}
        assert sent["max_tokens"] == 80_000

    @pytest.mark.asyncio
    async def test_haiku_critique_uses_fixed_thinking_budget(self, adapter):
        sent = await self._think(adapter, "claude-haiku-4-5")
        assert sent["thinking"] == {"type": "enabled", "budget_tokens": 16_000}
        assert "output_config" not in sent
        assert "extra_headers" not in sent

    @pytest.mark.asyncio
    async def test_haiku_omits_thinking_when_output_limit_is_too_small(self, adapter):
        sent = await self._think(adapter, "claude-haiku-4-5", max_tokens=2_000)
        assert "thinking" not in sent

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", ["claude-opus-4-6", "claude-sonnet-4-6"])
    async def test_critique_drops_task_budget_where_unsupported(self, adapter, model):
        sent = await self._think(adapter, model)
        assert sent["output_config"] == {"effort": "high"}
        assert sent["thinking"]["type"] == "adaptive"
        assert "extra_headers" not in sent

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-opus-5-6", "claude-opus-4-7"])
    async def test_critique_keeps_task_budget_where_supported(self, adapter, model):
        sent = await self._think(adapter, model)
        assert sent["output_config"] == {"effort": "high", "task_budget": {"type": "tokens", "total": 80_000}}
        assert sent["extra_headers"] == {"anthropic-beta": "task-budgets-2026-03-13"}
