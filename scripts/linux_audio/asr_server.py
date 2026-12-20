"""Cohere Transcribe 2.0 を OpenAI 互換 API で配信する小さなサーバ (T70, ADR-0010).

Linux 機で常駐させる専用スクリプト。番組本体の依存には含めない
(`requirements.txt` を専用 venv へ導入する)。CPU のみで動かし、GPU は LLM に空ける。

- `GET /health`: 読み込み後に 200
- `POST /v1/audio/transcriptions`: multipart の `file` (wav) → `{"text": ...}`

ループバックだけで待ち受ける。他の端末へは `tailscale serve` で tailnet 内に限り公開する。
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import librosa
import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

MODEL_ID = "CohereLabs/cohere-transcribe-2.0"
MAX_BODY_BYTES = 64 * 1024 * 1024
SAMPLE_RATE = 16000

logger = logging.getLogger("panda-asr")


class Transcriber:
    def __init__(self) -> None:
        self._processor: Any = AutoProcessor.from_pretrained(MODEL_ID)
        self._model: Any = AutoModelForSpeechSeq2Seq.from_pretrained(
            MODEL_ID, dtype=torch.bfloat16
        ).eval()
        self._lock = threading.Lock()  # CPU を取り合わないよう 1 件ずつ処理する

    def __call__(self, wav: bytes) -> str:
        audio, _ = librosa.load(io.BytesIO(wav), sr=SAMPLE_RATE)
        with self._lock, torch.inference_mode():
            inputs = self._processor.apply_transcription_request(audio, language="ja").to(
                "cpu", dtype=self._model.dtype
            )
            output = self._model.generate(**inputs, max_new_tokens=256)
            text = self._processor.decode(
                output,
                skip_special_tokens=True,
                audio_chunk_index=inputs.get("audio_chunk_index"),
            )[0]
        return str(text).strip()


def extract_file(content_type: str, body: bytes) -> bytes | None:
    """multipart/form-data から `file` の中身を取り出す."""
    header = f"Content-Type: {content_type}\r\n\r\n".encode()
    message = BytesParser(policy=HTTP).parsebytes(header + body)
    if not message.is_multipart():
        return None
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            payload = part.get_payload(decode=True)
            return payload if isinstance(payload, bytes) else None
    return None


def make_handler(transcribe: Transcriber) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 60

        def _reply(self, status: int, payload: dict[str, str]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._reply(200, {"status": "ok", "model": MODEL_ID})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/v1/audio/transcriptions":
                self._reply(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY_BYTES:
                self.close_connection = True
                self._reply(413, {"error": "invalid body size"})
                return
            wav = extract_file(self.headers.get("Content-Type", ""), self.rfile.read(length))
            if not wav:
                self._reply(400, {"error": "file is required"})
                return
            try:
                text = transcribe(wav)
            except Exception:
                logger.exception("transcription failed")
                self._reply(500, {"error": "transcription failed"})
                return
            self._reply(200, {"text": text})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18451)
    parser.add_argument("--threads", type=int, default=12)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    torch.set_num_threads(args.threads)
    transcribe = Transcriber()
    logger.info("ready: %s", MODEL_ID)
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(transcribe)).serve_forever()


if __name__ == "__main__":
    main()
