# ADR-0011: RSSHub を Linux 機で動かす

- ステータス: Accepted
- 日付: 2026-12-21
- 決定者: プロダクトオーナーの委任による Claude Fable 5.2 の代理判断
- 関連: [ADR-0004](./ADR-0004-rsshub-self-host.md) / [ADR-0009](./ADR-0009-linux-local-llm-multi-model.md) / [ADR-0010](./ADR-0010-linux-cpu-tts-asr.md)

## コンテキスト

RSSHub は Windows 機の Docker Desktop で動かしていた。Docker Desktop が起動しておらず、12 月の放送では RSSHub 経由の 3 ソース (掘金 2 つ、IndieNova) が毎回「接続拒否」で失敗し、収集は 10 ソース中 6 ソースだった。

ADR-0004 は「本番運用 (Sprint 3 以降) では Linux ホスト常駐を再評価」としていた。本 ADR はその再評価にあたる。セルフホストという決定は変えない。

## 決定

- RSSHub を Linux 機の Docker で動かす。`restart: unless-stopped` で常駐させる。
- `docker-compose.yml` はループバック (`127.0.0.1:1200`) だけで待ち受ける。Linux 機では `tailscale serve` で tailnet に限って公開する (ADR-0010 と同じ方式)。
- Windows 機は `.env` の `RSSHUB_BASE_URL` で Linux 機を指す。接続先は公開リポジトリに書かない。

## 根拠

- Linux 機が止まった日は、台本を作れず配信しない (ADR-0009)。RSSHub を同じ機体に置いても、配信できる日は減らない。
- Docker Desktop は Windows へのログオンを前提に動くため、再起動後やスリープ明けの 06:30 に起動している保証がない。
- 切り替えは `.env` の 1 行で、戻すのも同じ 1 行で済む。コードの変更は不要 (`expand_rsshub_url` が URL の先頭を置き換える)。

## 検討した代替案

- **Windows 機で Docker Desktop を自動起動する**: 上の理由で起動の保証がない。失敗すれば今と同じ 6/10 になる。
- **何もしない**: 3 ソースを失ったままになる。

## 影響

- Linux 機に常駐するコンテナが 1 つ増える。
- `docker-compose.yml` をループバックだけにしたため、開発機で別の機器から RSSHub を使うことはできなくなる (開発機自身からは `localhost` のまま使える)。
- 3 ソースが 3 営業日続けて失敗したとき、Cookie が必要なルートを導入するとき、日次ジョブを動かす機体を変えるときに見直す。
