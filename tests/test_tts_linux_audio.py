"""Linux 機の音声合成・文字起こし接続のテスト (T70, ADR-0010). httpx はモックする."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml

from karyu_tech_news.config import PROJECT_ROOT
from karyu_tech_news.tts import asr_gate, irodori_v5
from karyu_tech_news.tts.engine import SynthesisRequest, TTSError, select_engine
from karyu_tech_news.tts.normalize import (
    load_reading_dict,
    prepare_tts_text,
    rephrase_number_over,
)

URL = "http://linux.invalid:8450/"


def _response(status: int = 200, *, json: object = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", URL)
    if text is not None:
        return httpx.Response(status, request=request, text=text)
    return httpx.Response(status, request=request, json=json)


# ---------- v5 エンジン ----------


def test_persona_primary_engine_resolves_to_v5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IRODORI_V5_BASE_URL", URL)
    persona = yaml.safe_load((PROJECT_ROOT / "config/hal_persona.yaml").read_text(encoding="utf-8"))
    engine = select_engine(persona["tts"]["primary_engine"])
    assert engine.name() == "irodori-tts-v5"
    assert not engine.capabilities().emoji_style
    assert not engine.capabilities().voice_design


def test_v5_requires_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IRODORI_V5_BASE_URL", raising=False)
    with pytest.raises(TTSError, match="IRODORI_V5_BASE_URL"):
        select_engine("irodori-tts-v5")
    assert not irodori_v5.is_available()


def test_v5_request_ignores_v3_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """日次ジョブが export する v3 用の値を引き継がない."""
    monkeypatch.setenv("IRODORI_V5_BASE_URL", URL)
    monkeypatch.setenv("IRODORI_BASE_URL", "http://v3.invalid")
    monkeypatch.setenv("IRODORI_MODEL", "irodori-tts")
    monkeypatch.setenv("IRODORI_TIMEOUT", "1800")
    monkeypatch.setenv("IRODORI_CAPTION", "v3")
    monkeypatch.setenv("IRODORI_API_KEY", "v3-key")
    monkeypatch.delenv("IRODORI_V5_API_KEY", raising=False)
    with patch("httpx.post", return_value=_response(500)) as post, pytest.raises(TTSError):
        select_engine("irodori-tts-v5").synthesize(SynthesisRequest(text="テスト", voice_id="hal"))
    assert post.call_args.args[0] == "http://linux.invalid:8450/v1/audio/speech"
    assert post.call_args.kwargs["json"]["model"] == "irodori-tts-v5"
    assert "irodori" not in post.call_args.kwargs["json"]
    assert post.call_args.kwargs["headers"] == {}
    assert post.call_args.kwargs["timeout"] == irodori_v5.TIMEOUT_SECONDS


def test_v5_availability(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IRODORI_V5_BASE_URL", URL)
    cases: list[tuple[object, bool]] = [
        (_response(200), True),
        (_response(503), False),
        (httpx.ConnectError("down"), False),
    ]
    for outcome, expected in cases:
        with patch("httpx.get", side_effect=[outcome]):
            assert irodori_v5.is_available() is expected


# ---------- 文字起こし ----------


def test_asr_backend_follows_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LINUX_ASR_BASE_URL", raising=False)
    assert isinstance(asr_gate.build_asr_backend(), asr_gate.WhisperAsrBackend)
    monkeypatch.setenv("LINUX_ASR_BASE_URL", URL)
    assert isinstance(asr_gate.build_asr_backend(), asr_gate.RemoteAsrBackend)


def test_remote_asr_retries_then_returns_text() -> None:
    responses = [_response(500), _response(200, json={"text": " こんにちは。 "})]
    with patch("httpx.post", side_effect=responses) as post:
        assert asr_gate.RemoteAsrBackend(URL).transcribe(b"wav") == "こんにちは。"
    assert post.call_args.args[0] == "http://linux.invalid:8450/v1/audio/transcriptions"


@pytest.mark.parametrize(
    "outcome",
    [httpx.ConnectError("down"), _response(200, text="<html>"), _response(200, json={"x": 1}), _response(200, json={"text": " "})],
)
def test_remote_asr_switches_to_whisper_once(
    outcome: object, caplog: pytest.LogCaptureFixture
) -> None:
    whisper = MagicMock()
    whisper.transcribe.return_value = "ローカル"
    with (
        patch("httpx.post", side_effect=[outcome] * 3) as post,
        patch.object(asr_gate, "WhisperAsrBackend", return_value=whisper),
        caplog.at_level("INFO"),
    ):
        backend = asr_gate.RemoteAsrBackend(URL)
        assert backend.transcribe(b"1") == "ローカル"
        assert backend.transcribe(b"2") == "ローカル"
    assert post.call_count == 3  # 2 文目以降は Linux 機を待たない
    assert "linux.invalid" not in caplog.text


# ---------- 判定・前処理 ----------


@pytest.mark.parametrize(
    ("expected", "heard"),
    [
        ("日本では利用できません。", "日本では利用できます。"),
        ("前年比800%増という報告です。", "前年比800%減という報告です。"),
        ("国内でサービスを開始することが可能です。", "国内でサービスを開始することが不可能です。"),
    ],
)
def test_polarity_change_reaches_judge(expected: str, heard: str) -> None:
    judge = MagicMock()
    judge.judge.return_value = "mismatch"
    assert asr_gate.verify_sentence(expected, heard, judge=judge).status == "mismatch"
    judge.judge.assert_called_once()
    judge.judge.return_value = None  # 判定不能でも、judge 不在でも通さない
    assert asr_gate.verify_sentence(expected, heard, judge=judge).status == "mismatch"
    assert asr_gate.verify_sentence(expected, heard).status == "mismatch"


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("2800超の未解決問題", "2800を超える未解決問題"),
        ("2.5億件超の実ソース", "2.5億件を超える実ソース"),
        ("シェアは60%超。", "シェアは60%超え。"),
        ("100人超のうち20人", "100人超えのうち20人"),
        ("GPT-5超知能", "GPT-5超知能"),
        ("超の付く人気", "超の付く人気"),
    ],
)
def test_number_over_is_not_read_as_trillion(text: str, spoken: str) -> None:
    assert rephrase_number_over(text) == spoken


def test_words_left_in_december_scripts_are_resolved() -> None:
    readings = load_reading_dict(PROJECT_ROOT / "config/reading_dict.yaml")
    text = "ファーウェイクラウド (ファーウェイ云) が多场景交互エーアイ硬件を発表。"
    assert (
        prepare_tts_text(text, readings)
        == "ファーウェイクラウド が多様な場面で対話するエーアイハードウェアを発表。"
    )


@pytest.mark.parametrize("text", ["渋谷歌舞伎を上演。", "12月20日 (日) に公開。"])
def test_ordinary_japanese_is_left_alone(text: str) -> None:
    readings = load_reading_dict(PROJECT_ROOT / "config/reading_dict.yaml")
    assert prepare_tts_text(text, readings) == text
    assert prepare_tts_text("谷歌が発表。", readings) == "グーグルが発表。"
