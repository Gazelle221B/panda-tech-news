# ADR-0009: Linux 機の llama-swap で役割ごとに異なるモデルを使う

- 日付: 2026-12-20
- ステータス: Accepted
- 決定者: プロダクトオーナー指示 (2026-12-20)
- 関連: [ADR-0005](./ADR-0005-llm-roles-ab-test.md)、[config/llm_profiles.yaml](../../config/llm_profiles.yaml)、[config/hal_persona.yaml](../../config/hal_persona.yaml)、T69

## 決定と根拠

ADR-0005 の役割分離方針をローカルの llama-swap に適用する。variant A の編集と執筆に別系統のモデルを使い、ASR の曖昧域判定にも専用のモデルを割り当てる。

| 役割 | プロファイル | モデル | 選定理由 |
|---|---|---|---|
| editor | linux-qwen38 | huihui-qwen38-flash-next | 中国語のテック記事の文脈理解と JSON 出力の安定性を重視する |
| writer | linux-deepseek | deepseek-v4.1-flash-abliterated | 日本語の台本生成とルビ注釈に適する |
| asr_judge | linux-qwen4 | qwen4-35b-a3b-unbound | 期待文と ASR 書き起こしの比較ではハルシネーション率の低さを優先する |

単一 GPU スロットでは、工程間のモデル切替に約 30〜55 秒かかる。単一モデルを常駐させる案は切替時間を省けるが、役割ごとの適性を優先し、各プロファイルの `timeout_seconds: 240` で VRAM の入れ替え時間を見込む。

公開リポジトリに実ホスト名や IP を記録せず、接続先は環境変数 `LINUX_LLM_BASE_URL` (例 `http://<linux-host>:8080/v1`) で指定する。

## 影響

- 初回と各リトライの送信前に ComfyUI の状態を確認する。ジョブ実行中または待機中にモデル切替が必要なら送信を見送る。稼働確認の通信失敗時は警告を残して続行する。
- 接続待ちは最大 10 秒とし、推論の読み取り待ちと分ける。ASR 判定は LLM 不通時や GPU 競合時に機械判定へ戻す。
- writer の全呼び出しが `LLMError` なら台本を保存せず失敗とする。一部の失敗や本文の検証違反にはテンプレートを使える。
- `daily_pipeline.sh` は `draft` の異常終了を通知し、前回台本の再配信を防ぐため `produce` と `publish` をスキップする。

## Linux 機が止まった日の扱い

配信しない (2026-12-21 プロダクトオーナー決定)。有料クラウド API への自動切替は入れず、`draft` の失敗を通知してその日の音声と動画をスキップする。クラウドと Ollama のプロファイルは手動切替用に残す。
