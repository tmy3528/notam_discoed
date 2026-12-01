"""CLIエントリーポイントおよび定期実行・空港切り替え制御。"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import AppConfig, load_config
from .diff import detect_diff
from .fetcher import NotamFetcher, build_fetcher, split_icao_codes
from .formatter import build_discord_payloads
from .models import DiffResult
from .notifier import DiscordNotifier
from .state import AppState, StateStore

logger = logging.getLogger("notam_notifier")


@dataclass(slots=True)
class CheckOutcome:
    """1回のチェック実行結果サマリー。"""

    icao: str
    diff: DiffResult
    sent_messages: int
    skipped_notification_reason: str | None = None


def resolve_target_icao(
    config: AppConfig,
    state: AppState,
    cli_icao: str | None = None,
) -> str:
    """CLI引数・config.json変更・state.current_icao の優先度で監視対象空港を決定する。"""
    if cli_icao:
        return cli_icao.upper().strip()

    if state.last_config_icao is not None and config.icao != state.last_config_icao:
        return config.icao

    if state.current_icao:
        return state.current_icao.upper().strip()

    return config.icao


def _run_single_airfield_check(
    target_icao: str,
    config: AppConfig,
    state_store: StateStore,
    fetcher: NotamFetcher,
    notifier: DiscordNotifier,
    force_baseline_only: bool = False,
    notify_on_switch: bool = False,
    digest_mode: bool = False,
    preserve_multi_current: str | None = None,
) -> CheckOutcome:
    """単一ICAOについて NOTAM取得→差分検知→Discord通知→状態保存を実行する。"""
    state = state_store.load()
    previous_icao = state.last_checked_icao
    is_switch = (
        preserve_multi_current is None
        and previous_icao is not None
        and previous_icao != target_icao
    )
    is_uninitialized = not state.has_baseline(target_icao)

    if digest_mode:
        baseline_only = False
    elif force_baseline_only:
        baseline_only = True
    elif notify_on_switch:
        baseline_only = False
    else:
        baseline_only = (is_switch or is_uninitialized) and config.baseline_on_switch

    logger.info("NOTAM取得開始: 対象=%s (source=%s, digest=%s)", target_icao, config.source, digest_mode)
    fetched = fetcher.fetch(target_icao)
    logger.info("取得完了: %s 件=%d", target_icao, len(fetched))

    if digest_mode:
        previous_map = {}
    else:
        snap = state.get_snapshot(target_icao)
        previous_map = snap.get_notam_records() if snap is not None else {}

    diff = detect_diff(
        icao=target_icao,
        fetched=fetched,
        previous_map=previous_map,
        baseline_only=baseline_only,
        switched_from=previous_icao if is_switch else None,
    )

    if not digest_mode:
        state.update_snapshot(target_icao, fetched)
        if preserve_multi_current:
            state.current_icao = preserve_multi_current
        state.last_config_icao = config.icao
        state_store.save(state)

    if diff.is_baseline_only:
        logger.info(
            "ベースライン保存のみ完了（通知スキップ）: %s (%d件をスナップショット保存)",
            target_icao,
            diff.total_fetched,
        )
        return CheckOutcome(
            icao=target_icao,
            diff=diff,
            sent_messages=0,
            skipped_notification_reason="baseline_only",
        )

    if not diff.has_changes:
        logger.info("対象NOTAM 0件のため通知をスキップします: %s", target_icao)
        return CheckOutcome(
            icao=target_icao,
            diff=diff,
            sent_messages=0,
            skipped_notification_reason="no_changes",
        )

    airfield_name = config.get_airfield_display_name(target_icao)
    payloads = build_discord_payloads(
        diff=diff,
        airfield_display_name=airfield_name,
        tz_name=config.timezone,
        digest_mode=digest_mode,
    )
    target_webhook = config.get_webhook_url_for_icao(target_icao)
    sent = notifier.send_payloads(
        payloads,
        webhook_url=target_webhook,
        label=target_icao,
    )
    logger.info(
        "Discord通知完了: %s (件数=%d件, 送信メッセージ=%d件, digest=%s)",
        target_icao,
        len(diff.items),
        sent,
        digest_mode,
    )
    return CheckOutcome(icao=target_icao, diff=diff, sent_messages=sent)


def run_check_once(
    config: AppConfig,
    state_store: StateStore,
    fetcher: NotamFetcher,
    notifier: DiscordNotifier,
    cli_icao: str | None = None,
    force_baseline_only: bool = False,
    notify_on_switch: bool = False,
    digest_mode: bool = False,
) -> CheckOutcome:
    """NOTAM取得→差分検知→Discord通知→状態保存の1サイクルを実行する（複数ICAO対応）。"""
    state = state_store.load()
    raw_target = resolve_target_icao(config=config, state=state, cli_icao=cli_icao)
    codes = split_icao_codes(raw_target)
    if not codes:
        codes = [config.icao.upper().strip()]

    if len(codes) == 1:
        return _run_single_airfield_check(
            target_icao=codes[0],
            config=config,
            state_store=state_store,
            fetcher=fetcher,
            notifier=notifier,
            force_baseline_only=force_baseline_only,
            notify_on_switch=notify_on_switch,
            digest_mode=digest_mode,
        )

    joined_codes = ",".join(codes)
    merged_items = []
    total_fetched = 0
    total_sent = 0
    all_baseline = True

    for code in codes:
        outcome = _run_single_airfield_check(
            target_icao=code,
            config=config,
            state_store=state_store,
            fetcher=fetcher,
            notifier=notifier,
            force_baseline_only=force_baseline_only,
            notify_on_switch=notify_on_switch,
            digest_mode=digest_mode,
            preserve_multi_current=joined_codes,
        )
        merged_items.extend(outcome.diff.items)
        total_fetched += outcome.diff.total_fetched
        total_sent += outcome.sent_messages
        if not outcome.diff.is_baseline_only:
            all_baseline = False

    combined_diff = DiffResult(
        icao=joined_codes,
        items=merged_items,
        total_fetched=total_fetched,
        is_baseline_only=all_baseline,
    )
    skip_reason = None
    if all_baseline:
        skip_reason = "baseline_only"
    elif not combined_diff.has_changes:
        skip_reason = "no_changes"

    return CheckOutcome(
        icao=joined_codes,
        diff=combined_diff,
        sent_messages=total_sent,
        skipped_notification_reason=skip_reason,
    )


def switch_airfield(
    new_icao: str,
    config: AppConfig,
    state_store: StateStore,
    fetcher: NotamFetcher | None = None,
    notifier: DiscordNotifier | None = None,
    fetch_baseline: bool = True,
    notify: bool = False,
) -> CheckOutcome | None:
    """監視対象空港を切り替え、必要に応じてベースライン取得を行う。"""
    codes = split_icao_codes(new_icao)
    code = ",".join(codes) if codes else new_icao.upper().strip()
    state = state_store.load()
    old_icao = state.current_icao or state.last_checked_icao or config.icao
    state.current_icao = code
    state.last_config_icao = config.icao
    state_store.save(state)
    logger.info("監視対象空港を切り替えました: %s -> %s", old_icao, code)

    if not fetch_baseline:
        return None

    if fetcher is None:
        fetcher = build_fetcher(config)
    if notifier is None:
        notifier = DiscordNotifier(webhook_url=config.discord_webhook_url, dry_run=True)

    return run_check_once(
        config=config,
        state_store=state_store,
        fetcher=fetcher,
        notifier=notifier,
        cli_icao=code,
        force_baseline_only=not notify,
        notify_on_switch=notify,
    )


def build_parser() -> argparse.ArgumentParser:
    """CLIパーサーを構築する。"""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config.json", help="設定JSONファイルのパス (既定: config.json)")
    common.add_argument("--state-file", default=None, help="状態JSONファイルのパスを上書き")
    common.add_argument("--source", default=None, choices=["skyinfo", "mock", "notam_tokyo", "faa_api", "http_json"], help="NOTAM取得ソースを上書き")
    common.add_argument("--mock-file", default=None, help="モックJSON/TXTファイルパス（または {icao} テンプレート）を上書き")
    common.add_argument("--webhook-url", default=None, help="Discord Webhook URL を上書き")
    common.add_argument("--dry-run", action="store_true", help="Discordへ実送信せず標準出力へJSON表示する")
    common.add_argument("--verbose", "-v", action="store_true", help="詳細ログを出力する")

    parser = argparse.ArgumentParser(
        prog="notam-notifier",
        description="指定飛行場のNOTAMを定期監視し、新規・更新分のみを日本語化してDiscordへ通知するツール",
    )
    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", parents=[common], help="NOTAMチェックを実行する（既定コマンド）")
    run_parser.add_argument("--icao", default=None, help="監視する飛行場ICAOコード (例: RJAH, RJNH または RJAH,RJNH,RJNG)")
    run_parser.add_argument("--loop", action="store_true", help="指定間隔ごとにループ実行する")
    run_parser.add_argument("--interval", type=int, default=None, help="ループ実行時の待機秒数 (既定: 3600秒)")
    run_parser.add_argument("--baseline-only", action="store_true", help="今回取得分をベースラインとして保存し通知をスキップする")
    run_parser.add_argument("--notify-on-switch", action="store_true", help="初回/空港切替時でも通知をスキップせず送信する")
    run_parser.add_argument("--digest", action="store_true", help="差分ではなく現在有効な全NOTAMをまとめて通知する")

    switch_parser = subparsers.add_parser("switch", parents=[common], help="監視対象空港を切り替える")
    switch_parser.add_argument("icao", help="切り替え先のICAOコード (例: RJNH, RJNG, RJNK)")
    switch_parser.add_argument("--no-fetch", action="store_true", help="即時フェッチせず対象空港の設定保存のみ行う")
    switch_parser.add_argument("--notify", action="store_true", help="切り替え直後の取得分をベースラインスキップせず通知する")

    subparsers.add_parser("status", parents=[common], help="現在の監視対象空港と保存済みスナップショットを表示する")

    return parser


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _apply_common_overrides(config: AppConfig, args: argparse.Namespace) -> AppConfig:
    if getattr(args, "state_file", None):
        config.state_file = args.state_file
    if getattr(args, "source", None):
        config.source = args.source
    if getattr(args, "mock_file", None):
        config.mock_file = args.mock_file
    if getattr(args, "webhook_url", None):
        config.discord_webhook_url = args.webhook_url
    return config


def main(argv: list[str] | None = None) -> int:
    """CLIエントリーポイント。"""
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    known_commands = {"run", "switch", "status"}
    if not raw_argv or (raw_argv[0] not in known_commands and raw_argv[0] not in {"-h", "--help"}):
        raw_argv = ["run", *raw_argv]

    args = parser.parse_args(raw_argv)
    _configure_logging(getattr(args, "verbose", False))

    config = load_config(config_path=args.config)
    config = _apply_common_overrides(config, args)
    state_store = StateStore(config.state_file)

    if args.command == "status":
        state = state_store.load()
        active = resolve_target_icao(config=config, state=state)
        active_labels = [config.get_airfield_display_name(c) for c in split_icao_codes(active)]
        print(f"現在の監視対象: {', '.join(active_labels) if active_labels else active}")
        print(f"取得ソース: {config.source}")
        print(f"状態ファイル: {Path(config.state_file)}")
        print(f"最終更新 (UTC): {state.updated_at or '未実行'}")
        if state.airfields:
            print("保存済みスナップショット:")
            for code, snap in sorted(state.airfields.items()):
                print(f"  - {config.get_airfield_display_name(code)}: {len(snap.notams)}件 (最終チェック: {snap.last_checked_at})")
        else:
            print("保存済みスナップショット: なし")
        return 0

    if args.command == "switch":
        fetcher = None if args.no_fetch else build_fetcher(config)
        notifier = DiscordNotifier(webhook_url=config.discord_webhook_url, dry_run=args.dry_run)
        switch_airfield(
            new_icao=args.icao,
            config=config,
            state_store=state_store,
            fetcher=fetcher,
            notifier=notifier,
            fetch_baseline=not args.no_fetch,
            notify=args.notify,
        )
        return 0

    fetcher = build_fetcher(config)
    notifier = DiscordNotifier(webhook_url=config.discord_webhook_url, dry_run=args.dry_run)
    interval = args.interval if args.interval is not None else config.interval_seconds

    if not args.loop:
        run_check_once(
            config=config,
            state_store=state_store,
            fetcher=fetcher,
            notifier=notifier,
            cli_icao=args.icao,
            force_baseline_only=args.baseline_only,
            notify_on_switch=args.notify_on_switch,
            digest_mode=args.digest,
        )
        return 0

    logger.info("定期監視ループを開始します（間隔: %d秒）", interval)
    try:
        while True:
            try:
                loop_config = _apply_common_overrides(load_config(config_path=args.config), args)
                loop_fetcher = build_fetcher(loop_config)
                loop_notifier = DiscordNotifier(
                    webhook_url=loop_config.discord_webhook_url,
                    dry_run=args.dry_run,
                )
                run_check_once(
                    config=loop_config,
                    state_store=StateStore(loop_config.state_file),
                    fetcher=loop_fetcher,
                    notifier=loop_notifier,
                    cli_icao=args.icao,
                    force_baseline_only=args.baseline_only,
                    notify_on_switch=args.notify_on_switch,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("チェックサイクル中にエラーが発生しました（次回再試行）: %s", exc)
            time.sleep(max(1, interval))
    except KeyboardInterrupt:
        logger.info("停止シグナルを受信したため終了します。")
        return 0