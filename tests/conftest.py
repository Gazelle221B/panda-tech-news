"""テスト共通フィクスチャ."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_forced_color(monkeypatch: pytest.MonkeyPatch) -> None:
    """端末由来のカラー強制を無効化する.

    Warp 等の端末は FORCE_COLOR / CLICOLOR_FORCE を設定するため、typer/rich が
    CliRunner のキャプチャ出力にも ANSI エスケープを混入させ、`"--engine" in output`
    のような文字列アサーションがトークン内の装飾コードで壊れる (Windows 実測)。
    """
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR_FORCE", raising=False)

@pytest.fixture(autouse=True)
def _no_linux_audio_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """開発機の実 .env にある Linux 機の接続先をテストへ漏らさない (T70).

    load_dotenv は既存の変数を上書きしないため、削除でなく空文字で固定する。
    """
    monkeypatch.setenv("IRODORI_V5_BASE_URL", "")
    monkeypatch.setenv("LINUX_ASR_BASE_URL", "")
