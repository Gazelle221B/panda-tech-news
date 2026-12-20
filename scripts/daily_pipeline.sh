#!/usr/bin/env bash
# 華流テック通信 — 日次自動配信パイプライン (T33)
#
# collect → draft(variant A) → produce(Irodori 参照音声) を順に実行し、各段で Discord へ
# ニュースサマリー / 台本 / 完パケ mp3 を配信する。launchd から平日朝に 1 回起動される想定。
#
# 設計方針:
#   - 各 CLI は内部で fail-open (1 ソース失敗で止めない / Discord 失敗で collect を fail させない)。
#     collect が失敗しても draft へ進む (set -e は使わない)。
#     ただし最終 produce の品質ゲート失敗は、通知と cleanup 後に非 0 終了して外部監視へ伝える。
#   - draft 失敗時は通知し、前回台本の再配信を防ぐため produce / publish をスキップする。
#   - Irodori サーバ (ローカル) は produce に必須。未起動なら起動し health を待ち、本ジョブが
#     起動した場合のみ終了時に停止する (外部起動分は残す)。
#   - launchd は最小環境で動くため PATH / cwd / 必要 env をすべて明示する。
#   - T55 (Issue #49): swap 枯渇下では TTS 合成が最大 10 倍劣化し、client timeout → 503 連鎖 →
#     fail-fast する事象を実運用で観測した。produce 直前に軽量な資源チェック (swap/load) を行い、
#     閾値超過時は produce を実行せずスキップする ("資源不足なら最初から挑まない")。
#     collect / draft は軽量なため対象外 (常に実行)。
set -uo pipefail

# launchd の最小 PATH を先に補う (以降の command -v が解決できるように)。
# Homebrew (ffmpeg = T30 マスタリング必須) を含める: launchd は bare PATH のため
# /opt/homebrew/bin (Apple Silicon) / /usr/local/bin (Intel) を明示しないと ffmpeg 不在で produce が rc=1。
export PATH="${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

# Issue #95 根因4: Task Scheduler 経由では .cmd 側の `set PYTHONUTF8=1` が cmd.exe の
# UTF-8/cp932 誤パース事故 (rem 行がコマンド断片として実行される) で失効することがある。
# bash 層でも冗長に設定し、.cmd 側が失効しても Python の stdout/stderr が UTF-8 になる
# 二重化を行う (main.py 側の stdio hardening と合わせた多層防御)。
export PYTHONUTF8=1

# パスは env で上書き可。既定はスクリプト位置 / $HOME / PATH から解決しポータビリティを確保する。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${KARYU_PROJECT_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
IRODORI_DIR="${KARYU_IRODORI_DIR:-${HOME}/tools/Irodori-TTS-Server}"
UV="${KARYU_UV:-$(command -v uv || echo "${HOME}/.local/bin/uv")}"
# サーバは localhost のみにバインドし LAN 露出を避ける (Copilot 指摘)。health も同 host。
HEALTH_URL="${KARYU_HEALTH_URL:-http://127.0.0.1:8088/health}"

export IRODORI_TIMEOUT="${IRODORI_TIMEOUT:-1800}"  # T55/Issue #49: 07-13朝の最悪実測1211sに対する余裕 (旧300は503連鎖の一因)

# T55 (Issue #49): produce 前の資源プリフライト閾値。env で上書き可。
# 不正値 (非数値/空/負) は resources_ok() 内で既定値へ置換して WARN する (Codex レビュー指摘:
# 例えば KARYU_MAX_SWAP_MB=abc は awk の文字列比較でチェックが無効化され produce が走ってしまう)。
DEFAULT_MAX_SWAP_MB=12000  # swap 使用量 (MB)。実RAM 16GB機で12〜22GB枯渇を観測
DEFAULT_MAX_LOAD=25        # load average 1分値
KARYU_MAX_SWAP_MB="${KARYU_MAX_SWAP_MB:-$DEFAULT_MAX_SWAP_MB}"
KARYU_MAX_LOAD="${KARYU_MAX_LOAD:-$DEFAULT_MAX_LOAD}"
# T34: 本スクリプトが起動する Irodori サーバは 600M VoiceDesign checkpoint を使う
# (caption 話法制御を有効化)。既存稼働サーバを health チェックで再利用する場合は、
# そのサーバが 600M であることが前提 (人間が 500M を停止し 600M を起動済みのこと)。
export IRODORI_HF_CHECKPOINT="${IRODORI_HF_CHECKPOINT:-Aratako/Irodori-TTS-600M-v3-VoiceDesign}"

