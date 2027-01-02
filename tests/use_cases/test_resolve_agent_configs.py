"""Tests for resolve_agent_configs — merging defaults with CLI overrides."""

from __future__ import annotations

import pytest

from spectra.entities.models import _DEFAULT_AGENT_CONFIGS, DEFAULT_AGENT_CONFIGS_BY_PROVIDER, AgentRunConfig
from spectra.use_cases.resolve_agent_configs import resolve_agent_configs, resolve_provider


class TestResolveAgentConfigs:
    def test_no_overrides_returns_defaults(self):
        resolved = resolve_agent_configs({})
        assert resolved == _DEFAULT_AGENT_CONFIGS

    def test_global_model_override_applies_to_all_specialists(self):
        resolved = resolve_agent_configs({"global_model": "claude-sonnet-4-6"})
        for role in ("architecture", "security", "quality", "documentation", "dependency", "performance"):
            assert resolved[role].model == "claude-sonnet-4-6"

    def test_global_effort_override_applies_to_all_specialists(self):
        # Sonnet supports low/medium/high — pick "high" to avoid Opus-only constraint
        resolved = resolve_agent_configs({"global_model": "claude-sonnet-4-6", "global_effort": "high"})
        for role in ("architecture", "security", "quality", "documentation", "dependency", "performance"):
            assert resolved[role].effort == "high"

    def test_per_role_model_override_takes_precedence_over_global(self):
        resolved = resolve_agent_configs(
            {
                "global_model": "claude-sonnet-4-6",
                "models": {"security": "claude-opus-4-6"},
            }
        )
        assert resolved["security"].model == "claude-opus-4-6"
        assert resolved["architecture"].model == "claude-sonnet-4-6"

    def test_per_role_effort_override_takes_precedence_over_global(self):
        resolved = resolve_agent_configs(
            {
                "global_model": "claude-sonnet-4-6",
                "global_effort": "low",
                "efforts": {"security": "high"},
            }
        )
        assert resolved["security"].effort == "high"
        assert resolved["architecture"].effort == "low"

    def test_meta_critique_unaffected_by_global_specialist_model(self):
        resolved = resolve_agent_configs({"global_model": "claude-sonnet-4-6"})
        assert resolved["meta_prompter"].model == "claude-opus-4-7"
        assert resolved["critique"].model == "claude-opus-4-7"

    def test_meta_critique_unaffected_by_global_specialist_effort(self):
        resolved = resolve_agent_configs({"global_model": "claude-sonnet-4-6", "global_effort": "low"})
        assert resolved["meta_prompter"].effort == "medium"
        assert resolved["critique"].effort == "high"

    def test_per_role_overrides_for_meta_and_critique_work(self):
        resolved = resolve_agent_configs(
            {
                "models": {"meta_prompter": "claude-haiku-4-5", "critique": "claude-opus-4-6"},
                "efforts": {"meta_prompter": "low", "critique": "max"},
            }
        )
        assert resolved["meta_prompter"].model == "claude-haiku-4-5"
        assert resolved["meta_prompter"].effort == "low"
        assert resolved["critique"].model == "claude-opus-4-6"
        assert resolved["critique"].effort == "max"

    def test_critique_task_budget_preserved_after_override(self):
        resolved = resolve_agent_configs({"models": {"critique": "claude-opus-4-6"}})
        assert resolved["critique"].task_budget_tokens == 80_000

    def test_unknown_role_in_models_overrides_raises_clear_error(self):
        with pytest.raises(ValueError, match="Unknown agent role"):
            resolve_agent_configs({"models": {"frontend": "claude-opus-4-7"}})

    def test_unknown_role_in_efforts_overrides_raises_clear_error(self):
        with pytest.raises(ValueError, match="Unknown agent role"):
            resolve_agent_configs({"efforts": {"backend": "high"}})

    def test_returns_agent_run_config_instances(self):
        resolved = resolve_agent_configs({})
        for cfg in resolved.values():
            assert isinstance(cfg, AgentRunConfig)

    @pytest.mark.parametrize("model", ["claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5"])
    def test_inherited_xhigh_drops_to_high_when_model_lacks_it(self, model):
        resolved = resolve_agent_configs({"global_model": model})
        assert resolved["security"].effort == "high"

    def test_explicit_xhigh_on_opus_4_6_raises(self):
        with pytest.raises(ValueError, match="does not support effort"):
            resolve_agent_configs({"global_model": "claude-opus-4-6", "global_effort": "xhigh"})

    def test_max_effort_on_haiku_raises_validation_error(self):
        with pytest.raises(ValueError):  # Pydantic ValidationError is a ValueError subclass
            resolve_agent_configs(
                {
                    "models": {"documentation": "claude-haiku-4-5"},
                    "efforts": {"documentation": "max"},
                }
            )


class TestProviderSelection:
    """``provider`` override picks the per-provider default map (OpenAI support)."""

    def test_default_provider_is_anthropic(self):
        assert resolve_provider({}) == "anthropic"
        assert resolve_agent_configs({}) == _DEFAULT_AGENT_CONFIGS

    def test_openai_provider_uses_openai_defaults(self):
        resolved = resolve_agent_configs({"provider": "openai"})
        assert resolved == DEFAULT_AGENT_CONFIGS_BY_PROVIDER["openai"]
        assert {cfg.model for cfg in resolved.values()} == {"gpt-6.3-astra"}

    def test_openai_defaults_keep_per_role_effort(self):
        resolved = resolve_agent_configs({"provider": "openai"})
        for role, cfg in resolved.items():
            assert cfg.effort == _DEFAULT_AGENT_CONFIGS[role].effort

    def test_openai_critique_has_no_anthropic_task_budget(self):
        assert resolve_agent_configs({"provider": "openai"})["critique"].task_budget_tokens is None

    def test_openai_accepts_max_effort_override(self):
        resolved = resolve_agent_configs({"provider": "openai", "global_effort": "max"})
        assert resolved["security"].effort == "max"

    def test_unknown_provider_raises(self):
        with pytest.raises(ValueError, match="Unknown provider"):
            resolve_agent_configs({"provider": "gemini"})

    def test_claude_model_on_openai_provider_raises(self):
        with pytest.raises(ValueError, match="not served by provider 'openai'"):
            resolve_agent_configs({"provider": "openai", "models": {"security": "claude-opus-4-7"}})

    def test_openai_model_on_anthropic_provider_raises(self):
        with pytest.raises(ValueError, match="not served by provider 'anthropic'"):
            resolve_agent_configs({"models": {"critique": "gpt-6.3-astra"}})
