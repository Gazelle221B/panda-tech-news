"""OpenAI 互換 LLM クライアント (provider 抽象).

Sprint 1B Ticket T12。LLMProfile を受け取り chat completion を 1 回実行する。
実 model ID / endpoint の確定は T13 接続確認 (人間判断後)。本モジュールの
ユニットテストは httpx をモックし、実 API は呼ばない (IMPLEMENTATION_PLAN-1B §5)。

秘密管理: API キーは profile.api_key_env が指す環境変数から実行時に解決し、
ログ・例外メッセージにキー値を出さない (要件 §9.5)。
"""
from __future__ import annotations

import logging
import os
from typing import Any

import httpx
from pydantic import BaseModel

from karyu_tech_news.llm.profile import LLMProfile, LLMProvider

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60
CONNECT_TIMEOUT_SECONDS = 10.0
LLAMA_SWAP_CHECK_TIMEOUT_SECONDS = 5.0
MAX_RETRIES = 2


class LLMError(Exception):
    """LLM 呼び出しの失敗 (キー未設定・HTTP 失敗・応答不正)."""


class LLMResponse(BaseModel):
    """chat completion 1 回分の応答. usage はコストログ (T20 llm_runs) に使う."""

    content: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0


def resolve_api_key(profile: LLMProfile) -> str:
    """profile の api_key_env から実キーを解決する.

    api_key_env が空 (ollama 等、キー不要) なら空文字を返す。
    指定があるのに環境変数が未設定/空なら LLMError (環境変数名のみ出し、値は扱わない)。
    """
    if not profile.api_key_env:
        return ""
    key = os.getenv(profile.api_key_env, "")
    if not key:
        raise LLMError(
            f"API key env var not set: {profile.api_key_env} (profile={profile.label})"
        )
    return key


def resolve_base_url(profile: LLMProfile) -> str:
    if profile.base_url_env:
        override = os.getenv(profile.base_url_env, "").strip().rstrip("/")
        if override:
            try:
                parsed = httpx.URL(override)
            except httpx.InvalidURL:
                raise LLMError(
                    f"Invalid base URL in env var {profile.base_url_env} (profile={profile.label})"
                ) from None
            if parsed.scheme not in ("http", "https") or not parsed.host:
                raise LLMError(
                    f"Invalid base URL in env var {profile.base_url_env} "
                    f"(must be http:// or https:// with host, profile={profile.label})"
                )
            return override
    return profile.base_url


def _strip_think_tags(text: str) -> str:
    if "</think>" in text:
        return text.rsplit("</think>", 1)[-1].strip()
    if text.lstrip().startswith("<think>"):
        return ""
    return text


