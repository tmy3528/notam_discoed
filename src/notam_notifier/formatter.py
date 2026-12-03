"""NOTAM情報の日本語整形・時刻変換・Discord Embedビルダー。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import DiffItem, DiffResult

# 複数語の定型表現（先に置換して自然な日本語にする）
PHRASE_TRANSLATIONS: list[tuple[str, str]] = [
    (r"\bAIR DISPLAY\b", "\u5c55\u793a\u98db\u884c(AIR DISPLAY)"),
    (r"\bEXP HOLD\b", "\u5f85\u6a5f\u898b\u8fbc\u307f(EXP HOLD)"),
    (r"\bWX COND\b", "\u6c17\u8c61\u6761\u4ef6"),
    (r"\bAPCH\b", "\u9032\u5165(APCH)"),
    (r"\bCTA\b", "\u7ba1\u5236\u533a(CTA)"),
    (r"\bSKED\b", "\u5b9a\u671f"),
    (r"\bDUE TO\b", "〜のため（理由:"),
    (r"\bWORK IN PROGRESS\b", "作業実施中"),
    (r"\bOUT OF SERVICE\b", "運用停止中"),
    (r"\bNOT AVAILABLE\b", "利用不可"),
    (r"\bNOT AVBL\b", "利用不可"),
    (r"\bGRASS CUTTING\b", "芝刈・草刈作業"),
    (r"\bSNOW REMOVAL\b", "除雪作業"),
    (r"\bBIRD CONCENTRATION\b", "鳥類の密集（バードストライク注意）"),
    (r"\bBIRD ACTIVITY\b", "鳥類の活動（バードストライク注意）"),
    (r"\bMILITARY EXERCISE\b", "自衛隊・軍用訓練"),
    (r"\bMIL EXER\b", "自衛隊・軍用訓練"),
    (r"\bAEROBATIC FLIGHT\b", "曲技飛行"),
    (r"\bPARACHUTE JUMPING\b", "パラシュート降下"),
    (r"\bUNMANNED AIRCRAFT\b", "無人航空機（ドローン）"),
    (r"\bHIGH SPEED\b", "高速飛行"),
    (r"\bLOW LEVEL\b", "低空飛行"),
    (r"\bFIREWORKS\b", "花火打ち上げ"),
    (r"\bCONSTRUCTION WORK\b", "建設・工事作業"),
    (r"\bSURFACE CONTAMINATION\b", "路面状態変化"),
    (r"\bALL ACFT\b", "全航空機"),
    (r"\bPRIOR PERMISSION REQUIRED\b", "事前許可必要(PPR)"),
    (r"\bCAUTION ADVISED FOR\b", "以下に対し注意喚起:"),
    (r"\bWITHIN\s+(\d+(?:\.\d+)?)\s*NM\s+OF\b", r"半径\1海里以内（基準:"),
    (r"\bNOT PROVIDED\b", "提供なし"),
    (r"\bNOT CLEARED\b", "許可不可"),
    (r"\bLOW LVL\b", "低層"),
    (r"\bWS ADVS\b", "ウインドシア情報"),
    (r"\bNOISE ABATEMENT\b", "騒音軽減対策"),
    (r"\bTRANSITIONAL SFC\b", "転移表面"),
    (r"\bINSTRUMENT APCH PROC\b", "計器進入方式"),
    (r"\bFLT PROC\b", "飛行方式"),
]

# 単語レベルの航空英語略語辞書
WORD_TRANSLATIONS: dict[str, str] = {
    "RWY": "滑走路",
    "TWY": "誘導路",
    "APRON": "エプロン",
    "THR": "滑走路末端",
    "CLSD": "閉鎖",
    "CLOSED": "閉鎖",
    "OPEN": "開放",
    "MAINT": "整備・工事",
    "WIP": "作業中",
    "U/S": "使用不可(U/S)",
    "OPR": "運用中",
    "AVBL": "利用可能",
    "UNAVBL": "利用不可",
    "TEMPO": "一時的",
    "PERM": "恒久",
    "ACT": "活動・実施",
    "ACTIVE": "活動中",
    "EXER": "訓練・演習",
    "MIL": "自衛隊・軍用",
    "ACFT": "航空機",
    "HEL": "ヘリコプター",
    "UAS": "無人航空機(ドローン)",
    "UAV": "無人航空機(ドローン)",
    "PJE": "パラシュート降下",
    "OBST": "障害物",
    "CRANE": "クレーン",
    "ERECTED": "設置",
    "LGT": "灯火",
    "LGTD": "航空障害灯あり",
    "UNLGTD": "無灯火",
    "PAPI": "進入角指示灯(PAPI)",
    "ALS": "進入灯(ALS)",
    "REIL": "滑走路末端識別灯(REIL)",
    "ILS": "計器着陸装置(ILS)",
    "GP": "グライドパス(GP)",
    "LOC": "ローカライザー(LOC)",
    "TACAN": "TACAN(戦術航法装置)",
    "VOR": "VOR",
    "DME": "DME",
    "PAR": "精測進入レーダー(PAR)",
    "ASR": "空港監視レーダー(ASR)",
    "GCA": "地上誘導進入(GCA)",
    "ATIS": "ATIS(飛行場情報放送)",
    "TWR": "管制塔",
    "APP": "進入管制",
    "DEP": "出発管制",
    "GND": "地上管制",
    "FREQ": "周波数",
    "CTC": "連絡先",
    "PPR": "事前許可必要(PPR)",
    "RMK": "備考",
    "CAUTION": "注意",
    "ADVISED": "推奨・注意喚起",
    "BIRDS": "鳥類注意",
    "LASER": "レーザー照射",
    "TFR": "一時飛行制限",
    "AIRSPACE": "空域",
    "AREA": "区域",
    "BTN": "〜の間",
    "EXC": "〜を除く",
    "DLY": "毎日",
    "DAILY": "毎日",
    "HOL": "祝日",
    "SFC": "地表面",
    "GND_ALT": "地表",
    "AGL": "地上高(AGL)",
    "AMSL": "海抜(AMSL)",
    "MSL": "海抜(MSL)",
    "UNL": "上限なし",
    "NM": "海里(NM)",
    "FT": "ft",
    "MIN": "分",
    "HR": "時間",
    "FLW": "以下の通り",
    "EST": "見込み(EST)",
    "UFN": "追って通知があるまで(UFN)",
    "TFC": "航空交通",
    "VFR": "有視界飛行方式(VFR)",
    "IFR": "計器飛行方式(IFR)",
    "ARR": "到着",
    "PK": "駐機場",
    "SPOT": "スポット",
    "SWEEPING": "路面清掃",
    "MARKING": "標識塗装",
    "RESURFACING": "舗装補修",
    "LIGHTING": "灯火",
    "RESTRICTED": "制限",
    "PROHIBITED": "禁止",
    "DANGER": "危険",
    "SER": "業務(SER)",
    "SSR": "二次監視レーダー(SSR)",
    "VORTAC": "VORTAC",
    "RVR": "滑走路視距離(RVR)",
    "SID": "標準計器出発方式(SID)",
    "STAR": "標準計器到着方式(STAR)",
    "TROUBLE": "障害/故障",
    "FIGHTER": "戦闘機",
    "CHIMNEY": "煙突",
    "PSN": "位置",
    "BFR": "〜の手前",
    "RCL": "滑走路中心線",
    "INSTL": "設置",
    "ONLY": "のみ",
    "PORTION": "部分",
    "ABV": "〜の上方",
    "WX": "気象",
    "MNM": "最低気象条件",
    "VMC": "有視界気象状態(VMC)",
    "IMC": "計器気象状態(IMC)",
    "AMDT": "改訂(AMDT)",
    "WEF": "発効(WEF)",
}

_DAY_TRANSLATIONS: dict[str, str] = {
    "MON": "月",
    "TUE": "火",
    "WED": "水",
    "THU": "木",
    "FRI": "金",
    "SAT": "土",
    "SUN": "日",
    "DLY": "毎日",
    "DAILY": "毎日",
    "EXC": "除く",
    "HOL": "祝",
}

_TIME_RANGE_RE = re.compile(r"\b(\d{2})(\d{2})-(\d{2})(\d{2})\b")
_WORD_BOUNDARY_PATTERN = re.compile(
    r"(?<![A-Z0-9/])(" + "|".join(re.escape(k) for k in sorted(WORD_TRANSLATIONS, key=len, reverse=True)) + r")(?![A-Z0-9])"
)


def resolve_timezone(tz_name: str) -> tzinfo:
    """Windows等でtzdata未導入の場合でも安全にAsia/Tokyo等へ解決する。"""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name.strip().lower() in {"asia/tokyo", "jst"}:
            return timezone(timedelta(hours=9), name="JST")
        return timezone.utc


def format_notam_time(
    value: str | None,
    tz_name: str = "Asia/Tokyo",
    is_est: bool = False,
    is_permanent: bool = False,
) -> str:
    """正規化済み時刻文字列を「JST（UTC併記）」の読みやすい日本語表記へ変換する。"""
    if is_permanent or (value and value.upper() == "PERM"):
        return "恒久（PERM）"
    if not value:
        return "不明"
    if value.upper() == "UFN":
        return "追って通知があるまで（UFN）"

    iso_text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt_utc = datetime.fromisoformat(iso_text)
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        else:
            dt_utc = dt_utc.astimezone(timezone.utc)
        target_tz = resolve_timezone(tz_name)
        dt_local = dt_utc.astimezone(target_tz)
        tz_label = "JST" if target_tz == resolve_timezone("Asia/Tokyo") else dt_local.tzname() or "LOCAL"
        formatted = f"{dt_local.strftime('%Y/%m/%d %H:%M')} {tz_label} ({dt_utc.strftime('%m/%d %H:%M')} UTC)"
        if is_est:
            formatted += " [見込み/EST]"
        return formatted
    except ValueError:
        return f"{value} [見込み/EST]" if is_est else value


def format_period_text(item_notam: Any, tz_name: str = "Asia/Tokyo") -> str:
    """開始・終了時刻とD項スケジュールをまとめた日本語期間文字列を返す。"""
    start_str = format_notam_time(item_notam.valid_from, tz_name=tz_name)
    end_str = format_notam_time(
        item_notam.valid_to,
        tz_name=tz_name,
        is_est=item_notam.valid_to_est,
        is_permanent=item_notam.is_permanent,
    )
    lines = [f"開始: {start_str}", f"終了: {end_str}"]
    if item_notam.schedule:
        lines.append(f"時間帯(D項): {format_schedule_ja(item_notam.schedule)}")
    return "\n".join(lines)


def _utc_hhmm_to_jst(hh: str, mm: str) -> str:
    total_min = int(hh) * 60 + int(mm) + 9 * 60
    day_shift = total_min // (24 * 60)
    rem = total_min % (24 * 60)
    jst_str = f"{rem // 60:02d}:{rem % 60:02d}"
    return f"翌{jst_str}" if day_shift > 0 else jst_str


def format_schedule_ja(schedule: str | None) -> str:
    """D項などのスケジュール表記を日本語＋JST換算付きに変換する。"""
    if not schedule:
        return ""

    text = " ".join(schedule.strip().split())
    upper = text.upper()
    upper = upper.replace("SR-SS", "日の出〜日没(SR-SS)")
    upper = upper.replace("SS-SR", "日没〜日の出(SS-SR)")
    upper = re.sub(r"\bHJ\b", "昼間(HJ)", upper)
    upper = re.sub(r"\bHN\b", "夜間(HN)", upper)

    for en_day, ja_day in _DAY_TRANSLATIONS.items():
        upper = re.sub(rf"\b{en_day}\b", ja_day, upper)

    def _replace_range(match: re.Match[str]) -> str:
        sh, sm, eh, em = match.groups()
        jst_start = _utc_hhmm_to_jst(sh, sm)
        jst_end = _utc_hhmm_to_jst(eh, em)
        return f"{sh}:{sm}-{eh}:{em} UTC（{jst_start}〜{jst_end} JST）"

    return _TIME_RANGE_RE.sub(_replace_range, upper)


def _format_acft_counts(value: str) -> str:
    aircraft_map = {
        "F2": "F-2",
        "F15": "F-15",
        "F4": "F-4",
        "T4": "T-4",
        "T7": "T-7",
        "C1": "C-1",
        "C2": "C-2",
        "KC767": "KC-767",
        "E2": "E-2",
        "E767": "E-767",
        "U125": "U-125",
        "UH60": "UH-60",
        "CH47": "CH-47",
    }

    def _replace_acft(match: re.Match[str]) -> str:
        count = int(match.group(1))
        raw_code = match.group(2).replace("-", "")
        name = aircraft_map.get(raw_code, match.group(2))
        return f"{name} × {count}機"

    pattern = re.compile(
        r"\b(?:USING\s+ACFT\s*:\s*|ACFT\s*:\s*)?(\d{1,2})([A-Z]{1,4}-?\d{1,3}[A-Z0-9-]*)\b"
    )
    return pattern.sub(_replace_acft, value)


def translate_notam_body_ja(body: str) -> str:
    """NOTAM本文(E項)の英語略語・時刻表現を日本語へ整形する。"""
    if not body:
        return "（本文なし）"

    text = " ".join(body.strip().split())
    upper = text.upper()

    # 時刻レンジ (例: 0000-0800) にJST注釈を補う
    def _range_with_jst(match: re.Match[str]) -> str:
        sh, sm, eh, em = match.groups()
        if int(sh) > 23 or int(eh) > 24 or int(sm) > 59 or int(em) > 59:
            return match.group(0)
        jst_start = _utc_hhmm_to_jst(sh, sm)
        jst_end = _utc_hhmm_to_jst(eh, em)
        return f"{sh}:{sm}-{eh}:{em} UTC（{jst_start}〜{jst_end} JST）"

    normalized_upper = re.sub(r"\bCI\s+V\b", "CIV", upper)
    translated = _TIME_RANGE_RE.sub(_range_with_jst, normalized_upper)
    translated = _format_acft_counts(translated)

    # フレーズ置換
    has_due_to = bool(re.search(r"\bDUE TO\b", translated))
    has_within = bool(re.search(r"\bWITHIN\s+\d+(?:\.\d+)?\s*NM\s+OF\b", translated))
    for pattern, repl in PHRASE_TRANSLATIONS:
        translated = re.sub(pattern, repl, translated)

    # 数値直結の単位 (例: 20NM, 150FT) を読みやすく整形
    translated = re.sub(r"\b(\d+(?:\.\d+)?)\s*NM\b", r"\1海里", translated)
    translated = re.sub(r"\b(\d+(?:\.\d+)?)\s*FT\b", r"\1ft", translated)

    # 単語置換
    translated = _WORD_BOUNDARY_PATTERN.sub(lambda m: WORD_TRANSLATIONS[m.group(1)], translated)
    translated = re.sub(r"\bAND\b", "・", translated)

    # 開いた括弧注釈を自然言語として閉じる
    if has_due_to and "（理由:" in translated:
        translated = re.sub(r"〜のため（理由:\s*([^.,;]+)", r"（理由: \1）のため", translated)
    if has_within and "（基準:" in translated:
        translated = re.sub(r"（基準:\s*([A-Z0-9/]+)", r"（基準: \1）", translated)

    # 空白の微調整
    translated = re.sub(r"\s{2,}", " ", translated).strip()
    return translated


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def _change_label_ja(item: DiffItem) -> str:
    if item.change_type == "new":
        return "【新規】"
    area_names: list[str] = []
    if "period" in item.changed_areas:
        area_names.append("有効期間")
    if "body" in item.changed_areas:
        area_names.append("内容")
    detail = "・".join(area_names) if area_names else "内容"
    return f"【更新（{detail}）】"


def _is_acrobatic_notam(notam, ja_body: str = "") -> bool:
    haystack = " ".join([
        getattr(notam, "body", "") or "",
        getattr(notam, "raw_text", "") or "",
        ja_body or "",
    ])
    lower = haystack.lower()
    keywords = [
        "acrobatic",
        "aerobatic",
        "air display",
        "flypast",
        "flyby",
        "formation",
        "demo flt",
        "mil exer",
        "military exercise",
        "high speed",
        "low level",
        "low lvl",
        "pje",
        "parachute",
        "using acft",
        "展示飛行",
        "曲技飛行",
        "自屛隊・軍用訓練",
        "高速飛行",
        "低空飛行",
        "パラシュート降下",
    ]
    if any(k in lower or k in haystack for k in keywords):
        return True
    if re.search(r"\b\d{1,2}(?:F-?\d{1,2}|T-?\d{1,2}|C-?\d{1,2}|UH-?\d{1,2}|CH-?\d{1,2})\b", haystack, re.IGNORECASE):
        return True
    if "×" in haystack and "機" in haystack:
        return True
    return False


def format_diff_item_embed(
    item: DiffItem,
    airfield_display_name: str,
    tz_name: str = "Asia/Tokyo",
    digest_mode: bool = False,
) -> dict[str, Any]:
    """1件の差分（または定期まとめ項目）をDiscord Embedオブジェクトへ整形する。"""
    notam = item.notam
    ja_body = translate_notam_body_ja(notam.body)
    if digest_mode:
        badge = "🚨 【ACROBATIC】【有効】" if _is_acrobatic_notam(notam, ja_body) else "【有効】"
        color = 0xE74C3C if _is_acrobatic_notam(notam, ja_body) else 0x3498DB
        type_label = "【有効中（定時まとめ）】"
    else:
        badge = ("🚨 【ACROBATIC】【新規】" if item.change_type == "new" else "🚨 【ACROBATIC】【更新】") if _is_acrobatic_notam(notam, ja_body) else ("【新規】" if item.change_type == "new" else "【更新】")
        color = 0xE74C3C if _is_acrobatic_notam(notam, ja_body) else (0x2ECC71 if item.change_type == "new" else 0xF39C12)
        type_label = _change_label_ja(item)

    period_value = format_period_text(notam, tz_name=tz_name)
    if (
        not digest_mode
        and item.change_type == "updated"
        and item.previous is not None
        and "period" in item.changed_areas
    ):
        prev_end = format_notam_time(
            item.previous.valid_to,
            tz_name=tz_name,
            is_est=item.previous.valid_to_est,
            is_permanent=item.previous.is_permanent,
        )
        period_value += f"\n（変更前終了: {prev_end}）"

    raw_block = f"```text\n{_truncate(notam.raw_text, 980)}\n```"

    fields: list[dict[str, Any]] = [
        {"name": "飛行場", "value": airfield_display_name, "inline": True},
        {"name": "種別", "value": type_label, "inline": True},
        {"name": "有効期間", "value": _truncate(period_value, 1024), "inline": False},
        {"name": "内容（日本語整形）", "value": _truncate(f"**{ja_body}**" if _is_acrobatic_notam(notam, ja_body) else ja_body, 1024), "inline": False},
        {"name": "原文 (RAW)", "value": _truncate(raw_block, 1024), "inline": False},
    ]

    footer_parts = [f"Source: {notam.source}"]
    if notam.q_code:
        footer_parts.append(f"Q-Code: {notam.q_code}")

    return {
        "title": _truncate(f"{badge} {airfield_display_name} | {notam.notam_id}", 256),
        "color": color,
        "fields": fields,
        "footer": {"text": " / ".join(footer_parts)},
    }


def build_discord_payloads(
    diff: DiffResult,
    airfield_display_name: str,
    tz_name: str = "Asia/Tokyo",
    digest_mode: bool = False,
) -> list[dict[str, Any]]:
    """DiffResult から Discord Webhook 送信用ペイロード配列を生成する。"""
    if not diff.has_changes:
        return []

    embeds = [
        format_diff_item_embed(
            item,
            airfield_display_name=airfield_display_name,
            tz_name=tz_name,
            digest_mode=digest_mode,
        )
        for item in diff.items
    ]

    if digest_mode:
        summary = f"☀️ **【朝9時定期まとめ】{airfield_display_name}** の現在有効なNOTAM一覧（全 {len(diff.items)}件）"
    else:
        new_count = sum(1 for item in diff.items if item.change_type == "new")
        upd_count = sum(1 for item in diff.items if item.change_type == "updated")
        summary = f"**{airfield_display_name}** のNOTAMに更新があります（新規: {new_count}件 / 更新: {upd_count}件）"

    payloads: list[dict[str, Any]] = []
    batch: list[dict[str, Any]] = []
    batch_chars = 0

    for embed in embeds:
        embed_len = len(embed.get("title", "")) + sum(
            len(f.get("name", "")) + len(f.get("value", "")) for f in embed.get("fields", [])
        )
        if batch and (len(batch) >= 10 or batch_chars + embed_len > 5500):
            payloads.append(
                {
                    "content": summary if not payloads else f"{airfield_display_name} NOTAM通知（続き）",
                    "embeds": batch,
                }
            )
            batch = []
            batch_chars = 0
        batch.append(embed)
        batch_chars += embed_len

    if batch:
        payloads.append(
            {
                "content": summary if not payloads else f"{airfield_display_name} NOTAM通知（続き）",
                "embeds": batch,
            }
        )

    return payloads
