"""CLI draft / evaluate のユニットテスト (Sprint 1B Ticket T21)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from karyu_tech_news.llm.client import LLMError
from karyu_tech_news.main import EXIT_NO_DRAFT, app

runner = CliRunner()


def test_draft_help() -> None:
    result = runner.invoke(app, ["draft", "--help"])
    assert result.exit_code == 0
    assert "--variant" in result.output
    assert "--dry-run" in result.output


def test_draft_dry_run_lists_candidates_without_llm(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    result = runner.invoke(app, ["draft", "--dry-run", "--db-path", str(db)])
    assert result.exit_code == 0
    assert "DRY RUN" in result.output
    assert "editor=linux-qwen38" in result.output
    assert "writer=linux-deepseek" in result.output


def test_draft_without_api_key_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # styleguide §9: 未設定は setenv("") で固定 (.env 再投入を防ぐ)
    monkeypatch.setenv("MIMO_API_KEY", "")
    db = tmp_path / "state.db"

    result = runner.invoke(app, ["draft", "--variant", "B", "--db-path", str(db)])

    assert result.exit_code == 1
    assert "API key env var not set" in result.output
    assert "LINUX_LLM_BASE_URL / API キー" in result.output


def test_draft_unknown_variant_exits_1(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    result = runner.invoke(app, ["draft", "--variant", "Z", "--db-path", str(db)])
    assert result.exit_code == 1
    assert "Z" in result.output


def test_evaluate_empty_db(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    result = runner.invoke(app, ["evaluate", "--db-path", str(db)])
    assert result.exit_code == 0
    assert "なし" in result.output


def test_setup_logging_suppresses_httpx_url_logs() -> None:
    """httpx INFO ログは Webhook トークン入り URL を出すため WARNING に抑制 (要件 §9.5)."""
    import logging

    from karyu_tech_news.main import setup_logging

    setup_logging("INFO")
    assert logging.getLogger("httpx").level == logging.WARNING


def test_draft_exits_1_when_all_writer_calls_fail(tmp_path: Path) -> None:
    error = LLMError("all writer LLM calls failed")
    with patch("karyu_tech_news.script.runner.run_draft", side_effect=error):
        result = runner.invoke(app, ["draft", "--db-path", str(tmp_path / "state.db")])
    assert result.exit_code == 1
    assert f"ERROR: {error}" in result.stderr


def test_draft_signals_when_no_script_was_made(tmp_path: Path) -> None:
    """候補がない日を成功 (0) や障害 (1) と区別して伝える (Issue #114)."""
    with patch("karyu_tech_news.script.runner.run_draft", return_value=None):
        result = runner.invoke(app, ["draft", "--db-path", str(tmp_path / "state.db")])
    assert result.exit_code == EXIT_NO_DRAFT == 3
    assert "候補がない" in result.output