LOG_DIR="${PROJECT_DIR}/data/logs"
mkdir -p "$LOG_DIR"
STAMP="$(date '+%Y%m%d_%H%M%S')"
LOG="${LOG_DIR}/daily_${STAMP}.log"
PIDFILE="${LOG_DIR}/.irodori.pid"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG"; }

health_ok() { curl -fsS -o /dev/null --max-time 5 "$HEALTH_URL"; }

# T55 (Issue #49): 有限の非負数 (整数または小数) のみ受理する数値検証。
# 負数・nan・inf・空・非数値を弾く (Codex レビュー: awk へ非数値を渡すと文字列比較になり
# 閾値チェックが黙って無効化されるため、比較前に必ず通す)。
is_nonneg_number() { [[ "$1" =~ ^[0-9]+([.][0-9]+)?$ ]]; }

# T75 (Issue #75): OS 判定。Windows (Git Bash/MSYS) には vm_stat/sysctl が存在しないため、
# 資源取得コマンドを切り替える。load average は Windows に直接の等価指標が無いため未対応
# (§ resources_ok の分岐コメント参照)。
IS_WINDOWS=0
case "$(uname -s 2>/dev/null)" in
  MINGW*|MSYS*|CYGWIN*) IS_WINDOWS=1 ;;
esac

# T98 (Issue #98): Windows 孫プロセス孤児化対策。
#
# `nohup "$UV" run python -m irodori_openai_tts ... & echo $! > "$PIDFILE"` の `$!` は
# Git Bash (MSYS) 上の **uv (uv.exe) の PID** でしかない。Windows は execve によるプロセス
# 置換ができないため、実際にポートを listen する python.exe は uv.exe の子 (nohup から見て
# 孫) プロセスとして別に起動される。従来の `kill "$PID"` は uv.exe しか殺せず、実サーバは
# 孤児として残存する — にも関わらず PID ガード (`ps -p "$PID" -o command= | grep -q
# irodori_openai_tts`) は uv のコマンドラインにマッチするため「Irodori サーバ停止」と正常
# ログを残す (偽陽性)。2026-08-08 の v4 プレビュー配信 (PR #104) で同型バグを実証済みで、
# 本スクリプトは 7月から毎日 12:00/朝の実行のたびに孤児サーバを積み増していたと確定した
# (Issue #98 の swap 枯渇の一因)。
#
# 対策は `scripts/shadow_v4_run.py::find_listening_pid`/`kill_pid` と同じ保守的方針:
# $PID (MSYS PID) を taskkill に渡さず、ポートの実 listener を netstat で Windows PID として
# 特定し、一意に特定できた場合のみ taskkill する。特定できなければ WARNING で fail-open
# (無関係なプロセスを誤って kill しない)。POSIX (mac) は exec 置換により `$!` が実サーバ
# そのものなので、従来の kill で十分 (この経路は Windows のみで使う)。

# HEALTH_URL (例: http://127.0.0.1:8088/health) からポート番号を取り出す。
# 取得できなければ空文字を返す (呼び出し側で確認スキップ)。
irodori_port_from_health_url() {
  printf '%s\n' "$HEALTH_URL" | sed -n 's#^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]*:\([0-9]\+\).*#\1#p'
}

