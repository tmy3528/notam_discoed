"""NOTAM差分検知モジュール（新規・内容/期間変更の抽出）。"""

from __future__ import annotations

from .models import DiffItem, DiffResult, NotamRecord


def deduplicate_records(records: list[NotamRecord]) -> list[NotamRecord]:
    """同一notam_idが重複した場合に後勝ち（または情報量の多い方）で正規化する。"""
    by_id: dict[str, NotamRecord] = {}
    for rec in records:
        existing = by_id.get(rec.notam_id)
        if existing is None or len(rec.raw_text) >= len(existing.raw_text):
            by_id[rec.notam_id] = rec
    return list(by_id.values())


def detect_diff(
    icao: str,
    fetched: list[NotamRecord],
    previous_map: dict[str, NotamRecord],
    baseline_only: bool = False,
    switched_from: str | None = None,
) -> DiffResult:
    """前回スナップショットと今回取得データを比較し、新規・更新のみを抽出する。"""
    unique_fetched = deduplicate_records(fetched)
    if baseline_only:
        return DiffResult(
            icao=icao.upper().strip(),
            items=[],
            total_fetched=len(unique_fetched),
            is_baseline_only=True,
            switched_from=switched_from,
        )

    diff_items: list[DiffItem] = []
    for rec in unique_fetched:
        prev = previous_map.get(rec.notam_id)
        if prev is None:
            diff_items.append(DiffItem(change_type="new", notam=rec))
            continue

        changed_areas: list[str] = []
        if rec.period_signature() != prev.period_signature():
            changed_areas.append("period")
        if rec.body_signature() != prev.body_signature():
            changed_areas.append("body")

        if changed_areas:
            diff_items.append(
                DiffItem(
                    change_type="updated",
                    notam=rec,
                    previous=prev,
                    changed_areas=changed_areas,
                )
            )

    return DiffResult(
        icao=icao.upper().strip(),
        items=diff_items,
        total_fetched=len(unique_fetched),
        is_baseline_only=False,
        switched_from=switched_from,
    )
