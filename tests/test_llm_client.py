"""llm.client のユニットテスト (Sprint 1B Ticket T12). 実 API は呼ばずすべてモック."""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from karyu_tech_news.llm.client import (
    CONNECT_TIMEOUT_SECONDS,
    MAX_RETRIES,
    TIMEOUT_SECONDS,
    LLMClient,
    LLMError,
    LLMResponse,
    resolve_api_key,
    resolve_base_url,
)
from karyu_tech_news.llm.profile import LLMProfile


def _profile(**overrides: object) -> LLMProfile:
    base: dict[str, object] = {
        "label": "deepseek",
        "provider": "openai_compatible",
        "api_key_env": "TEST_LLM_API_KEY",
        "base_url": "https://api.example.com/v1",
        "model": "deepseek-chat",
        "max_tokens": 1800,
        "temperature": 0.3,
    }
    base.update(overrides)
    return LLMProfile.model_validate(base)


def _ollama_profile() -> LLMProfile:
    return _profile(
        label="local-ollama",
        provider="ollama",
        api_key_env="",
        base_url="http://localhost:11434/v1",
        model="qwen3",
    )


def _luna_profile(**overrides: object) -> LLMProfile:
    """T64: temperature 送信不可・max_completion_tokens 必須なプロファイル."""
    base: dict[str, object] = {
        "label": "openai-luna",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-5.6-luna",
        "token_param": "max_completion_tokens",
        "send_temperature": False,
        "seed": 42,
    }
    base.update(overrides)
    return _profile(**base)


def _chat_response_json(content: str = "こんにちは") -> dict[str, Any]:
    return {
        "model": "deepseek-chat",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = payload
    resp.raise_for_status = MagicMock()
    return resp


# ---------- resolve_api_key ----------

def test_resolve_api_key_empty_env_name_returns_empty() -> None:
    assert resolve_api_key(_ollama_profile()) == ""


def test_resolve_api_key_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    assert resolve_api_key(_profile()) == "sk-test-123"


def test_resolve_api_key_missing_env_raises_without_leaking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "")
    with pytest.raises(LLMError) as exc_info:
        resolve_api_key(_profile())
    # 環境変数名は出すが、キー値は存在しないので漏れようがないことを明示
    assert "TEST_LLM_API_KEY" in str(exc_info.value)


# ---------- LLMClient.chat ----------

def test_chat_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        res = client.chat(system="あなたは編集者", user="判定して")

    assert isinstance(res, LLMResponse)
    assert res.content == "こんにちは"
    assert res.model == "deepseek-chat"
    assert res.prompt_tokens == 10
    assert res.completion_tokens == 5

    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "https://api.example.com/v1/chat/completions"
    assert kwargs["timeout"] == httpx.Timeout(TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
    body = kwargs["json"]
    assert body["model"] == "deepseek-chat"
    assert body["max_tokens"] == 1800
    assert body["temperature"] == 0.3
    assert body["messages"][0] == {"role": "system", "content": "あなたは編集者"}
    assert body["messages"][1] == {"role": "user", "content": "判定して"}
    assert "response_format" not in body
    assert "think" not in body
    assert kwargs["headers"]["Authorization"] == "Bearer sk-test-123"


def test_chat_json_mode_sets_response_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json('{"topics": []}'))

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u", json_mode=True)

    body = mock_post.call_args.kwargs["json"]
    assert body["response_format"] == {"type": "json_object"}


def test_chat_temperature_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """編集判定 (T15) は profile 値を無視して temp=0 を指定できる."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u", temperature=0.0)

    assert mock_post.call_args.kwargs["json"]["temperature"] == 0.0


def test_chat_token_param_switches_body_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """token_param=max_completion_tokens のプロファイルは同名キーで送る (T64)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_luna_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert body["max_completion_tokens"] == 1800
    assert "max_tokens" not in body


def test_chat_send_temperature_false_omits_temperature_even_with_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """send_temperature=False は呼び出し側の temperature 引数指定も無視して省略する (T64)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_luna_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u", temperature=0.0)

    assert "temperature" not in mock_post.call_args.kwargs["json"]


def test_chat_seed_is_added_when_profile_specifies_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """profile.seed 指定時のみ body に seed を付与する (T64: 決定性補完)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_luna_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    assert mock_post.call_args.kwargs["json"]["seed"] == 42