# `netstat -ano -p TCP` から `port` を LISTENING している Windows PID を特定する。
# 0件/複数件/コマンド失敗はすべて空文字を返す (fail-open, 誤 kill 防止)。
# MSYS_NO_PATHCONV=1: netstat/taskkill の `/F` `/T` `/PID` 等の単一スラッシュ引数が
# MSYS の自動パス変換で壊れる (絶対パス扱いされる) のを防ぐ。
find_listening_pid_windows() {
  local port="$1"
  local pids count
  pids="$(MSYS_NO_PATHCONV=1 netstat -ano -p TCP 2>/dev/null | awk -v want=":${port}" '
    toupper($1) == "TCP" && toupper($4) == "LISTENING" {
      addr = $2
      n = length(want)
      if (substr(addr, length(addr) - n + 1) == want) { print $5 }
    }
  ' | sort -u)"
  count="$(printf '%s\n' "$pids" | grep -c '^[0-9]\+$' || true)"
  [ "$count" = "1" ] && printf '%s' "$pids"
}

# ポートにまだ実サーバが LISTEN していれば、netstat で特定した Windows PID を
# taskkill /F /T でプロセスツリーごと停止する (Windows 専用, fail-open)。
stop_orphaned_windows_server() {
  local port="$1"
  local winpid
  winpid="$(find_listening_pid_windows "$port")"
  if [ -z "$winpid" ]; then
    log "WARNING: ポート ${port} の LISTENING PID を一意に特定できず、追加停止をスキップします (fail-open)"
    return 1
  fi
  log "ポート ${port} がまだ LISTEN 中 (Windows PID ${winpid}, 孫プロセス孤児化疑い) — taskkill /T /F で追加停止します"
  if MSYS_NO_PATHCONV=1 taskkill /F /T /PID "$winpid" >>"$LOG" 2>&1; then
    log "taskkill 成功 (PID ${winpid})"
  else
    log "WARNING: taskkill 失敗 (PID ${winpid})"
  fi
}

# T55 (Issue #49): sysctl から swap 使用量 (MB) を解析する。macOS の
# "total = ... used = 12345.67M free = ..." 形式 (取得失敗時は空文字)。
get_swap_used_mb_sysctl() {
  sysctl -n vm.swapusage 2>/dev/null | sed -n 's/.*used = \([0-9.]*\)M.*/\1/p'
}

# T55 (Issue #49): sysctl から load average 1分値を解析する。macOS の
# "{ 1.23 2.34 3.45 }" 先頭値 (取得失敗時は空文字)。
get_load_1min_sysctl() {
  sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}'
}

# T75 (Issue #75): Windows 相当の swap 使用量 (MB) を PowerShell 経由で取得する。
# Win32_PageFileUsage の CurrentUsage (MB) 合計はページファイル (仮想メモリのコミット
# 済み使用量) を表し、T55 が対策する「swap 枯渇による TTS 劣化」と同じ意味の指標になる。
# ページファイル無効化機で結果が空になった場合は空文字を返し、呼び出し側で N/A 扱いにする。
get_swap_used_mb_windows() {
  powershell -NoProfile -Command \
    "(Get-CimInstance Win32_PageFileUsage | Measure-Object -Property CurrentUsage -Sum).Sum" \
    2>/dev/null | tr -d '[:space:]'
}

