"""notam-discord-notifier の単体・結合テストスイート。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from notam_notifier.cli import run_check_once, switch_airfield
from notam_notifier.config import AppConfig, load_config
from notam_notifier.diff import detect_diff
from notam_notifier.fetcher import MockFileFetcher, parse_notam_payload, parse_raw_icao_notam
from notam_notifier.formatter import (
    build_discord_payloads,
    format_notam_time,
    format_schedule_ja,
    translate_notam_body_ja,
)
from notam_notifier.models import DiffItem, DiffResult, NotamRecord
from notam_notifier.notifier import DiscordNotifier
from notam_notifier.state import StateStore


class RecordingNotifier(DiscordNotifier):
    """テスト用に送信ペイロードを記録するモックNotifier。"""

    def __init__(self) -> None:
        super().__init__(webhook_url="https://example.invalid/webhook", dry_run=False)
        self.sent_batches: list[list[dict]] = []

    def send_payloads(self, payloads: list[dict]) -> int:
        if not payloads:
            return 0
        self.sent_batches.append(payloads)
        return len(payloads)


class TestNotamParserAndFormatter(unittest.TestCase):
    def test_parse_raw_icao_notam_extracts_all_items(self) -> None:
        raw = (
            "A1234/26 NOTAMN\n"
            "Q) RJJJ/QMRLC/IV/NBO/A/000/999/3611N14025E005\n"
            "A) RJAH B) 2611300000 C) 2612020800 EST\n"
            "D) 0000-0800\n"
            "E) RWY 03L/21R CLSD DUE TO MAINT"
        )
        rec = parse_raw_icao_notam(raw, source="unit_test")
        self.assertEqual(rec.notam_id, "A1234/26")
        self.assertEqual(rec.icao, "RJAH")
        self.assertEqual(rec.valid_from, "2026-11-30T00:00:00Z")
        self.assertEqual(rec.valid_to, "2026-12-02T08:00:00Z")
        self.assertTrue(rec.valid_to_est)
        self.assertFalse(rec.is_permanent)
        self.assertEqual(rec.schedule, "0000-0800")
        self.assertEqual(rec.q_code, "QMRLC")
        self.assertEqual(rec.body, "RWY 03L/21R CLSD DUE TO MAINT")

    def test_parse_faa_geojson_payload(self) -> None:
        payload = {
            "totalPages": 1,
            "items": [
                {
                    "properties": {
                        "coreNOTAMData": {
                            "notam": {
                                "number": "A9999/26",
                                "icaoLocation": "RJAH",
                                "effectiveStart": "2026-11-30T01:00:00Z",
                                "effectiveEnd": "PERM",
                                "text": "ILS RWY 21R U/S",
                                "type": "N",
                            },
                            "notamTranslation": [
                                {"formattedText": "A9999/26 NOTAMN A) RJAH B) 2611300100 C) PERM E) ILS RWY 21R U/S"}
                            ],
                        }
                    }
                }
            ],
        }
        records = parse_notam_payload(payload, icao="RJAH", source="faa_api")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].notam_id, "A9999/26")
        self.assertTrue(records[0].is_permanent)
        self.assertEqual(records[0].body, "ILS RWY 21R U/S")

    def test_japanese_time_and_body_translation(self) -> None:
        jst_str = format_notam_time("2026-11-30T00:00:00Z", tz_name="Asia/Tokyo")
        self.assertIn("2026/11/30 09:00 JST", jst_str)
        self.assertIn("11/30 00:00 UTC", jst_str)

        perm_str = format_notam_time("PERM", is_permanent=True)
        self.assertEqual(perm_str, "恒久（PERM）")

        sched_str = format_schedule_ja("MON-FRI 2300-0800")
        self.assertIn("月-金", sched_str)
        self.assertIn("翌08:00〜17:00 JST", sched_str)

        ja_body = translate_notam_body_ja("RWY 03L/21R CLSD DUE TO MAINT")
        self.assertIn("滑走路", ja_body)
        self.assertIn("閉鎖", ja_body)
        self.assertIn("整備・工事", ja_body)

        ja_exer = translate_notam_body_ja("MIL EXER ACT WITHIN 20NM OF RJAH. CAUTION ADVISED FOR ALL ACFT.")
        self.assertIn("半径20海里以内", ja_exer)
        self.assertIn("全航空機", ja_exer)

    def test_discord_payload_chunking_over_10_embeds(self) -> None:
        items = [
            DiffItem(
                change_type="new",
                notam=NotamRecord(
                    notam_id=f"A{1000 + i}/26",
                    icao="RJAH",
                    raw_text=f"A{1000 + i}/26 NOTAMN E) RWY CLSD",
                    body="RWY CLSD",
                ),
            )
            for i in range(12)
        ]
        diff = DiffResult(icao="RJAH", items=items, total_fetched=12)
        payloads = build_discord_payloads(diff, airfield_display_name="百里基地（茨城空港）（RJAH）")
        self.assertEqual(len(payloads), 2)
        self.assertEqual(len(payloads[0]["embeds"]), 10)
        self.assertEqual(len(payloads[1]["embeds"]), 2)


class TestDiffAndWorkflow(unittest.TestCase):
    def test_baseline_silent_then_diff_then_silent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            state_store = StateStore(tmp / "state.json")
            config = AppConfig(icao="RJAH", source="mock", state_file=str(tmp / "state.json"))
            notifier = RecordingNotifier()

            initial_fetcher = MockFileFetcher(PROJECT_ROOT / "samples" / "rjah_initial.json")
            updated_fetcher = MockFileFetcher(PROJECT_ROOT / "samples" / "rjah_updated.json")

            # 1回目: 初回ベースライン保存のみ（通知スキップ）
            outcome1 = run_check_once(config, state_store, initial_fetcher, notifier)
            self.assertEqual(outcome1.icao, "RJAH")
            self.assertTrue(outcome1.diff.is_baseline_only)
            self.assertEqual(outcome1.sent_messages, 0)
            self.assertEqual(len(notifier.sent_batches), 0)

            # 2回目: 同一データ -> 差分0件で完全サイレント
            outcome2 = run_check_once(config, state_store, initial_fetcher, notifier)
            self.assertFalse(outcome2.diff.has_changes)
            self.assertEqual(outcome2.skipped_notification_reason, "no_changes")
            self.assertEqual(len(notifier.sent_batches), 0)

            # 3回目: 更新あり（A1001/26 期間+内容更新, A1003/26 新規, A1002/26 変更なし）
            outcome3 = run_check_once(config, state_store, updated_fetcher, notifier)
            self.assertTrue(outcome3.diff.has_changes)
            self.assertEqual(len(outcome3.diff.items), 2)
            by_id = {item.notam.notam_id: item for item in outcome3.diff.items}
            self.assertEqual(by_id["A1001/26"].change_type, "updated")
            self.assertEqual(set(by_id["A1001/26"].changed_areas), {"period", "body"})
            self.assertEqual(by_id["A1003/26"].change_type, "new")
            self.assertEqual(len(notifier.sent_batches), 1)
            embeds = notifier.sent_batches[0][0]["embeds"]
            self.assertEqual(len(embeds), 2)
            titles = [e["title"] for e in embeds]
            self.assertTrue(any("【更新】" in t and "A1001/26" in t for t in titles))
            self.assertTrue(any("【新規】" in t and "A1003/26" in t for t in titles))

    def test_switch_airfield_baseline_only_and_notify_option(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            state_store = StateStore(tmp / "state.json")
            config = AppConfig(
                icao="RJAH",
                source="mock",
                mock_file=str(PROJECT_ROOT / "samples" / "{icao}_initial.json"),
                state_file=str(tmp / "state.json"),
                baseline_on_switch=True,
            )
            fetcher = MockFileFetcher(config.mock_file)
            notifier = RecordingNotifier()

            # RJAH ベースライン取得
            run_check_once(config, state_store, fetcher, notifier)
            self.assertEqual(len(notifier.sent_batches), 0)

            # RJNH へ切り替え（デフォルト: ベースラインのみ保存で通知スキップ）
            outcome_switch = switch_airfield(
                new_icao="RJNH",
                config=config,
                state_store=state_store,
                fetcher=fetcher,
                notifier=notifier,
                fetch_baseline=True,
                notify=False,
            )
            assert outcome_switch is not None
            self.assertEqual(outcome_switch.icao, "RJNH")
            self.assertTrue(outcome_switch.diff.is_baseline_only)
            self.assertEqual(len(notifier.sent_batches), 0)

            # config.json 編集による RJAH への再切替 + notify_on_switch=True 指定時
            outcome_back = run_check_once(
                config,
                state_store,
                fetcher,
                notifier,
                cli_icao="RJAH",
                notify_on_switch=True,
            )
            self.assertEqual(outcome_back.icao, "RJAH")
            self.assertFalse(outcome_back.diff.is_baseline_only)
            # 以前保存していた RJAH と同じ内容なので差分0件になる
            self.assertFalse(outcome_back.diff.has_changes)

    def test_config_json_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(
                json.dumps({"icao": "rjng", "interval_seconds": 1800, "baseline_on_switch": False}),
                encoding="utf-8",
            )
            cfg = load_config(config_path=cfg_path, dotenv_path=None)
            self.assertEqual(cfg.icao, "RJNG")
            self.assertEqual(cfg.interval_seconds, 1800)
            self.assertFalse(cfg.baseline_on_switch)
            self.assertIn("岐阜基地", cfg.get_airfield_display_name("RJNG"))

    def test_detect_diff_empty_when_baseline_only(self) -> None:
        rec = NotamRecord(notam_id="A0001/26", icao="RJAH", raw_text="test", body="RWY CLSD")
        diff = detect_diff("RJAH", [rec], {}, baseline_only=True)
        self.assertTrue(diff.is_baseline_only)
        self.assertFalse(diff.has_changes)

    def test_discord_notifier_sends_http_post(self) -> None:
        class _DummyResp:
            status = 204
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        notifier = DiscordNotifier(webhook_url="https://discord.com/api/webhooks/123/abc")
        with patch("urllib.request.urlopen", return_value=_DummyResp()) as mock_open:
            sent = notifier.send_payloads([{"content": "test", "embeds": []}])
        self.assertEqual(sent, 1)
        mock_open.assert_called_once()


if __name__ == "__main__":
    unittest.main()
