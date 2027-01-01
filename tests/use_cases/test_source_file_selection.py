"""Tests for the source-file selection use case (Fix R3-Arch-2).

The selection heuristic — entry points first, then config, then ``src/`` source,
then any other source extension — used to live in ``infrastructure/main.py``.
That made it impossible to unit-test without spinning up the composition root,
and worse, it located domain logic ("which files carry the architecture /
security / quality signal") in the outermost layer instead of the use-case
layer where it belongs.

These tests pin the contract so the move is safe: same input file_tree → same
ranked output, identical to the legacy infrastructure helper.
"""

from __future__ import annotations

import pytest

from spectra.use_cases.source_file_selection import (
    MAX_HEURISTIC_FILES,
    MAX_HEURISTIC_TOKENS,
    MAX_OPS_FILES,
    MAX_README_CHARS,
    prioritize_source_files,
    shorten_readme,
)


class TestPrioritizeSourceFiles:
    """Ranking is tier-based: entry > config > src/ source > other source."""

    def test_empty_tree_yields_empty_list(self) -> None:
        assert prioritize_source_files([]) == []

    def test_entry_point_python_file_ranks_first(self) -> None:
        tree = ["docs/index.md", "src/lib/util.py", "src/main.py"]
        result = prioritize_source_files(tree)
        # main.py is an entry stem (.py is a source ext) — must come before
        # the other src/ source file even though the tree order put it last.
        assert result[0] == "src/main.py"

    def test_config_files_rank_above_other_source(self) -> None:
        tree = ["src/lib/util.py", "pyproject.toml"]
        result = prioritize_source_files(tree)
        assert result == ["pyproject.toml", "src/lib/util.py"]

    def test_src_prefix_source_ranks_above_other_source(self) -> None:
        tree = ["random/foo.py", "src/lib/util.py"]
        result = prioritize_source_files(tree)
        assert result == ["src/lib/util.py", "random/foo.py"]

    def test_non_source_extension_is_excluded(self) -> None:
        tree = ["README.md", "docs/guide.txt", "src/main.py"]
        result = prioritize_source_files(tree)
        assert result == ["README.md", "src/main.py"]

    def test_only_the_root_readme_is_read(self) -> None:
        tree = ["docs/README.md", "src/a.py", "readme.rst", "README.png"]
        assert prioritize_source_files(tree) == ["readme.rst", "src/a.py"]

    def test_readme_alone_leaves_the_choice_to_the_plan(self) -> None:
        assert prioritize_source_files(["README.md", "index.php"]) == []

    def test_long_readme_is_cut_and_says_so(self) -> None:
        assert shorten_readme("short") == "short"
        cut = shorten_readme("x" * (MAX_README_CHARS + 7))
        assert cut.endswith("[README continues: 7 more characters not shown]")

    def test_known_entry_stems_across_extensions(self) -> None:
        # All five entry stems are recognised across language extensions.
        tree = [
            "app.ts",
            "index.js",
            "server.go",
            "cli.rs",
            "__main__.py",
        ]
        result = prioritize_source_files(tree)
        # Every entry-stem file ends up in the first tier.
        assert set(result) == set(tree)
        assert len(result) == len(tree)

    def test_all_known_config_names_picked_up(self) -> None:
        tree = ["pyproject.toml", "package.json", "Cargo.toml", "go.mod"]
        result = prioritize_source_files(tree)
        assert set(result) == set(tree)

    def test_pure_function_input_not_mutated(self) -> None:
        tree = ["src/main.py", "pyproject.toml", "src/lib/util.py"]
        snapshot = list(tree)
        prioritize_source_files(tree)
        assert tree == snapshot

    def test_ranking_matches_legacy_infrastructure_helper(self) -> None:
        """Same order as the previous infra helper, with the README in front.

        Ranking order: root README → entry stems → config files → ``src/``-prefixed
        source → other source extensions.
        """
        tree = [
            "tests/test_foo.py",  # other source (no src/ prefix)
            "src/main.py",  # entry stem
            "pyproject.toml",  # config
            "src/lib/util.py",  # src/ source
            "README.md",  # root README, always first
        ]
        expected = [
            "README.md",
            "src/main.py",
            "pyproject.toml",
            "src/lib/util.py",
            "tests/test_foo.py",
        ]
        assert prioritize_source_files(tree) == expected


class TestDeployAndCiFiles:
    """Shell scripts, Dockerfiles and pipelines are read next to the code."""

    @pytest.mark.parametrize(
        "path",
        [
            "deploy.sh",
            "scripts/release.bash",
            "Dockerfile",
            "docker/Dockerfile.prod",
            "api.dockerfile",
            "Containerfile",
            ".github/workflows/ci.yml",
            ".github/actions/build/action.yaml",
            "action.yml",
            ".gitlab-ci.yml",
            "Jenkinsfile",
        ],
    )
    def test_each_kind_is_read(self, path: str) -> None:
        assert prioritize_source_files(["src/a.py", path]) == [path, "src/a.py"]

    @pytest.mark.parametrize("path", ["config.yml", "docs/action.yml", ".github/dependabot.yml", "dockerfiles/a.txt"])
    def test_other_files_stay_out(self, path: str) -> None:
        assert prioritize_source_files(["src/a.py", path]) == ["src/a.py"]

    def test_they_are_read_on_a_large_repository(self) -> None:
        tree = [f"pkg{i}/main.py" for i in range(40)] + ["src/a.py", "deploy.sh"]
        read = prioritize_source_files(tree)[:MAX_HEURISTIC_FILES]
        assert "deploy.sh" in read

    def test_many_workflows_do_not_hide_the_dockerfile_or_script(self) -> None:
        workflows = [f".github/workflows/w{i}.yml" for i in range(9)]
        ranked = prioritize_source_files([*workflows, "deploy/run.sh", "docker/Dockerfile", "src/a.py"])
        assert ranked[:3] == ["docker/Dockerfile", "deploy/run.sh", workflows[0]]
        assert len(ranked) == MAX_OPS_FILES + 1

    def test_no_path_is_listed_twice(self) -> None:
        tree = ["Dockerfile.sh", "Dockerfile.py", "src/a.py"]
        assert sorted(prioritize_source_files(tree)) == sorted(tree)

    def test_scripts_alone_leave_the_choice_to_the_plan(self) -> None:
        assert prioritize_source_files(["index.php", "deploy.sh"]) == []


class TestPublicConstants:
    """Selection caps are exposed as constants so callers can wire token budgets."""

    def test_max_files_cap_is_sane(self) -> None:
        assert MAX_HEURISTIC_FILES > 0
        assert MAX_HEURISTIC_FILES <= 50

    def test_max_tokens_cap_is_sane(self) -> None:
        assert MAX_HEURISTIC_TOKENS >= 50_000