# T55 (Issue #49): produce 前の資源プリフライトチェック。swap 使用量が KARYU_MAX_SWAP_MB
# を超える、または load average 1分値が KARYU_MAX_LOAD を超える場合に false (1) を返す。
# 資源値は KARYU_SWAP_USED_MB / KARYU_LOAD_1MIN の注入 (契約テスト経路) を優先し、
# 未設定・不正値なら sysctl 実測へフォールバック。最終的に数値を得られない場合
# (sysctl 非対応環境など) は fail-open で true (0) を返す。
# RESOURCE_SWAP_USED_MB / RESOURCE_LOAD_1MIN に取得値を残し、呼び出し側の通知文言に使う。
# Issue #98: どちらの指標が閾値超過したか (RESOURCE_*_EXCEEDED) と、判定に使った実際の
# 閾値 (RESOURCE_MAX_*、不正値は既定へ置換済みの値) も呼び出し側の通知文言用に残す。
RESOURCE_SWAP_USED_MB=""
RESOURCE_LOAD_1MIN=""
RESOURCE_MAX_SWAP_MB=""
RESOURCE_MAX_LOAD=""
RESOURCE_SWAP_EXCEEDED=0
RESOURCE_LOAD_EXCEEDED=0
resources_ok() {
  local swap_used load1 max_swap max_load swap_exceeded load_exceeded

  # 閾値の検証: 不正値は安全側 = 既定値へ置換 (チェックの黙殺を防ぐ)
  max_swap="$KARYU_MAX_SWAP_MB"
  if ! is_nonneg_number "$max_swap"; then
    log "WARNING: KARYU_MAX_SWAP_MB 不正値 '${max_swap}' — 既定 ${DEFAULT_MAX_SWAP_MB} で判定"
    max_swap="$DEFAULT_MAX_SWAP_MB"
  fi
  max_load="$KARYU_MAX_LOAD"
  if ! is_nonneg_number "$max_load"; then
    log "WARNING: KARYU_MAX_LOAD 不正値 '${max_load}' — 既定 ${DEFAULT_MAX_LOAD} で判定"
    max_load="$DEFAULT_MAX_LOAD"
  fi

  # 資源値の検証: 注入値が不正なら実測へフォールバック (= 既定の取得経路。Windows は
  # PowerShell、それ以外は sysctl)。
  swap_used="${KARYU_SWAP_USED_MB:-}"
  if [ -n "$swap_used" ] && ! is_nonneg_number "$swap_used"; then
    log "WARNING: KARYU_SWAP_USED_MB 不正値 '${swap_used}' — 実測へフォールバック"
    swap_used=""
  fi
  if [ -z "$swap_used" ]; then
    if [ "$IS_WINDOWS" = "1" ]; then
      swap_used="$(get_swap_used_mb_windows)"
    else
      swap_used="$(get_swap_used_mb_sysctl)"
    fi
  fi

  load1="${KARYU_LOAD_1MIN:-}"
  if [ -n "$load1" ] && ! is_nonneg_number "$load1"; then
    log "WARNING: KARYU_LOAD_1MIN 不正値 '${load1}' — 実測へフォールバック"
    load1=""
  fi
  # T75 (Issue #75): Windows には load average に直接相当する指標が無い。CPU 使用率などの
  # 代替値を無理に充てると KARYU_MAX_LOAD (Unix load average 前提の既定 25) と意味が食い違い
  # 誤判定を招くため、Windows では取得を試みず明示的に N/A のままにする (§ 下の分岐で INFO ログ)。
  if [ -z "$load1" ] && [ "$IS_WINDOWS" != "1" ]; then
    load1="$(get_load_1min_sysctl)"
  fi

  local swap_known=0 load_known=0
  is_nonneg_number "$swap_used" && swap_known=1
  is_nonneg_number "$load1" && load_known=1

  if [ "$swap_known" = "0" ] && [ "$load_known" = "0" ]; then
    log "WARNING: 資源チェック値を取得できず (swap=${swap_used:-N/A}, load=${load1:-N/A}) — fail-open で続行"
    return 0
  fi

  # T75 (Issue #75): 片方だけ未取得でも、取得できた指標のみで判定する (Windows で load が
  # 常に N/A でも、実装済みの swap チェックを無効化しないため)。
  if [ "$load_known" = "0" ]; then
    if [ "$IS_WINDOWS" = "1" ]; then
      log "INFO: load average は Windows 未対応のため N/A (既知の制約, Issue #75) — swap のみで判定"
    else
      log "WARNING: load average を取得できず (N/A) — swap のみで判定"
    fi
  fi
  if [ "$swap_known" = "0" ]; then
    log "WARNING: swap 使用量を取得できず (N/A) — load のみで判定"
  fi

  RESOURCE_SWAP_USED_MB="${swap_used:-N/A}"
  RESOURCE_LOAD_1MIN="${load1:-N/A}"
  RESOURCE_MAX_SWAP_MB="$max_swap"
  RESOURCE_MAX_LOAD="$max_load"

  swap_exceeded=0
  [ "$swap_known" = "1" ] && swap_exceeded="$(awk -v v="$swap_used" -v max="$max_swap" 'BEGIN { print (v + 0 > max + 0) ? 1 : 0 }')"
  load_exceeded=0
  [ "$load_known" = "1" ] && load_exceeded="$(awk -v v="$load1" -v max="$max_load" 'BEGIN { print (v + 0 > max + 0) ? 1 : 0 }')"
  RESOURCE_SWAP_EXCEEDED="$swap_exceeded"
  RESOURCE_LOAD_EXCEEDED="$load_exceeded"

  if [ "$swap_exceeded" = "1" ] || [ "$load_exceeded" = "1" ]; then
    log "資源不足のため produce をスキップ (swap=${RESOURCE_SWAP_USED_MB}M [閾値 ${max_swap}M] / load=${RESOURCE_LOAD_1MIN} [閾値 ${max_load}])"
    return 1
  fi

  log "資源チェック OK (swap=${RESOURCE_SWAP_USED_MB}M, load=${RESOURCE_LOAD_1MIN})"
  return 0
}

# Issue #98: 資源ガード発動 (produce スキップ) 時の Discord 通知文言を組み立てる。
# 08-06/08-07 の実運用では notify_failure() の汎用「失敗通知」テンプレートに埋もれて
# 3営業日気づけなかった (通知自体は送信されていた)。他の失敗通知と一目で区別できるよう、
# 冒頭に断定的な見出し (「可能性があります」等の曖昧表現は使わない) を置き、
# 実測値・閾値・超過した指標 (swap/load いずれか、または両方)・ログパス・Issue参照を明示する。
# resources_ok() 呼び出し後の RESOURCE_* グローバル変数を読む前提 (単体では resources_ok
# 未呼び出しだと空文字/0 のままになる)。第1引数 (任意) はログファイルパス。
build_resource_guard_message() {
  local log_path="${1:-${LOG:-N/A}}"
  local detail=""
  if [ "$RESOURCE_SWAP_EXCEEDED" = "1" ]; then
    detail="swap ${RESOURCE_SWAP_USED_MB}M が閾値 ${RESOURCE_MAX_SWAP_MB}M を超過"
  fi
  if [ "$RESOURCE_LOAD_EXCEEDED" = "1" ]; then
    if [ -n "$detail" ]; then
      detail="${detail} / load ${RESOURCE_LOAD_1MIN} が閾値 ${RESOURCE_MAX_LOAD} を超過"
    else
      detail="load ${RESOURCE_LOAD_1MIN} が閾値 ${RESOURCE_MAX_LOAD} を超過"
    fi
  fi
  printf '%s\n%s\n%s\n%s\n' \
    "🚨 リソースガード発動: 本日の配信はありません" \
    "${detail}したため produce をスキップしました。ホストのメモリ状況を確認してください。" \
    "ログ: ${log_path}" \
    "詳細: Issue #98"
}

cd "$PROJECT_DIR" || { echo "FATAL: cd $PROJECT_DIR 失敗" >&2; exit 1; }

# 多重起動ガード: mkdir は POSIX で原子的。catch-up 発火と手動実行が produce(~30-40分)中に
# 重なって同一 DB へ並走するのを防ぐ。取得失敗 = 既に実行中なら即終了。
LOCK_DIR="${LOG_DIR}/.daily_pipeline.lock"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  log "別の daily_pipeline が実行中 (lock: ${LOCK_DIR}) — 多重起動を回避して終了"
  exit 0
fi
trap 'rm -rf "$LOCK_DIR"' EXIT

log "=== 日次パイプライン開始 (IRODORI_TIMEOUT=${IRODORI_TIMEOUT}) ==="

# --- TTS エンジン選択 (T70) ---
# Linux 機の v5 が応答すればそれを使い、止まっている日は同一マシンの v3 で配信を続ける。
if "$UV" run python -m karyu_tech_news.tts.irodori_v5 >> "$LOG" 2>&1; then
  TTS_ENGINE="irodori-tts-v5"
