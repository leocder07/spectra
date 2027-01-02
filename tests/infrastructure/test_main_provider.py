"""Composition-root wiring for ``--provider`` (Anthropic default, OpenAI sibling)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.infrastructure.anthropic_adapter import AnthropicAdapter
from spectra.infrastructure.logging_decorator import LoggingDecorator
from spectra.infrastructure.main import (
    _agent_timeout_for,
    _build_adapter,
    _composite_model_versions,
    _make_cache_key_factory,
    _run_analysis,
    _wire_dependencies,
)
from spectra.infrastructure.openai_adapter import OpenAIAdapter

_REPO = "https://github.com/test/repo"
_OUT = "/tmp/spectra-provider-test.html"  # noqa: S108 — never written: the run fails on the key check first


class TestAdapterSelection:
    async def test_anthropic_is_the_default(self) -> None:
        deps = _wire_dependencies("sk-ant-real-key-12345")
        try:
            assert isinstance(deps.adapter, AnthropicAdapter)
            assert isinstance(deps.gateway, LoggingDecorator)
        finally:
            await deps.adapter.close()

    async def test_openai_provider_wires_openai_adapter_behind_same_chain(self) -> None:
        deps = _wire_dependencies("sk-test-0123456789abcdef", "openai")
        try:
            assert isinstance(deps.adapter, OpenAIAdapter)
            assert isinstance(deps.gateway, LoggingDecorator)
        finally:
            await deps.adapter.close()

    async def test_build_adapter_rejects_placeholder_openai_key(self) -> None:
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            _build_adapter("your-key-here", "openai")


class TestApiKeyResolution:
    async def test_openai_provider_requires_openai_key(self) -> None:
        env = {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}
        with patch.dict("os.environ", env, clear=True), pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
            await _run_analysis(AnalyzeOptions(_REPO, _OUT, agent_overrides={"provider": "openai"}))

    async def test_default_provider_still_requires_anthropic_key(self) -> None:
        env = {"OPENAI_API_KEY": "sk-test-0123456789abcdef"}
        with patch.dict("os.environ", env, clear=True), pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
            await _run_analysis(AnalyzeOptions(_REPO, _OUT))


class TestCacheKeyIsolation:
    """A report cached from one provider must never serve a run on the other."""

    def setup_method(self) -> None:
        _composite_model_versions.cache_clear()

    def test_anthropic_model_versions_unchanged(self) -> None:
        # Same string earlier releases bound, so existing caches stay valid.
        assert _composite_model_versions() == "claude-opus-4-7"
        assert _composite_model_versions("anthropic") == "claude-opus-4-7"

    def test_openai_model_versions_name_provider_and_model(self) -> None:
        assert _composite_model_versions("openai") == "openai:gpt-6.3-astra"

    def test_repo_cache_keys_differ_per_provider(self) -> None:
        anthropic_key = _make_cache_key_factory("anthropic")("sig")
        openai_key = _make_cache_key_factory("openai")("sig")
        assert anthropic_key.model_versions != openai_key.model_versions
        assert anthropic_key != openai_key


class TestAgentTimeout:
    """OpenAI specialists at ``xhigh`` all timed out at 120s in the first live run."""

    def test_anthropic_keeps_the_120s_limit(self) -> None:
        assert _agent_timeout_for(None) == 120.0

    def test_openai_gets_a_longer_limit(self) -> None:
        assert _agent_timeout_for({"provider": "openai"}) == 600.0


class TestScanRecordForOpenAI:
    """The report's scan record names the OpenAI model each agent used."""

    def test_agent_record_uses_openai_model(self) -> None:
        from spectra.entities.models import DEFAULT_AGENT_CONFIGS_BY_PROVIDER
        from spectra.infrastructure.scan_record import _agent_record

        config = DEFAULT_AGENT_CONFIGS_BY_PROVIDER["openai"]["security"]
        record = _agent_record("security", config)
        assert record.model == "gpt-6.3-astra"
        assert record.effort == config.effort
