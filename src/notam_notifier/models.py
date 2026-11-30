"""NOTAM通知ツールで使用するデータモデル定義。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Literal


@dataclass(slots=True)
class NotamRecord:
    """正規化された1件のNOTAMデータ。"""

    notam_id: str
    icao: str
    raw_text: str
    body: str
    valid_from: str | None = None
    valid_to: str | None = None
    valid_to_est: bool = False
    is_permanent: bool = False
    schedule: str | None = None
    q_code: str | None = None
    lower_limit: str | None = None
    upper_limit: str | None = None
    notam_type: str | None = None
    source: str = "unknown"

    def period_signature(self) -> str:
        """有効期間・スケジュールに関する比較用文字列を返す。"""
        payload = {
            "valid_from": self.valid_from or "",
            "valid_to": self.valid_to or "",
            "valid_to_est": self.valid_to_est,
            "is_permanent": self.is_permanent,
            "schedule": (self.schedule or "").strip(),
        }
        return json.dumps(payload, sort_keys=True, ensure_ascii=False)

    def body_signature(self) -> str:
        """本文・高度制限などの比較用文字列を返す。"""
        payload = {
            "body": " ".join(self.body.split()),
            "q_code": self.q_code or "",
            "lower_limit": self.lower_limit or "",
            "upper_limit": self.upper_limit or "",
        }
        return json.dumps(payload, sort_keys=True, ensure_ascii=False)

    def content_hash(self) -> str:
        """NOTAMの内容＋期間全体を表すSHA-256ハッシュを返す。"""
        combined = f"{self.period_signature()}|{self.body_signature()}"
        return hashlib.sha256(combined.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        """JSON保存用の辞書へ変換する。"""
        data = asdict(self)
        data["content_hash"] = self.content_hash()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NotamRecord":
        """保存済み辞書からNotamRecordを復元する。"""
        return cls(
            notam_id=str(data["notam_id"]),
            icao=str(data["icao"]).upper(),
            raw_text=str(data.get("raw_text", "")),
            body=str(data.get("body", "")),
            valid_from=data.get("valid_from"),
            valid_to=data.get("valid_to"),
            valid_to_est=bool(data.get("valid_to_est", False)),
            is_permanent=bool(data.get("is_permanent", False)),
            schedule=data.get("schedule"),
            q_code=data.get("q_code"),
            lower_limit=data.get("lower_limit"),
            upper_limit=data.get("upper_limit"),
            notam_type=data.get("notam_type"),
            source=str(data.get("source", "unknown")),
        )


@dataclass(slots=True)
class DiffItem:
    """検知された1件の差分（新規または更新）。"""

    change_type: Literal["new", "updated"]
    notam: NotamRecord
    previous: NotamRecord | None = None
    changed_areas: list[str] = field(default_factory=list)  # 例: ["period", "body"]


@dataclass(slots=True)
class DiffResult:
    """1回のチェック処理の差分結果。"""

    icao: str
    items: list[DiffItem] = field(default_factory=list)
    total_fetched: int = 0
    is_baseline_only: bool = False
    switched_from: str | None = None

    @property
    def has_changes(self) -> bool:
        """通知対象の変更が存在するかどうか。"""
        return len(self.items) > 0