else
  TTS_ENGINE="irodori-tts-v3"
  log "WARNING: Irodori v5 (Linux 機) に接続できないため v3 を使用"
fi
log "TTS エンジン: ${TTS_ENGINE}"

# --- Irodori v3 サーバ存命確認 (v5 使用時は不要。down なら起動し health を待つ) ---
STARTED_SERVER=0
if [ "$TTS_ENGINE" = "irodori-tts-v5" ]; then
  :
elif health_ok; then
  log "Irodori サーバ: 既に稼働中 (既存を利用)"
else
  log "Irodori サーバ: 未起動 → 起動"
  ( cd "$IRODORI_DIR" && nohup "$UV" run python -m irodori_openai_tts --host 127.0.0.1 --port 8088 \
      >> "${LOG_DIR}/irodori_server_${STAMP}.log" 2>&1 & echo $! > "$PIDFILE" )
  STARTED_SERVER=1
  # 初回はモデルロードがあるため最大 180s 待つ
  for _ in $(seq 1 60); do
    health_ok && { log "Irodori サーバ: 起動完了 (health OK)"; break; }
    sleep 3
  done
  health_ok || log "WARNING: Irodori サーバが health に未到達。produce 失敗の可能性 (fail-open 続行)"
fi

# --- 各段を fail-open で順次実行 ---
run_step() {
  local label="$1"; shift
  log "--- ${label} 開始 ---"
  if "$@" >> "$LOG" 2>&1; then
    log "--- ${label} 成功 ---"
    return 0
  else
    local rc=$?
    log "WARNING: ${label} 失敗 (rc=${rc})"
    return "$rc"
  fi
}

notify_failure() {
  local label="$1"
  local rc="$2"
  local log_path="$3"
  # Issue #98: 第4引数 (任意) — 指定時は既定の汎用テンプレートの代わりにこの文言をそのまま
  # Discord へ送る (資源ガード発動など、緊急性を伝えたい専用ケース向け)。
  local custom_message="${4:-}"

  if "$UV" run python - "$label" "$rc" "$log_path" "$custom_message" >> "$LOG" 2>&1 <<'PY'
from __future__ import annotations

import sys
from pathlib import Path

from karyu_tech_news.config import load_settings
from karyu_tech_news.deliver.discord import post_summary

label, rc, log_path = sys.argv[1], sys.argv[2], sys.argv[3]
custom_message = sys.argv[4] if len(sys.argv) > 4 else ""
settings = load_settings(Path.cwd() / ".env")
webhook_url = settings.discord_error_webhook_url or settings.discord_webhook_url
if not webhook_url:
    print("WARNING: Discord failure alert skipped (webhook not set)")
    raise SystemExit(0)

if custom_message:
    content = custom_message
else:
    content = (
        "⚠️ 華流テック通信 daily_pipeline 失敗通知\n"
        f"- step: {label}\n"
        f"- rc: {rc}\n"
        f"- log: {log_path}\n"
        "音声配信がスキップされた可能性があります。"
    )
ok = post_summary(webhook_url, content)
print("Discord failure alert: " + ("sent" if ok else "failed"))
PY
  then
    log "${label} 失敗通知: 処理完了"
  else
    log "WARNING: ${label} 失敗通知コマンドが失敗"
  fi
}

