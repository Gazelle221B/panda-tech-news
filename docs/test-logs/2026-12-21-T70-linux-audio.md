# T70 — Irodori v5 と Cohere Transcribe を Linux 機で使う

- 日付: 2026-12-21
- ブランチ: `agent/T70-irodori-v5-linux-audio`
- 実装: Claude Code
- 設計判断: [ADR-0010](../adr/ADR-0010-linux-cpu-tts-asr.md)

## 変更

- `tts/irodori_v5.py`: v5 エンジンと疎通確認。`daily_pipeline.sh` は開始時に疎通を見て v5 か v3 を選ぶ。
- `tts/asr_gate.py`: Linux 機の文字起こしを使う `RemoteAsrBackend`。失敗したらローカル Whisper に切り替える。「増減」「できない」などの食い違いは、類似度が高くても LLM 判定に回す。
- `tts/normalize.py`: 「2800超の」を「2800を超える」に言い換える (「2800兆」と同音のため)。`バイドゥ (バイドゥ)` のように空白を挟む重複も 1 回だけ読む。
- `script/`: 中国語を訳し残した台本を 1 回書き直させる。直らなくても定型文には落とさない。
- `config/reading_dict.yaml`: 12/17 と 12/18 に残っていた中国語の訳と読み。
- `scripts/linux_audio/`: Linux 機に置くサーバと systemd ユニット。

## 実機確認

12/17 と 12/18 は、どちらも 2 文が ASR ゲートで不合格になり音声を配信できなかった日。

| 確認 | 結果 |
|---|---|
| 両日の台本で `produce` を各 3 回 (DB は複製、投稿なし) | 6 回とも mp3 完成。1 回 97〜116 秒、-16.3 LUFS |
| そのうち 12/17 の 3 回 | 毎回「百曜科技…」の 1 文を除外 (許容は 1 文まで) |
| わざと誤読した 10 文の検出 | 修正前 8 → 修正後 10 |
| 正しく読んだ 10 文の誤検出 | 2 回試して 1 件と 0 件 |
| 中国語の訳し残し | 過去の 40 話題中 16 件 → 新しいプロンプトの 24 話題中 0 件 |
| Windows 機から両サービスへの疎通 | HTTP 200 |

訳し残しの比較は、話題もモデルの版も異なるため目安にとどまる。

## Linux 機への設置

```bash
mkdir -p ~/panda-audio/asr && cd ~/panda-audio
# irodori-cpu v0.2.1 の実行ファイルを配置し、SHA-256 を照合する
./irodori-cpu pull irodori-tts-v5
./irodori-cpu voice hal.wav hal.voice.gguf
uv venv --python 3.12 asr/.venv
uv pip install --python asr/.venv/bin/python --index-strategy unsafe-best-match -r requirements.txt
hf download CohereLabs/cohere-transcribe-2.0
systemctl --user enable --now panda-tts panda-asr
tailscale serve --bg --http=8450 http://127.0.0.1:18450
tailscale serve --bg --http=8451 http://127.0.0.1:18451
```

## 独立レビュー (GPT-6.3 Astra `medium`) — `CHANGES_REQUESTED`

| 指摘 | 対応 |
|---|---|
| H1 Linux 機の全停止で台本生成も止まる | 有料 API への自動切り替えは費用の判断が要るため保留 (ADR-0009)。ADR-0010 の説明を訂正 |
| H2 候補ゼロの日に前回の台本を再配信できる | T70 以前からの不具合。別 Issue で扱う |
| H3 意味が逆の音声が judge 不在時に通る | 修正。「可能／不可能」も追加。実データ 63 文で誤検出の増加なし |
| M4 v3 用の認証情報と caption が v5 へ送られる | 修正 |
| M5 「渋谷歌舞伎」が「渋グーグル舞伎」になる | 修正 |
| M6 / M7 文字起こしサーバの異常入力と同時処理 | 修正 |
| L8 / L9 / L10 言い換え・中国語検出・空応答 | 修正 |

再レビューは `PASS_WITH_NOTES`。L11 (異常に長い Content-Length) と L12 (テストの環境依存) は修正した。L13 (壊れた wav に 400 でなく 500 を返す) は、呼び出し側の動作が変わらないため見送った。H2 は Issue #114 で扱う。

## 残課題

- 既存の `CHINESE_TITLE_SIGNAL_HAN` には「条」「担」「号」など日本語でも使う字が含まれ、「利用条件」のような引用が発話時に「この話題」へ置き換わる。T70 では変更していない。
- v4 シャドーラン (Issue #88) は毎日動いている。v5 の採用で役目を終えたため、停止を判断する。
