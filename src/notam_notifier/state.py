"""JSON状態管理モジュール（現在の監視空港・スナップショットの永続化）。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import NotamRecord

SCHEMA_VERSION = 1


def utc_now_iso() -> str:
    """現在時刻のUTC ISO-8601文字列を返す。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(slots=True)
class AirfieldSnapshot:
    """特定の飛行場における前回取得時のスナップショット。"""

    last_checked_at: str | None = None
    notams: dict[str, dict[str, Any]] = field(default_factory=dict)

    def get_notam_records(self) -> dict[str, NotamRecord]:
        """保存済み辞書を NotamRecord のマップへ変換する。"""
        return {
            notam_id: NotamRecord.from_dict(payload)
            for notam_id, payload in self.notams.items()
        }

    def set_notam_records(self, records: list[NotamRecord], checked_at: str | None = None) -> None:
        """最新の取得結果でスナップショットを更新する。"""
        self.last_checked_at = checked_at or utc_now_iso()
        self.notams = {rec.notam_id: rec.to_dict() for rec in records}


@dataclass(slots=True)
class AppState:
    """state.json 全体の状態表現。"""

    schema_version: int = SCHEMA_VERSION
    current_icao: str | None = None
    last_checked_icao: str | None = None
    last_config_icao: str | None = None
    updated_at: str | None = None
    airfields: dict[str, AirfieldSnapshot] = field(default_factory=dict)

    def get_snapshot(self, icao: str) -> AirfieldSnapshot | None:
        """指定ICAOのスナップショットが存在すれば返す。"""
        return self.airfields.get(icao.upper().strip())

    def has_baseline(self, icao: str) -> bool:
        """指定ICAOの初回ベースラインが保存済みかを返す。"""
        snap = self.get_snapshot(icao)
        return snap is not None and snap.last_checked_at is not None

    def update_snapshot(self, icao: str, records: list[NotamRecord]) -> None:
        """指定ICAOのスナップショットと現在の監視状態を保存用に更新する。"""
        code = icao.upper().strip()
        now = utc_now_iso()
        snap = self.airfields.get(code)
        if snap is None:
            snap = AirfieldSnapshot()
            self.airfields[code] = snap
        snap.set_notam_records(records, checked_at=now)
        self.current_icao = code
        self.last_checked_icao = code
        self.updated_at = now


class StateStore:
    """状態ファイル（JSON）の安全な読み書きを担当するクラス。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> AppState:
        """状態ファイルを読み込む。存在しない場合は空の状態を返す。"""
        if not self.path.is_file():
            return AppState()

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        airfields: dict[str, AirfieldSnapshot] = {}
        raw_airfields = raw.get("airfields", {})
        if isinstance(raw_airfields, dict):
            for icao, snap_raw in raw_airfields.items():
                if not isinstance(snap_raw, dict):
                    continue
                airfields[str(icao).upper()] = AirfieldSnapshot(
                    last_checked_at=snap_raw.get("last_checked_at"),
                    notams=dict(snap_raw.get("notams", {})),
                )

        return AppState(
            schema_version=int(raw.get("schema_version", SCHEMA_VERSION)),
            current_icao=raw.get("current_icao"),
            last_checked_icao=raw.get("last_checked_icao"),
            last_config_icao=raw.get("last_config_icao"),
            updated_at=raw.get("updated_at"),
            airfields=airfields,
        )

    def save(self, state: AppState) -> None:
        """一時ファイル経由のアトミック書き込みで状態ファイルを保存する。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": state.schema_version,
            "current_icao": state.current_icao,
            "last_checked_icao": state.last_checked_icao,
            "last_config_icao": state.last_config_icao,
            "updated_at": state.updated_at or utc_now_iso(),
            "airfields": {
                icao: {
                    "last_checked_at": snap.last_checked_at,
                    "notams": snap.notams,
                }
                for icao, snap in state.airfields.items()
            },
        }
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, self.path)
