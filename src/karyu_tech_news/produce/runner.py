"""produce コマンド本体 (保存済み台本 → 完パケ mp3)。

main.py の `produce` Typer コマンドから呼ばれる (Issue #103 PR1: 純粋な切り出し)。
import は従来どおり関数内 (テストが patch する解決先を維持するため)。
"""
from __future__ import annotations

from pathlib import Path

import typer

MIN_LUFS_REQUIRED_DURATION_SEC = 5.0
MAX_TTS_SILENCE_SEC = 3.0
MAX_TRUE_PEAK_DBTP = -1.0

# 欠落文許容閾値 (Issue #98 フォローアップ3): 2026-08-05 の produce で ASR ゲートが
# リトライ上限まで解消できなかった1文を skip した結果、従来の fail-fast (欠落文が
# 1件でもあれば mp3 生成を中止) によりエピソード全体が中止され、その日の配信がゼロ
# になった (Issue #98 原因2)。番組継続性の観点では「欠落1文で全断」より「ほぼ全文
# (35/36 等) を警告付きで配信」が優るため、欠落が僅少かつ総文数が十分な場合に限り
# 警告付きで配信続行する。総文数が少ない番組は欠落1文でも比率影響が大きいため
# MIN_TOTAL_FOR_TOLERANCE 未満は従来どおり中止する。環境変数上書きは行わない (YAGNI)。
MAX_MISSING_SENTENCES = 1
MIN_TOTAL_FOR_TOLERANCE = 20
MISSING_PREVIEW_MAX_CHARS = 30


def _sanitize_missing_preview(text: str, max_chars: int = MISSING_PREVIEW_MAX_CHARS) -> str:
    """欠落文プレビュー用に改行・連続空白を1行へ畳み、max_chars で切り詰める.

    生の台本文をそのまま Discord 通知やログへ出すと、改行を使った視覚的な偽装や
    メンション文字列の紛れ込みで表示が乱れる恐れがある (terra レビュー指摘)。ここは
    あくまで表示整形であり、実際のメンション無効化は deliver/discord.py 側の
    allowed_mentions で行う。切り詰めた場合のみ末尾に "…" を付ける。
    """
    flattened = " ".join(text.split())
    if len(flattened) > max_chars:
        return f"{flattened[:max_chars]}…"
    return flattened