# --- state.db バックアップ (T47) ---
# collect が新規 items を書き込む前に SQLite スナップショットを取る。item_key 履歴が
# 失われると重複配信を招くため、破損・誤削除からの復旧手段を用意する。
# fail-open: バックアップ失敗はパイプラインを止めない (ログのみ、配信は継続)。
backup_state_db() {
  local db="${PROJECT_DIR}/data/state.db"
  local backup_dir="${PROJECT_DIR}/data/backups"
  local keep=7  # 平日運用で約 1.5 週間分を保持
  [ -f "$db" ] || { log "state.db 未作成 — バックアップをスキップ"; return 0; }
  # 本スクリプトは set -e 非使用のため mkdir 失敗でも即終了しないが、意図を明示して
  # fail-open を自己文書化する (バックアップ不能でも collect 以降は継続)。
  mkdir -p "$backup_dir" 2>>"$LOG" || {
    log "WARNING: バックアップ先ディレクトリ作成失敗 (パイプラインは継続): ${backup_dir}"
    return 0
  }
  local dest="${backup_dir}/state_${STAMP}.db"
  # SQLite Online Backup API (Python sqlite3.Connection.backup) 経由でバックアップする。
  # 従来は `sqlite3 "$db" ".backup '${dest}'"` (sqlite3 CLI) を使っていたが、Git Bash (MSYS)
  # 環境では dest パスがドットコマンド文字列に埋め込まれるため MSYS の自動 POSIX→Windows
  # パス変換が効かず、ネイティブ sqlite3.exe が "/d/..." 形式のパスを解釈できず
  # `Error: cannot open "..."` で失敗することを実運用ログで確認した (2026-08-01, Issue #75)。
  # Python の sqlite3 モジュールは同じ Online Backup API (WAL 中でも安全) を使い、パスは
  # argv 経由で渡るため MSYS の自動変換が効いて Mac / Git Bash 両対応になる。$UV は全段で
  # 既に必須依存のため新規依存は増えない (sqlite3 CLI 不在環境でも動く利点もある)。
  if "$UV" run python - "$db" "$dest" >>"$LOG" 2>&1 <<'PY'
import sqlite3
import sys

src_path, dest_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path)
dest = sqlite3.connect(dest_path)
try:
    with dest:
        src.backup(dest)
finally:
    dest.close()
    src.close()
PY
  then
    log "state.db バックアップ成功: ${dest} ($(du -h "$dest" | cut -f1))"
    # 世代ローテーション: 新しい keep 件を残し、古いものを削除。
    # shellcheck disable=SC2012
    ls -1t "${backup_dir}"/state_*.db 2>/dev/null | tail -n +$((keep + 1)) | while IFS= read -r old; do
      rm -f "$old" && log "古いバックアップを削除: $(basename "$old")"
    done
  else
    log "WARNING: state.db バックアップ失敗 (パイプラインは継続)"
  fi
}

backup_state_db

run_step "collect" "$UV" run python -m karyu_tech_news collect --post
run_step "draft"   "$UV" run python -m karyu_tech_news draft --variant A --post
DRAFT_RC=$?
if [ "$DRAFT_RC" -ne 0 ]; then
  log "produce スキップ (draft rc=${DRAFT_RC} — 当日台本が無いまま前回台本を再配信しない)"
  if [ "$DRAFT_RC" -eq 3 ]; then  # main.py の EXIT_NO_DRAFT (Issue #114)
    notify_failure "draft" "$DRAFT_RC" "$LOG" "ℹ️ 華流テック通信: 取り上げる候補がないため、本日の配信はありません (log: ${LOG})"
  else
    notify_failure "draft" "$DRAFT_RC" "$LOG"
  fi
  PRODUCE_RC="$DRAFT_RC"
  FINAL_RC="$DRAFT_RC"
else
  # T55 (Issue #49): produce 前の資源プリフライト。閾値超過なら produce を実行せずスキップする
  # (音声ゼロを success 扱いしない既存方針を維持: rc は非 0 で終了する)。
  if resources_ok; then
    run_step "produce" "$UV" run python -m karyu_tech_news produce --engine "$TTS_ENGINE" --post
    PRODUCE_RC=$?
  else
    PRODUCE_RC=97  # 資源不足スキップの専用 rc (実 produce 失敗と区別するための sentinel)
  fi
  FINAL_RC=0
  if [ "$PRODUCE_RC" -ne 0 ]; then
    if [ "$PRODUCE_RC" -eq 97 ]; then
      notify_failure "資源不足のため produce をスキップ (swap=${RESOURCE_SWAP_USED_MB}M, load=${RESOURCE_LOAD_1MIN})" "$PRODUCE_RC" "$LOG" "$(build_resource_guard_message "$LOG")"
    else
      notify_failure "produce" "$PRODUCE_RC" "$LOG"
    fi
    FINAL_RC="$PRODUCE_RC"
  fi