def test_chat_existing_profile_without_new_fields_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """token_param/send_temperature/seed 無指定の既存プロファイルは挙動不変 (後方互換, T64)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert body["max_tokens"] == 1800
    assert "max_completion_tokens" not in body
    assert body["temperature"] == 0.3
    assert "seed" not in body


def test_chat_extra_body_merges_into_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """extra_body 指定時、そのキーが body にマージされる (T65: reasoning_effort 抑止)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile(extra_body={"reasoning_effort": "none"}))
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert body["reasoning_effort"] == "none"
    assert body["max_tokens"] == 1800  # 既存フィールドは維持される


def test_chat_extra_body_none_leaves_body_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """extra_body 無指定 (None, 既定) なら body に追加キーは現れない (T65)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert set(body) == {"model", "messages", "max_tokens", "temperature", "stream"}


def test_chat_extra_body_wins_on_key_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    """extra_body が既存キーと衝突する場合、extra_body 側が勝つ (T65)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile(extra_body={"max_tokens": 999, "stream": True}))
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert body["max_tokens"] == 999
    assert body["stream"] is True


def test_chat_existing_profile_without_extra_body_field_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """extra_body フィールド無指定の既存 (T64) プロファイルは挙動不変 (後方互換, T65)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_luna_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert "reasoning_effort" not in body
    assert body["max_completion_tokens"] == 1800
    assert body["seed"] == 42


def test_chat_ollama_forces_think_false_and_no_auth_header() -> None:
    client = LLMClient(_ollama_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=mock_resp
    ) as mock_post:
        client.chat(system="s", user="u")

    body = mock_post.call_args.kwargs["json"]
    assert body["think"] is False
    assert "Authorization" not in mock_post.call_args.kwargs["headers"]


def test_chat_retries_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    mock_resp = _mock_resp(_chat_response_json())

    with patch(
        "karyu_tech_news.llm.client.httpx.post",
        side_effect=[httpx.ConnectError("boom"), mock_resp],
    ) as mock_post:
        res = client.chat(system="s", user="u")

    assert res.content == "こんにちは"
    assert mock_post.call_count == 2


def test_chat_fails_after_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())

    with patch(
        "karyu_tech_news.llm.client.httpx.post",
        side_effect=httpx.ConnectError("boom"),
    ) as mock_post, pytest.raises(LLMError):
        client.chat(system="s", user="u")

    assert mock_post.call_count == MAX_RETRIES + 1


def test_chat_error_message_does_not_leak_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-secret-value")
    client = LLMClient(_profile())

    with patch(
        "karyu_tech_news.llm.client.httpx.post",
        side_effect=httpx.ConnectError("boom"),
    ), pytest.raises(LLMError) as exc_info:
        client.chat(system="s", user="u")

    assert "sk-secret-value" not in str(exc_info.value)


def test_chat_empty_content_falls_back_to_reasoning_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """reasoning モデルは content 空で reasoning_content に本文を吐くことがある."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    payload: dict[str, Any] = {
        "choices": [
            {"message": {"role": "assistant", "content": "", "reasoning_content": "本文"}}
        ],
    }

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=_mock_resp(payload)
    ):
        res = client.chat(system="s", user="u")

    assert res.content == "本文"
    # usage 欠落時は 0 で埋める
    assert res.prompt_tokens == 0


def test_chat_empty_content_falls_back_to_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ollama (OpenAI互換) は思考を reasoning フィールドに吐く (E2E 2026-06-11 で実測)."""
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    payload: dict[str, Any] = {
        "choices": [{"message": {"role": "assistant", "content": "", "reasoning": "本文R"}}],
    }

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=_mock_resp(payload)
    ):
        res = client.chat(system="s", user="u")

    assert res.content == "本文R"


def test_chat_no_choices_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())

    with patch(
        "karyu_tech_news.llm.client.httpx.post",
        return_value=_mock_resp({"choices": []}),
    ), pytest.raises(LLMError):
        client.chat(system="s", user="u")


def test_chat_empty_content_everywhere_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    payload: dict[str, Any] = {"choices": [{"message": {"content": ""}}]}

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=_mock_resp(payload)
    ), pytest.raises(LLMError):
        client.chat(system="s", user="u")


def test_chat_http_status_error_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test-123")
    client = LLMClient(_profile())
    err_resp = MagicMock()
    err_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "503", request=MagicMock(), response=MagicMock()
    )

    with patch(
        "karyu_tech_news.llm.client.httpx.post", return_value=err_resp
    ) as mock_post, pytest.raises(LLMError):
        client.chat(system="s", user="u")

    # HTTP エラーもリトライ対象 (一過性の 5xx/429 を想定)
    assert mock_post.call_count == MAX_RETRIES + 1


def test_resolve_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = _profile(base_url_env="TEST_LLM_BASE_URL")
    monkeypatch.delenv("TEST_LLM_BASE_URL", raising=False)
    assert resolve_base_url(profile) == profile.base_url
    monkeypatch.setenv("TEST_LLM_BASE_URL", "   ")
    assert resolve_base_url(profile) == profile.base_url
    monkeypatch.setenv("TEST_LLM_BASE_URL", " https://example.org/v1/ ")
    assert resolve_base_url(profile) == "https://example.org/v1"
    assert resolve_base_url(_profile()) == profile.base_url
    monkeypatch.setenv("TEST_LLM_BASE_URL", "file:///secret")
    with pytest.raises(LLMError, match="TEST_LLM_BASE_URL") as exc:
        resolve_base_url(profile)
    assert "secret" not in str(exc.value)


def test_local_request_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_BASE_URL", "http://localhost:8080/v1/")
    profile = _profile(api_key_env="", base_url_env="TEST_LLM_BASE_URL", timeout_seconds=240)
    with patch("httpx.get") as get, patch("httpx.post") as post:
        post.return_value = _mock_resp(_chat_response_json())
        LLMClient(profile).chat("s", "u")
    get.assert_not_called()
    post.assert_called_once()
    assert post.call_args.args[0] == "http://localhost:8080/v1/chat/completions"
    assert "Authorization" not in post.call_args.kwargs["headers"]
    assert post.call_args.kwargs["timeout"] == httpx.Timeout(240, connect=CONNECT_TIMEOUT_SECONDS)


@pytest.mark.parametrize("prefix", ["<think>x</think>", "<think>x</think>y</think>"])
def test_strip_think_prefix(prefix: str) -> None:
    with patch("httpx.post", return_value=_mock_resp(_chat_response_json(prefix + " answer "))):
        assert LLMClient(_ollama_profile()).chat("s", "u").content == "answer"


def test_think_only_does_not_use_reasoning() -> None:
    data = _chat_response_json("<think>x</think>")
    data["choices"][0]["message"]["reasoning_content"] = "hidden"
    with patch("httpx.post", return_value=_mock_resp(data)), pytest.raises(LLMError, match="empty"):
        LLMClient(_ollama_profile()).chat("s", "u")


@pytest.mark.parametrize("queue", ["queue_running", "queue_pending"])
def test_busy_gpu_skips_post(queue: str) -> None:
    client = LLMClient(_profile(api_key_env="", check_llama_swap_busy=True))
    with patch("httpx.get") as get, patch("httpx.post") as post:
        get.side_effect = [
            _mock_resp({"running": [{"model": "comfyui_auto"}]}),
            _mock_resp({queue: [["job"]]}),
        ]
        with pytest.raises(LLMError, match="GPU busy with 1"):
            client.chat("s", "u")
    post.assert_not_called()
    assert [c.args[0] for c in get.call_args_list] == [
        "https://api.example.com/running",
        "https://api.example.com/comfyui/queue",
    ]
    assert all(c.kwargs["timeout"] == 5 for c in get.call_args_list)


@pytest.mark.parametrize(
    ("state", "checks"),
    [
        ("idle", 2),
        ("loaded", 1),
        ("other", 1),
        ("connect_error", 1),
        ("server_error", 1),
        ("invalid_queue", 2),
    ],
)
def test_gpu_check_allows_post(state: str, checks: int) -> None:
    client = LLMClient(_profile(api_key_env="", check_llama_swap_busy=True))
    models = [{"model": "other" if state == "other" else "comfyui_auto"}]
    if state == "loaded":
        models.append({"model": client.profile.model})
    running = _mock_resp({"running": models})
    queue = _mock_resp({"queue_running": [], "queue_pending": []})
    if state == "invalid_queue":
        queue.json.side_effect = ValueError("invalid JSON")
    with patch("httpx.get") as get, patch("httpx.post") as post:
        if state == "connect_error":
            get.side_effect = httpx.ConnectError("offline")
        elif state == "server_error":
            get.return_value = httpx.Response(500, request=httpx.Request("GET", "https://example.org"))
        else:
            get.side_effect = [running, queue]
        post.return_value = _mock_resp(_chat_response_json())
        client.chat("s", "u")
    assert get.call_count == checks
    post.assert_called_once()


@pytest.mark.parametrize(
    ("url", "suppress_context"),
    [
        ("http://host:notaport/v1", True),
        ("http://[::1/v1", True),
        ("http:///v1", False),
        ("ftp://host/v1", False),
    ],
)
def test_invalid_override_is_redacted(
    url: str, suppress_context: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_LLM_BASE_URL", url)
    with pytest.raises(LLMError, match="TEST_LLM_BASE_URL") as exc:
        resolve_base_url(_profile(base_url_env="TEST_LLM_BASE_URL"))
    assert url not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is suppress_context


def test_short_read_timeout_also_limits_connect() -> None:
    client = LLMClient(_profile(api_key_env="", timeout_seconds=1.5))
    with patch("httpx.post", return_value=_mock_resp(_chat_response_json())) as post:
        client.chat("s", "u")
    assert post.call_args.kwargs["timeout"] == httpx.Timeout(1.5, connect=1.5)


def test_non_json_success_retried_and_wrapped() -> None:
    resp = httpx.Response(200, text="not JSON", request=httpx.Request("POST", "https://example.org"))
    with patch("httpx.post", return_value=resp) as post, pytest.raises(LLMError) as exc:
        LLMClient(_ollama_profile()).chat("s", "u")
    assert post.call_count == MAX_RETRIES + 1
    assert isinstance(exc.value.__cause__, ValueError)


def test_unclosed_think_is_empty() -> None:
    resp = _mock_resp(_chat_response_json("  <think>thinking forever"))
    with patch("httpx.post", return_value=resp), pytest.raises(LLMError, match="empty"):
        LLMClient(_ollama_profile()).chat("s", "u")


def test_running_non_object_without_v1_fails_open() -> None:
    root = "http://localhost:8080"
    client = LLMClient(_profile(api_key_env="", base_url=root, check_llama_swap_busy=True))
    resp = httpx.Response(200, json=[], request=httpx.Request("GET", root + "/running"))
    with patch("httpx.get", return_value=resp) as get, patch("httpx.post") as post:
        post.return_value = _mock_resp(_chat_response_json())
        client.chat("s", "u")
    get.assert_called_once_with(root + "/running", timeout=5)
    post.assert_called_once()


def test_queue_server_failure_warns_and_allows_post(caplog: pytest.LogCaptureFixture) -> None:
    client = LLMClient(_profile(api_key_env="", check_llama_swap_busy=True))
    with patch("httpx.get") as get, patch("httpx.post") as post:
        get.side_effect = [
            _mock_resp({"running": [{"model": "comfyui_auto"}]}),
            httpx.Response(500, request=httpx.Request("GET", "https://example.org/comfyui/queue")),
        ]
        post.return_value = _mock_resp(_chat_response_json())
        client.chat("s", "u")
    post.assert_called_once()
    assert any(
        record.levelname == "WARNING"
        and record.message
        == "llama-swap busy check failed (fail-open, profile=deepseek): HTTPStatusError"
        for record in caplog.records
    )


def test_retry_rechecks_busy_gpu_before_second_post() -> None:
    client = LLMClient(_profile(api_key_env="", check_llama_swap_busy=True))
    with patch("httpx.get") as get, patch("httpx.post") as post:
        get.side_effect = [
            _mock_resp({"running": [{"model": client.profile.model}]}),
            _mock_resp({"running": [{"model": "comfyui_auto"}]}),
            _mock_resp({"queue_running": [["job"]], "queue_pending": []}),
        ]
        post.side_effect = httpx.ConnectError("reset")
        with pytest.raises(LLMError, match="GPU busy with 1"):
            client.chat("s", "u")
    assert post.call_count == 1
    assert get.call_count == 3


def test_queue_non_object_fails_open() -> None:
    client = LLMClient(_profile(api_key_env="", check_llama_swap_busy=True))
    with patch("httpx.get") as get, patch("httpx.post") as post:
        get.side_effect = [
            _mock_resp({"running": [{"model": "comfyui_auto"}]}),
            httpx.Response(
                200,
                json=[],
                request=httpx.Request("GET", "https://api.example.com/comfyui/queue"),
            ),
        ]
        post.return_value = _mock_resp(_chat_response_json())
        client.chat("s", "u")
    assert get.call_count == 2
    post.assert_called_once()