def run_produce(
    ctx: typer.Context,
    db_path: Path,
    draft_id: int | None,
    engine_name: str | None,
    persona_file: Path,
    show_format_file: Path,
    bgm_dir: Path,
    out_dir: Path,
    post: bool,
    dry_run: bool,
) -> None:
    """`produce` コマンドの本体 (main.py の produce から委譲される)."""
    import math
    from datetime import UTC, datetime

    import yaml
    from sqlalchemy.orm import Session

    from karyu_tech_news.deliver.discord import post_audio
    from karyu_tech_news.llm.asr_judge import DEFAULT_ASR_JUDGE_PROFILE, build_llm_asr_judge
    from karyu_tech_news.mix.master import MasteringError, master_to_mp3
    from karyu_tech_news.mix.mixer import find_bgm, mix_bgm
    from karyu_tech_news.mix.transitions import concat_with_transitions
    from karyu_tech_news.script.ruby import load_auto_readings
    from karyu_tech_news.script.structure import Segment, StructuredScript
    from karyu_tech_news.store.repo import (
        create_db_engine,
        get_latest_episode_draft,
        insert_audio_version,
    )
    from karyu_tech_news.store.repo import init_db as init_database
    from karyu_tech_news.store.schema import EpisodeDraft
    from karyu_tech_news.tts.annotate import load_emoji_annotation
    from karyu_tech_news.tts.asr_gate import AsrUnavailableError, build_asr_backend
    from karyu_tech_news.tts.coverage import analyze_coverage, format_coverage_summary
    from karyu_tech_news.tts.engine import TTSError, select_engine
    from karyu_tech_news.tts.normalize import load_reading_dict, split_markdown_topics
    from karyu_tech_news.tts.quality import analyze_wav_signal
    from karyu_tech_news.tts.synthesize import synthesize_script

    settings = ctx.obj

    # config/hal_persona.yaml の `tts` ブロックから primary_engine と reading_dict を読む。
    # (構造は `tts: {primary_engine, reading_dict}`。Codex 指摘で `voice` 誤読を修正)
    eng_name = engine_name
    reading_path = Path("config/reading_dict.yaml")
    auto_reading_path = Path("data/reading_dict.auto.yaml")  # T56, Issue #52
    caption: str | None = None  # VoiceDesign 話法キャプション (T34, 対応エンジンのみ使用)
    asr_gate_enabled = False  # ASR 品質ゲート (T58, Issue #54)。既定 false
    asr_judge_profile_label = DEFAULT_ASR_JUDGE_PROFILE  # 曖昧域 LLM 判定のプロファイル既定 (T66, Issue #76)
    min_sentence_chars = 0  # 短文マージ (T67, Issue #89)。既定 0 = 無効 (v3 挙動を完全維持)
    if persona_file.exists():
        try:
            persona = yaml.safe_load(persona_file.read_text(encoding="utf-8")) or {}
            tts_cfg = persona.get("tts") or {}
            eng_name = eng_name or tts_cfg.get("primary_engine")
            if tts_cfg.get("reading_dict"):
                reading_path = Path(tts_cfg["reading_dict"])
            if tts_cfg.get("auto_reading_dict"):
                auto_reading_path = Path(tts_cfg["auto_reading_dict"])
            caption = tts_cfg.get("caption") or None
            asr_gate_enabled = bool(tts_cfg.get("asr_gate", False))
            asr_judge_profile_label = str(
                tts_cfg.get("asr_judge_profile") or asr_judge_profile_label
            )
            min_sentence_chars = int(tts_cfg.get("min_sentence_chars") or 0)
        except Exception as exc:  # noqa: BLE001
            typer.secho(
                f"WARN: persona 読み込み失敗 (既定で続行): {type(exc).__name__}",
                fg=typer.colors.YELLOW,
                err=True,
            )
    eng_name = eng_name or "kokoro"

    db_engine = create_db_engine(db_path)
    init_database(db_engine)
    now = datetime.now(UTC)
    with Session(db_engine) as session:
        draft = (
            session.get(EpisodeDraft, draft_id)
            if draft_id is not None
            else get_latest_episode_draft(session)
        )
        if draft is None:
            typer.secho(
                "ERROR: 対象の episode_draft がありません (先に draft を実行)",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)

        # ORM 属性 (plain Column) を plain 値へ変換してから下流に渡す (mypy strict 境界)
        draft_pk = int(draft.id)
        variant = str(draft.variant)
        markdown = str(draft.markdown)
        title = str(draft.title)

        # 保存済み markdown をトピック境界 (`## ` 見出し) で複数 segment に構造化する
        # (T62, Issue #65)。JudgedTopic は非永続のため markdown 再パースに頼るが、
        # 見出し無しの旧形式は split_markdown_topics が単一パートで返し従来と等価。
        # 見出し (中国語原文タイトル) と生成メタは発話しない (要件 §9.6・editorial §1/§10、
        # 各パートへ strip_markdown_structure 適用済み)。文分割は synthesize 側。
        segments = [
            Segment(kind="topic", text=text, tone="neutral", bgm="neutral")
            for text in split_markdown_topics(markdown)
        ]
        # 読み辞書の二層マージ (T56, Issue #52): auto は writer LLM のインラインルビ由来の
        # 自動蓄積、manual は人間が確認済みの読み。競合時は manual を常に優先する。
        manual_reading_dict = load_reading_dict(reading_path) if reading_path.exists() else {}
        auto_reading_dict = load_auto_readings(auto_reading_path)
        reading_dict = {**auto_reading_dict, **manual_reading_dict}
        # 読み辞書カバレッジ観測 (T46): TTS 合成前の情報出力のみ。既存の成功条件・
        # fail-fast 挙動には影響しない (失敗しても合成は続行する, 観測は fail-open)。
        try:
            # 全セグメントを結合して観測する (T62 で multi-segment 化済み。先頭だけに
            # 縮退しないよう全 segment のテキストを結合する)。
            coverage_text = "\n".join(seg.text for seg in segments)
            coverage = analyze_coverage(coverage_text, reading_dict)
            typer.echo(format_coverage_summary(coverage))
        except Exception as exc:  # noqa: BLE001
            typer.secho(
                f"WARN: 読み辞書カバレッジ観測に失敗 (続行): {type(exc).__name__}",
                fg=typer.colors.YELLOW,
                err=True,
            )
        # tone 別絵文字スタイル (T27/T33+): エンジンが対応する場合のみ synthesize 内で文単位適用
        emoji_mapping = load_emoji_annotation(persona_file) if persona_file.exists() else None
        try:
            tts = select_engine(eng_name)
        except TTSError as exc:
            typer.secho(f"ERROR: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        # ASR 品質ゲート (T58, Issue #54): 明示的に有効化した場合のみ構築する。
        # backend の構築自体は常に安全 (リモート接続も whisper 実体は transcribe 時に遅延
        # ロードするため)。未導入で有効化された場合は synthesize_script 内から
        # AsrUnavailableError が伝播し、ここで fail-fast する (黙って無効化しない)。
        asr_backend = build_asr_backend() if asr_gate_enabled else None
        # ASR 曖昧域 LLM 判定 (T66, Issue #76): asr_gate 有効時のみ構築を試みる。
        # プロファイル未解決・API キー未設定・LLM 不通は build_llm_asr_judge 内で
        # fail-open 済み (None を返す) — ここでは例外を送出しない。None の場合、
        # verify_sentence は曖昧域を従来の機械判定 (長さ比のみ) にフォールバックする。
        asr_judge = build_llm_asr_judge(asr_judge_profile_label) if asr_gate_enabled else None

        # segment ごとに synthesize_script を個別呼び出しする (T62, Issue #65)。
        # per-sentence QA・ASR ゲートは各呼び出し内で従来どおり働き、attempted/
        # synthesized/skipped/asr_retried/asr_failed は全 segment 合算で従来の
        # fail-fast 判定を維持する。segment wav は SFX 挿入 (concat_with_transitions)
        # のためリストで保持する。
        segment_wavs: list[bytes] = []
        attempted_sentences = 0
        synthesized_sentences = 0
        skipped_sentences = 0
        asr_retried_sentences = 0
        skipped_sentence_texts: list[str] = []
        try:
            for seg in segments:
                seg_script = StructuredScript(variant=variant, generated_at=now, segments=[seg])
                seg_synth = synthesize_script(
                    seg_script,
                    tts,
                    reading_dict,
                    emoji_mapping=emoji_mapping,
                    caption=caption,
                    min_sentence_chars=min_sentence_chars,
                    asr_backend=asr_backend,
                    asr_judge=asr_judge,
                )
                segment_wavs.append(seg_synth.audio)
                attempted_sentences += seg_synth.attempted_sentences
                synthesized_sentences += seg_synth.synthesized_sentences
                skipped_sentences += seg_synth.skipped_sentences
                asr_retried_sentences += seg_synth.asr_retried_sentences
                skipped_sentence_texts.extend(seg_synth.skipped_sentence_texts)
        except AsrUnavailableError as exc:
            typer.secho(
                f"ERROR: ASR ゲートが有効ですが ASR が利用できません: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1) from exc
        if asr_retried_sentences:
            typer.echo(f"ASR ゲート: {asr_retried_sentences} 文をリトライで復旧")
        # 欠落文許容判定 (Issue #98 フォローアップ3): 欠落が僅少 (<= MAX_MISSING_SENTENCES)
        # かつ総文数が十分 (>= MIN_TOTAL_FOR_TOLERANCE) なときだけ警告付きで続行し、
        # それ以外は従来どおりメッセージ・exit code を維持したまま中止する。
        # skipped_sentences には ASR 不一致以外 (TTS 例外・不正/無音 wav・低有音率・
        # concat 段階での dropped_chunks) も含まれるため、原因を「ASR ゲート」と決め
        # 打ちせず「TTS 品質ゲート」と原因非依存に表現する (terra レビュー指摘)。
        missing_sentence_notice: str | None = None
        if skipped_sentences:
            if (
                skipped_sentences <= MAX_MISSING_SENTENCES
                and attempted_sentences >= MIN_TOTAL_FOR_TOLERANCE
            ):
                preview = (
                    _sanitize_missing_preview(skipped_sentence_texts[0])
                    if skipped_sentence_texts
                    else "(結合段階での除外)"
                )
                typer.secho(
                    "WARNING: TTS 合成で欠落文があります "
                    f"{skipped_sentences}/{attempted_sentences} 文 "
                    f"。許容閾値内 (<= {MAX_MISSING_SENTENCES} 文 かつ総文数 >= "
                    f"{MIN_TOTAL_FOR_TOLERANCE}) のため配信を続行します "
                    f"(欠落: {preview})。",
                    fg=typer.colors.YELLOW,
                    err=True,
                )
                missing_sentence_notice = (
                    f"⚠️ TTS 品質ゲートで {skipped_sentences} 文を除外して配信 "
                    f"(欠落: {preview})"
                )
            else:
                typer.secho(
                    "ERROR: TTS 合成で欠落文があります "
                    f"{skipped_sentences}/{attempted_sentences} 文 "
                    "。不完全な mp3 の生成を中止します。",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=1)
        if synthesized_sentences == 0:
            typer.secho(
                "ERROR: TTS 合成成功文が 0 件です。無音 mp3 の生成を中止します。",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)

        # sfx.enabled (show_format.yaml, T62) が true のときだけ transition/opening/ending
        # の実パスを渡す。既定 (enabled: false) では全て None のままとなり、
        # concat_with_transitions は SFX なしの単純連結に縮退する (挙動不変)。各ファイルは
        # 個別に fail-open (欠落したものだけスキップ)。ファイル欠落・YAML 破損は fail-open で
        # SFX なし続行 (persona 読み込みと同じ流儀)。
        transition_path: Path | None = None
        opening_path: Path | None = None
        ending_path: Path | None = None
        if show_format_file.exists():
            try:
                show_format_cfg = (
                    yaml.safe_load(show_format_file.read_text(encoding="utf-8")) or {}
                )
                sfx_cfg = show_format_cfg.get("sfx") or {}
                if bool(sfx_cfg.get("enabled", False)):

                    def _resolve_sfx_path(key: str) -> Path | None:
                        value = sfx_cfg.get(key)
                        if not value:
                            return None
                        candidate = Path(str(value))
                        return candidate if candidate.exists() else None

                    transition_path = _resolve_sfx_path("transition")
                    opening_path = _resolve_sfx_path("opening")
                    ending_path = _resolve_sfx_path("ending")
            except Exception as exc:  # noqa: BLE001
                typer.secho(
                    f"WARN: show_format 読み込み失敗 (SFX なしで続行): {type(exc).__name__}",
                    fg=typer.colors.YELLOW,
                    err=True,
                )
        combined_audio = concat_with_transitions(
            segment_wavs,
            transition_path=transition_path,
            opening_path=opening_path,
            ending_path=ending_path,
        )

        signal = analyze_wav_signal(combined_audio)
        if not signal.has_pcm_signal:
            typer.secho(
                "ERROR: TTS 合成結果が無音です。mp3 配信を中止します。",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)
        if signal.max_silence_sec >= MAX_TTS_SILENCE_SEC - 1e-6:
            typer.secho(
                "ERROR: TTS 音声に "
                f"{MAX_TTS_SILENCE_SEC:.1f} 秒以上の無音区間があります "
                f"(max={signal.max_silence_sec:.1f}s)。mp3 配信を中止します。",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)
        mixed = mix_bgm(combined_audio, bgm_path=find_bgm(bgm_dir))

        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        out_path = out_dir / f"episode_{draft_pk}_{stamp}.mp3"
        try:
            result = master_to_mp3(mixed, out_path)
        except MasteringError as exc:
            typer.secho(f"ERROR: マスタリング失敗: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        lufs = result.measured_lufs if math.isfinite(result.measured_lufs) else None
        if lufs is None and result.duration_sec >= MIN_LUFS_REQUIRED_DURATION_SEC:
            out_path.unlink(missing_ok=True)
            typer.secho(
                "ERROR: 実運用尺の音声で LUFS を測定できません。mp3 配信を中止します。",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)
        true_peak = result.true_peak_dbtp if math.isfinite(result.true_peak_dbtp) else None
        if result.duration_sec >= MIN_LUFS_REQUIRED_DURATION_SEC:
            if true_peak is None:
                out_path.unlink(missing_ok=True)
                typer.secho(
                    "ERROR: 実運用尺の音声で true peak を測定できません。mp3 配信を中止します。",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=1)
            if true_peak > MAX_TRUE_PEAK_DBTP:
                out_path.unlink(missing_ok=True)
                typer.secho(
                    "ERROR: mp3 の true peak が高すぎます "
                    f"({true_peak:.1f} dBTP > {MAX_TRUE_PEAK_DBTP:.1f} dBTP)。"
                    "mp3 配信を中止します。",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=1)
        lufs_str = f"{lufs:.1f} LUFS" if lufs is not None else "測定不能"
        tp_str = f"{true_peak:.1f} dBTP" if true_peak is not None else "TP測定不能"
        typer.echo(
            f"完パケ: {out_path} ({result.duration_sec:.1f}s, "
            f"{result.bitrate}/{result.sample_rate}Hz, {lufs_str}, tp={tp_str}, "
            f"max_silence={signal.max_silence_sec:.1f}s) engine={tts.name()}"
        )
        if dry_run:
            typer.echo("[DRY RUN] DB 記録・Discord 投稿はスキップ")
            return

        insert_audio_version(
            session,
            draft_pk,
            engine=tts.name(),
            duration_sec=result.duration_sec,
            lufs=lufs,
            bitrate=result.bitrate,
            sample_rate=result.sample_rate,
            path=str(out_path),
            now=now,
        )
        session.commit()
        if post:
            content = f"🎙️ {title}"
            if missing_sentence_notice:
                content = f"{content}\n{missing_sentence_notice}"
            ok = post_audio(settings.discord_webhook_url, out_path, content=content)
            typer.echo("Discord 投稿: " + ("成功" if ok else "失敗 (fail-open)"))
