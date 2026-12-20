"""Irodori-TTS v5 (Linux 機の irodori-cpu) アダプタ (T70, ADR-0010).

irodori-cpu は v3 サーバと同じ OpenAI 互換 `POST /v1/audio/speech` を持つため、
リトライ・wav 検証は `IrodoriTTSEngine` を再利用する。接続先は公開リポジトリへ書かず
`.env` の `IRODORI_V5_BASE_URL` でのみ指定する。

`python -m karyu_tech_news.tts.irodori_v5` は疎通確認で、使えれば 0、使えなければ 1 で
終了する。日次ジョブはこれを見て、v5 と同一マシン上の v3 のどちらを使うか決める。
"""
from __future__ import annotations

import os
import sys

import httpx

from karyu_tech_news.config import load_settings
from karyu_tech_news.tts.engine import Capabilities, TTSError
from karyu_tech_news.tts.irodori import IRODORI_MAX_CHARS, IrodoriTTSEngine

BASE_URL_ENV = "IRODORI_V5_BASE_URL"
MODEL = "irodori-tts-v5"
# 実測は最長 5 秒。日次ジョブが v3 用に延ばす IRODORI_TIMEOUT (1800 秒) は引き継がない。
TIMEOUT_SECONDS = 180.0
HEALTH_TIMEOUT_SECONDS = 10.0


class IrodoriV5Engine(IrodoriTTSEngine):
    """irodori-cpu 上の Irodori-TTS v5-Small (40 ステップ) を使うエンジン."""

    def __init__(self, *, base_url: str | None = None) -> None:
        resolved = base_url or os.getenv(BASE_URL_ENV)
        if not resolved:
            raise TTSError(f"{BASE_URL_ENV} 未設定。.env に Linux 機の接続先を設定してください")
        # v3 用の IRODORI_API_KEY / IRODORI_CAPTION を別サーバへ送らない
        super().__init__(base_url=resolved, model=MODEL, api_key_env="IRODORI_V5_API_KEY")
        self._caption = None
        self._timeout = TIMEOUT_SECONDS

    def name(self) -> str:
        return MODEL

    def capabilities(self) -> Capabilities:
        # v5 の演技指定は絵文字でなくタグ形式。話法キャプションの渡し方も v3 と異なる。
        return Capabilities(
            emoji_style=False,
            voice_clone=True,
            streaming=False,
            max_chars=IRODORI_MAX_CHARS,
            voice_design=False,
        )


def is_available() -> bool:
    """v5 サーバが応答するか (未設定・接続失敗は False)."""
    base_url = os.getenv(BASE_URL_ENV)
    if not base_url:
        return False
    try:
        url = f"{base_url.rstrip('/')}/health"
        return httpx.get(url, timeout=HEALTH_TIMEOUT_SECONDS).status_code == 200
    except (httpx.HTTPError, httpx.InvalidURL):
        return False


if __name__ == "__main__":
    load_settings()
    sys.exit(0 if is_available() else 1)