fi

# --- Sprint 3 (T41): YouTube 限定公開配信 (オプトイン。既定 off) ---
# 恒久運用の判断は人間ゲート (PROJECT_STATE「人間判断待ち」) のため、
# PUBLISH_YOUTUBE=1 を明示した環境でのみ実行する。公開 (public) 化は含まない
# (人間が朝確認後に `karyu approve`)。
if [ "${PUBLISH_YOUTUBE:-0}" = "1" ]; then
  if [ "$PRODUCE_RC" -eq 0 ]; then
    run_step "publish" "$UV" run python -m karyu_tech_news publish --post
    PUBLISH_RC=$?
    if [ "$PUBLISH_RC" -ne 0 ]; then
      notify_failure "publish" "$PUBLISH_RC" "$LOG"
      if [ "$FINAL_RC" -eq 0 ]; then
        FINAL_RC="$PUBLISH_RC"
      fi
    fi
  else
    log "publish スキップ (produce rc=${PRODUCE_RC} — 当日音声が無いまま古い音声を配信しない)"
  fi
else
  log "publish スキップ (PUBLISH_YOUTUBE 未設定。動画配信を有効にするにはランナーで PUBLISH_YOUTUBE=1)"
fi

# --- 本ジョブが起動したサーバのみ停止 (外部起動分は温存) ---
if [ "$STARTED_SERVER" = "1" ] && [ -f "$PIDFILE" ]; then
  PID="$(cat "$PIDFILE")"
  # PID 再利用 (TOCTOU) を避け、対象が確かに irodori サーバの場合のみ kill する
  if [ -n "$PID" ] && ps -p "$PID" -o command= 2>/dev/null | grep -q "irodori_openai_tts"; then
    kill "$PID" 2>/dev/null && log "Irodori サーバ停止 (PID ${PID}, 本ジョブ起動分)"
  else
    log "PID ${PID} は irodori プロセスでない/不在 — kill をスキップ (PID 再利用ガード)"
  fi
  rm -f "$PIDFILE"

  # T98 (Issue #98): Windows では上の kill は $! (= MSYS 上の uv.exe PID) しか殺せない。
  # 実サーバ (孫プロセス, ポート listen) が孤児として残ることがあるため、ポートの実
  # listener を確認し、まだ残っていれば個別に taskkill する (§ irodori_port_from_health_url
  # 定義部のコメント参照)。POSIX は $! が実サーバそのものなので対象外 (従来挙動で十分)。
  if [ "$IS_WINDOWS" = "1" ]; then
    IRODORI_PORT="$(irodori_port_from_health_url)"
    if [ -z "$IRODORI_PORT" ]; then
      log "WARNING: HEALTH_URL (${HEALTH_URL}) からポート番号を特定できず、残存プロセス確認をスキップします"
    else
      PORT_FREED=0
      for _ in $(seq 1 5); do
        [ -z "$(find_listening_pid_windows "$IRODORI_PORT")" ] && { PORT_FREED=1; break; }
        sleep 1
      done
      if [ "$PORT_FREED" = "1" ]; then
        log "ポート ${IRODORI_PORT} 解放確認"
      else
        log "WARNING: サーバ停止後もポート ${IRODORI_PORT} が LISTEN のまま"
        stop_orphaned_windows_server "$IRODORI_PORT"
        if [ -z "$(find_listening_pid_windows "$IRODORI_PORT")" ]; then
          log "ポート ${IRODORI_PORT} 解放確認 (追加停止後)"
        else
          log "WARNING: 追加停止後もポート ${IRODORI_PORT} が LISTEN のまま (fail-open, 人間の確認が必要)"
        fi
      fi
    fi
  fi
fi

log "=== 日次パイプライン終了 (rc=${FINAL_RC}, log: ${LOG}) ==="
exit "$FINAL_RC"