class LLMClient:
    """OpenAI 互換 chat completions クライアント (非ストリーミング)."""

    def __init__(self, profile: LLMProfile) -> None:
        self.profile = profile
        self._api_key = resolve_api_key(profile)
        self._base_url = resolve_base_url(profile)

    def _check_llama_swap_not_busy(self) -> None:
        """モデル切替で ComfyUI のジョブを中断する場合のみ送信を止める。"""
        root = self._base_url[:-3] if self._base_url.endswith("/v1") else self._base_url
        try:
            resp = httpx.get(f"{root}/running", timeout=LLAMA_SWAP_CHECK_TIMEOUT_SECONDS)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return
            running = data.get("running")
            if not isinstance(running, list):
                return
            running_models = {
                m["model"] for m in running
                if isinstance(m, dict) and isinstance(m.get("model"), str)
            }
            if self.profile.model in running_models or "comfyui_auto" not in running_models:
                return

            q_resp = httpx.get(f"{root}/comfyui/queue", timeout=LLAMA_SWAP_CHECK_TIMEOUT_SECONDS)
            q_resp.raise_for_status()
            q_data = q_resp.json()
            if not isinstance(q_data, dict):
                return
            q_running = q_data.get("queue_running")
            q_pending = q_data.get("queue_pending")
            busy = sum(len(q) for q in (q_running, q_pending) if isinstance(q, list))
            if busy:
                raise LLMError(
                    f"llama-swap GPU busy with {busy} ComfyUI job(s); "
                    f"skipping request (profile={self.profile.label})"
                )
        except (httpx.HTTPError, httpx.TimeoutException, ValueError) as exc:
            logger.warning(
                "llama-swap busy check failed (fail-open, profile=%s): %s",
                self.profile.label,
                type(exc).__name__,
            )

    def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> LLMResponse:
        """system + user の 2 メッセージで chat completion を実行する.

        json_mode=True で response_format=json_object を要求する
        (編集判定 T15 用。台本生成はプレーンテキスト, IMPLEMENTATION_PLAN-1B §8)。
        temperature は通常 profile 値を使い、編集判定 (temp=0 固定,
        design-inheritance §4.2) のみ呼び出し側で上書きする。ただし
        profile.send_temperature=False のモデル (T64: temperature 指定不可の
        OpenAI Luna 系) では、この引数の指定有無に関わらず body から
        temperature を完全に省略する。profile.extra_body が指定されていれば
        最後に body へマージし、既存キーとの衝突は extra_body 側が勝つ
        (T65: プロバイダ固有の隠しパラメータ、例 deepseek-v4-flash の
        reasoning_effort="none" による reasoning 垂れ流し抑止)。
        """
        body: dict[str, Any] = {
            "model": self.profile.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            self.profile.token_param: self.profile.max_tokens,
            "stream": False,
        }
        if self.profile.send_temperature:
            body["temperature"] = (
                self.profile.temperature if temperature is None else temperature
            )
        if self.profile.seed is not None:
            body["seed"] = self.profile.seed
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.profile.provider is LLMProvider.OLLAMA:
            # reasoning モデルの思考出力を抑止 (design-inheritance §9)
            body["think"] = False
        if self.profile.extra_body:
            # プロバイダ固有の隠しパラメータ (T65)。既存キーとの衝突は extra_body が勝つ
            body.update(self.profile.extra_body)

        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        url = f"{self._base_url}/chat/completions"
        data = self._post_with_retry(url, body, headers)
        return self._parse_response(data)

    def _post_with_retry(
        self, url: str, body: dict[str, Any], headers: dict[str, str]
    ) -> Any:
        """一過性の失敗 (接続断・5xx/429) を想定し最大 MAX_RETRIES 回リトライ (要件 §9.3)."""
        read_timeout = (
            self.profile.timeout_seconds
            if self.profile.timeout_seconds is not None
            else TIMEOUT_SECONDS
        )
        timeout = httpx.Timeout(read_timeout, connect=min(CONNECT_TIMEOUT_SECONDS, read_timeout))
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            if self.profile.check_llama_swap_busy:
                self._check_llama_swap_not_busy()
            try:
                resp = httpx.post(url, json=body, headers=headers, timeout=timeout)
                resp.raise_for_status()
                return resp.json()
            except (httpx.HTTPError, httpx.TimeoutException, ValueError) as exc:
                last_exc = exc
                if attempt < MAX_RETRIES:
                    logger.info(
                        "LLM retry %d/%d for profile=%s: %s",
                        attempt + 1,
                        MAX_RETRIES,
                        self.profile.label,
                        exc,
                    )
                continue
        raise LLMError(
            f"LLM request failed after {MAX_RETRIES + 1} attempts "
            f"(profile={self.profile.label}): {last_exc}"
        ) from last_exc

    def _parse_response(self, data: Any) -> LLMResponse:
        """choices[0].message.content を取り出す. 外部応答なので形を信用しない."""
        if not isinstance(data, dict):
            raise LLMError(f"LLM response is not a JSON object (profile={self.profile.label})")
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"LLM response has no choices (profile={self.profile.label})")
        message = choices[0].get("message") or {}
        # reasoning モデルは content 空で reasoning_content / reasoning に本文を吐くことがある
        # (多数フィールドを順に試す頑健設計, design-inheritance §9。reasoning は Ollama 実測)
        raw_content = message.get("content")
        if raw_content:
            content = _strip_think_tags(str(raw_content))
        else:
            content = ""
            for field in ("reasoning_content", "reasoning"):
                content = str(message.get(field) or "")
                if content:
                    break
        if not content:
            raise LLMError(f"LLM response has empty content (profile={self.profile.label})")
        usage = data.get("usage") or {}
        return LLMResponse(
            content=content,
            model=str(data.get("model") or self.profile.model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )
