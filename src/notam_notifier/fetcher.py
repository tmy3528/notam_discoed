"""NOTAMデータ取得インターフェース・各種Fetcher・ICAO生テキストパーサー。"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import NotamRecord

_NOTAM_ID_RE = re.compile(r"\b([A-Z]\d{4}/\d{2})\b")
_ITEM_MARKERS_RE = re.compile(r"(?:^|\s)([QABCDEFG])\)\s*")
_YYMMDDHHMM_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\s*(EST))?$")
_PERIOD_TOKEN_RE = re.compile(r"^(\d{10}\s*(?:EST)?|PERM(?:ANENT)?|UFN)\b", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_JS_TAIL_NOISE_RE = re.compile(
    r"\b(?:strNotamLocationNumber|strNotamData|notamLayer\.clearLayers|notamLayer\.addLayer|function\s+\w+|var\s+strNotam)\b.*",
    re.S,
)


class NotamFetchError(RuntimeError):
    """NOTAM取得時のエラー。"""


class NotamFetcher(ABC):
    """NOTAM取得元を差し替えるための抽象インターフェース。"""

    @abstractmethod
    def fetch(self, icao: str) -> list[NotamRecord]:
        """指定されたICAOコードの現在有効なNOTAM一覧を取得する。"""


def split_icao_codes(icao_spec: str) -> list[str]:
    """カンマや空白区切りのICAO指定を重複なしの正規化リストへ分解する。"""
    seen: set[str] = set()
    codes: list[str] = []
    for part in re.split(r"[,\s]+", icao_spec.upper().strip()):
        code = part.strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _sanitize_raw_fragment(text: str) -> str:
    """生テキスト内のHTMLタグやJS残骸を取り除き、改行・空白を整える。"""
    cleaned = text.replace(r"\/", "/").replace(r"\'", "'").replace(r'\"', '"')
    cleaned = cleaned.replace(r"\r\n", "\n").replace(r"\n", "\n").replace(r"\r", "\n")
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.I)
    cleaned = html.unescape(cleaned).replace("\u00a0", " ")
    cleaned = _JS_TAIL_NOISE_RE.sub("", cleaned)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_notam_datetime(value: str | None) -> tuple[str | None, bool, bool]:
    """NOTAMの日時表現（YYMMDDHHMM / ISO-8601 / PERM / UFN）を正規化する。"""
    if not value:
        return None, False, False

    raw_clean = _sanitize_raw_fragment(value).strip()
    token_match = _PERIOD_TOKEN_RE.match(raw_clean)
    text = (token_match.group(1) if token_match else raw_clean).strip().upper()

    if text in {"PERM", "PERMANENT"}:
        return "PERM", False, True
    if text == "UFN":
        return "UFN", False, False

    is_est = False
    if text.endswith("EST"):
        is_est = True
        text = text[:-3].strip()

    match = _YYMMDDHHMM_RE.match(text)
    if match:
        yy, mm, dd, hh, minute, est_group = match.groups()
        if est_group:
            is_est = True
        year = 2000 + int(yy)
        try:
            dt = datetime(year, int(mm), int(dd), int(hh), int(minute), tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z"), is_est, False
        except ValueError:
            return text, is_est, False

    iso_candidate = raw_clean
    if iso_candidate.endswith("Z"):
        iso_candidate_norm = iso_candidate[:-1] + "+00:00"
    else:
        iso_candidate_norm = iso_candidate
    try:
        dt = datetime.fromisoformat(iso_candidate_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), is_est, False
    except ValueError:
        return text, is_est, False


def _extract_icao_items(raw_text: str) -> dict[str, str]:
    """ICAO標準NOTAMテキストから Q) A) B) C) D) E) F) G) の各項目を抽出する。"""
    matches = list(_ITEM_MARKERS_RE.finditer(raw_text))
    items: dict[str, str] = {}
    for idx, match in enumerate(matches):
        key = match.group(1)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        value = raw_text[start:end].strip()
        if key not in items:
            items[key] = value
    return items


def parse_raw_icao_notam(
    raw_text: str,
    default_icao: str = "",
    source: str = "raw",
    notam_id_hint: str | None = None,
) -> NotamRecord:
    """ICAOフォーマットの生NOTAM文字列を NotamRecord へパースする。"""
    cleaned = _sanitize_raw_fragment(raw_text)
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1].strip()
    items = _extract_icao_items(cleaned)

    id_match = _NOTAM_ID_RE.search(cleaned.upper())
    notam_id = notam_id_hint or (id_match.group(1) if id_match else "")
    if not notam_id:
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:10].upper()
        notam_id = f"RAW-{digest}"

    header_upper = cleaned.splitlines()[0].upper() if cleaned else ""
    notam_type = None
    for token in ("NOTAMN", "NOTAMR", "NOTAMC"):
        if token in header_upper:
            notam_type = token
            break

    default_single = split_icao_codes(default_icao)[0] if split_icao_codes(default_icao) else ""
    icao = items.get("A", "").split()[0].upper() if items.get("A") else default_single

    q_code = None
    lower_limit = items.get("F")
    upper_limit = items.get("G")
    if "Q" in items:
        q_parts = [part.strip() for part in items["Q"].split("/")]
        if len(q_parts) >= 2 and q_parts[1].startswith("Q"):
            q_code = q_parts[1]
        if len(q_parts) >= 7:
            lower_limit = lower_limit or q_parts[5]
            upper_limit = upper_limit or q_parts[6]

    valid_from, _, _ = parse_notam_datetime(items.get("B"))
    valid_to, valid_to_est, is_permanent = parse_notam_datetime(items.get("C"))
    schedule = items.get("D")
    body = items.get("E") or cleaned

    return NotamRecord(
        notam_id=notam_id,
        icao=icao,
        raw_text=cleaned,
        body=" ".join(body.split()),
        valid_from=valid_from,
        valid_to=valid_to,
        valid_to_est=valid_to_est,
        is_permanent=is_permanent,
        schedule=" ".join(schedule.split()) if schedule else None,
        q_code=q_code,
        lower_limit=lower_limit,
        upper_limit=upper_limit,
        notam_type=notam_type,
        source=source,
    )


def parse_structured_item(item: dict[str, Any], default_icao: str, source: str) -> NotamRecord:
    """JSON構造体（独自JSONまたはサンプルJSON）から NotamRecord を生成する。"""
    raw_text = str(item.get("raw_text") or item.get("raw") or item.get("text") or "").strip()
    notam_id = str(item.get("notam_id") or item.get("id") or item.get("number") or "").strip()
    icao = str(item.get("icao") or item.get("location") or default_icao).upper().strip()

    parsed_raw = parse_raw_icao_notam(raw_text, default_icao=icao, source=source, notam_id_hint=notam_id or None) if raw_text else None

    valid_from_raw = item.get("valid_from") or item.get("effectiveStart")
    valid_to_raw = item.get("valid_to") or item.get("effectiveEnd")

    if valid_from_raw is not None:
        valid_from, _, _ = parse_notam_datetime(str(valid_from_raw))
    elif parsed_raw is not None:
        valid_from = parsed_raw.valid_from
    else:
        valid_from = None

    if valid_to_raw is not None:
        valid_to, valid_to_est, is_permanent = parse_notam_datetime(str(valid_to_raw))
    elif parsed_raw is not None:
        valid_to = parsed_raw.valid_to
        valid_to_est = parsed_raw.valid_to_est
        is_permanent = parsed_raw.is_permanent
    else:
        valid_to, valid_to_est, is_permanent = None, False, False

    if "valid_to_est" in item:
        valid_to_est = bool(item["valid_to_est"])
    if "is_permanent" in item:
        is_permanent = bool(item["is_permanent"])

    body = str(item.get("body") or item.get("text_body") or (parsed_raw.body if parsed_raw else raw_text)).strip()
    schedule = item.get("schedule") if "schedule" in item else (parsed_raw.schedule if parsed_raw else None)
    q_code = item.get("q_code") if "q_code" in item else (parsed_raw.q_code if parsed_raw else None)

    final_id = notam_id or (parsed_raw.notam_id if parsed_raw else "")
    if not final_id:
        digest = hashlib.sha256((body or json.dumps(item, sort_keys=True)).encode("utf-8")).hexdigest()[:10].upper()
        final_id = f"JSON-{digest}"

    return NotamRecord(
        notam_id=final_id,
        icao=icao,
        raw_text=raw_text or body,
        body=" ".join(body.split()),
        valid_from=valid_from,
        valid_to=valid_to,
        valid_to_est=valid_to_est,
        is_permanent=is_permanent,
        schedule=str(schedule).strip() if schedule else None,
        q_code=str(q_code).strip() if q_code else None,
        lower_limit=item.get("lower_limit") or (parsed_raw.lower_limit if parsed_raw else None),
        upper_limit=item.get("upper_limit") or (parsed_raw.upper_limit if parsed_raw else None),
        notam_type=item.get("notam_type") or (parsed_raw.notam_type if parsed_raw else None),
        source=source,
    )


def parse_notam_payload(payload: Any, icao: str, source: str) -> list[NotamRecord]:
    """任意のJSON/テキストレスポンスから対象ICAOの NotamRecord リストを抽出する。"""
    target_codes = set(split_icao_codes(icao))
    default_single = split_icao_codes(icao)[0] if split_icao_codes(icao) else ""
    records: list[NotamRecord] = []

    if isinstance(payload, str):
        blocks = [blk.strip() for blk in re.split(r"\n\s*\n", payload) if blk.strip()]
        for block in blocks:
            rec = parse_raw_icao_notam(block, default_icao=default_single, source=source)
            if not target_codes or rec.icao in target_codes:
                records.append(rec)
        return records

    items: list[Any]
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            items = payload["items"]
        elif isinstance(payload.get("notams"), list):
            items = payload["notams"]
        elif isinstance(payload.get("data"), list):
            items = payload["data"]
        else:
            items = [payload]
    else:
        return records

    for entry in items:
        if isinstance(entry, str):
            rec = parse_raw_icao_notam(entry, default_icao=default_single, source=source)
        elif isinstance(entry, dict):
            if "properties" in entry and isinstance(entry["properties"], dict):
                rec = _parse_faa_geojson_feature(entry, default_icao=default_single, source=source)
            else:
                rec = parse_structured_item(entry, default_icao=default_single, source=source)
        else:
            continue

        if not rec.icao:
            rec.icao = default_single
        if not target_codes or rec.icao in target_codes:
            records.append(rec)

    return records


def _parse_faa_geojson_feature(feature: dict[str, Any], default_icao: str, source: str) -> NotamRecord:
    """FAA External NOTAM API (GeoJSON Feature) の1要素をパースする。"""
    props = feature.get("properties", {})
    core = props.get("coreNOTAMData", {})
    notam = core.get("notam", {}) if isinstance(core, dict) else {}

    translations = core.get("notamTranslation", []) if isinstance(core, dict) else []
    raw_text = ""
    for tr in translations:
        if isinstance(tr, dict) and tr.get("formattedText"):
            raw_text = str(tr["formattedText"]).strip()
            break
    if not raw_text:
        raw_text = str(notam.get("text") or "").strip()

    notam_id = str(notam.get("number") or notam.get("id") or "").strip()
    icao = str(notam.get("icaoLocation") or notam.get("location") or default_icao).upper().strip()
    valid_from, _, _ = parse_notam_datetime(notam.get("effectiveStart"))
    valid_to, valid_to_est, is_permanent = parse_notam_datetime(notam.get("effectiveEnd"))
    body = str(notam.get("text") or raw_text).strip()

    parsed_raw = parse_raw_icao_notam(raw_text, default_icao=icao, source=source, notam_id_hint=notam_id or None) if raw_text else None

    return NotamRecord(
        notam_id=notam_id or (parsed_raw.notam_id if parsed_raw else ""),
        icao=icao,
        raw_text=raw_text or body,
        body=" ".join(body.split()),
        valid_from=valid_from or (parsed_raw.valid_from if parsed_raw else None),
        valid_to=valid_to or (parsed_raw.valid_to if parsed_raw else None),
        valid_to_est=valid_to_est or (parsed_raw.valid_to_est if parsed_raw else False),
        is_permanent=is_permanent or (parsed_raw.is_permanent if parsed_raw else False),
        schedule=notam.get("schedule") or (parsed_raw.schedule if parsed_raw else None),
        q_code=parsed_raw.q_code if parsed_raw else None,
        lower_limit=notam.get("minimumFL") or (parsed_raw.lower_limit if parsed_raw else None),
        upper_limit=notam.get("maximumFL") or (parsed_raw.upper_limit if parsed_raw else None),
        notam_type=notam.get("type") or (parsed_raw.notam_type if parsed_raw else None),
        source=source,
    )


class MockFileFetcher(NotamFetcher):
    """ローカルのJSONまたは生テキストファイルからNOTAMを読み込むモックFetcher。"""

    def __init__(self, path_template: str | Path) -> None:
        self.path_template = str(path_template)

    def _resolve_path(self, icao: str) -> Path:
        code = icao.upper().strip()
        if "{icao}" in self.path_template or "{ICAO}" in self.path_template:
            resolved = self.path_template.replace("{icao}", code.lower()).replace("{ICAO}", code)
            return Path(resolved)

        candidate = Path(self.path_template)
        if candidate.is_dir():
            for name in (f"{code.lower()}.json", f"{code}.json", f"{code.lower()}.txt", f"{code}.txt"):
                sub = candidate / name
                if sub.is_file():
                    return sub
            raise NotamFetchError(f"ディレクトリ '{candidate}' 内に {code} 用のモックファイルが見つかりません。")
        return candidate

    def fetch(self, icao: str) -> list[NotamRecord]:
        records: list[NotamRecord] = []
        for code in split_icao_codes(icao):
            path = self._resolve_path(code)
            if not path.is_file():
                raise NotamFetchError(f"モックファイルが見つかりません: {path}")
            content = path.read_text(encoding="utf-8")
            if path.suffix.lower() == ".json":
                payload = json.loads(content)
                records.extend(parse_notam_payload(payload, icao=code, source=f"mock:{path.name}"))
            else:
                records.extend(parse_notam_payload(content, icao=code, source=f"mock:{path.name}"))
        return records


class FaaApiFetcher(NotamFetcher):
    """FAA External NOTAM API 用のHTTP Fetcher（認証キー設定後にそのまま利用可能）。"""

    def __init__(
        self,
        base_url: str,
        client_id: str,
        client_secret: str,
        page_size: int = 100,
        timeout: int = 20,
    ) -> None:
        self.base_url = base_url.rstrip("?")
        self.client_id = client_id
        self.client_secret = client_secret
        self.page_size = page_size
        self.timeout = timeout

    def _fetch_single(self, code: str) -> list[NotamRecord]:
        if not self.client_id or not self.client_secret:
            raise NotamFetchError(
                "FAA API を使用するには FAA_CLIENT_ID と FAA_CLIENT_SECRET の設定が必要です。"
            )

        all_records: list[NotamRecord] = []
        page_num = 1

        while True:
            query = urllib.parse.urlencode(
                {
                    "icaoLocation": code,
                    "pageSize": self.page_size,
                    "pageNum": page_num,
                }
            )
            url = f"{self.base_url}?{query}"
            req = urllib.request.Request(
                url,
                headers={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "Accept": "application/json",
                    "User-Agent": "notam-discord-notifier/0.1",
                },
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise NotamFetchError(f"FAA API HTTPエラー ({exc.code}): {detail[:300]}") from exc
            except urllib.error.URLError as exc:
                raise NotamFetchError(f"FAA API 接続エラー: {exc.reason}") from exc

            payload = json.loads(body)
            page_records = parse_notam_payload(payload, icao=code, source="faa_api")
            all_records.extend(page_records)

            total_pages = int(payload.get("totalPages", 1) or 1)
            if page_num >= total_pages or not payload.get("items"):
                break
            page_num += 1

        return all_records

    def fetch(self, icao: str) -> list[NotamRecord]:
        records: list[NotamRecord] = []
        for code in split_icao_codes(icao):
            records.extend(self._fetch_single(code))
        return records


class HttpJsonFetcher(NotamFetcher):
    """任意の外部APIや自作プロキシからJSON/テキストでNOTAMを取得する汎用Fetcher。"""

    def __init__(
        self,
        url_template: str,
        headers: dict[str, str] | None = None,
        timeout: int = 20,
    ) -> None:
        self.url_template = url_template
        self.headers = headers or {}
        self.timeout = timeout

    def _fetch_single(self, code: str) -> list[NotamRecord]:
        if not self.url_template:
            raise NotamFetchError("http_json.url_template (または NOTAM_HTTP_URL) が未設定です。")

        url = self.url_template.replace("{icao}", code.lower()).replace("{ICAO}", code)
        req_headers = {"Accept": "application/json, text/plain", "User-Agent": "notam-discord-notifier/0.1"}
        req_headers.update(self.headers)

        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_body = resp.read().decode("utf-8")
                content_type = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise NotamFetchError(f"HTTP取得エラー ({exc.code}): {detail[:300]}") from exc
        except urllib.error.URLError as exc:
            raise NotamFetchError(f"HTTP接続エラー: {exc.reason}") from exc

        if "json" in content_type.lower() or raw_body.lstrip().startswith(("{", "[")):
            payload = json.loads(raw_body)
            return parse_notam_payload(payload, icao=code, source="http_json")
        return parse_notam_payload(raw_body, icao=code, source="http_text")

    def fetch(self, icao: str) -> list[NotamRecord]:
        records: list[NotamRecord] = []
        for code in split_icao_codes(icao):
            records.extend(self._fetch_single(code))
        return records


_TOKYO_ARTICLE_RE = re.compile(r'<article\b[^>]*class="[^"]*\blcard\b[^"]*"[^>]*>.*?</article>', re.S)
_TOKYO_LOC_RE = re.compile(r'data-loc="([^"]+)"')
_TOKYO_DJ_RAW_RE = re.compile(r'<div\s+class="dj-raw"[^>]*>(.*?)</div>', re.S)
_TOKYO_PRE_RE = re.compile(r"<pre>(.*?)</pre>", re.S)


def parse_notam_tokyo_html(
    html_text: str,
    icao: str,
    source: str = "notam_tokyo",
) -> list[NotamRecord]:
    """notam.tokyo の飛行場HTMLページから原文NOTAMを抽出して NotamRecord へ変換する。"""
    target_codes = set(split_icao_codes(icao))
    default_single = split_icao_codes(icao)[0] if split_icao_codes(icao) else ""
    records: list[NotamRecord] = []

    for article in _TOKYO_ARTICLE_RE.findall(html_text):
        loc_match = _TOKYO_LOC_RE.search(article)
        card_loc = loc_match.group(1).upper().strip() if loc_match else ""
        if card_loc and target_codes and card_loc not in target_codes:
            continue

        raw_blocks: list[str] = []
        for dj_raw in _TOKYO_DJ_RAW_RE.findall(article):
            raw_blocks.extend(_TOKYO_PRE_RE.findall(dj_raw))
        if not raw_blocks:
            raw_blocks = _TOKYO_PRE_RE.findall(article)

        for block in raw_blocks:
            unescaped = html.unescape(block).strip()
            if not unescaped:
                continue
            rec = parse_raw_icao_notam(unescaped, default_icao=card_loc or default_single, source=source)
            if card_loc and not rec.icao:
                rec.icao = card_loc
            if not target_codes or rec.icao in target_codes:
                records.append(rec)

    return records


class NotamTokyoFetcher(NotamFetcher):
    """notam.tokyo の公開空港ページ（SWIMベース参考データ）からNOTAMを取得するFetcher。"""

    def __init__(
        self,
        base_url: str = "https://notam.tokyo",
        user_agent: str = "notam-discord-notifier/0.2 (+local-monitoring; hourly-check)",
        timeout: int = 15,
        min_interval_seconds: float = 2.0,
        max_retries: int = 2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent
        self.timeout = timeout
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self.max_retries = max(1, max_retries)
        self._last_request_ts: float | None = None

    def _wait_politely(self) -> None:
        if self._last_request_ts is None or self.min_interval_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        remaining = self.min_interval_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _get_html(self, url: str) -> str | None:
        """HTMLを取得する。HTTP 404 の場合は None を返し、それ以外の失敗は NotamFetchError を送出する。"""
        for attempt in range(1, self.max_retries + 1):
            self._wait_politely()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "ja,en;q=0.8",
                },
                method="GET",
            )
            self._last_request_ts = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After", "")
                    try:
                        wait_sec = min(float(retry_after), 30.0)
                    except ValueError:
                        wait_sec = max(self.min_interval_seconds, float(2 ** (attempt - 1)))
                    time.sleep(wait_sec)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise NotamFetchError(f"notam.tokyo HTTPエラー ({exc.code}): {detail[:200]}") from exc
            except urllib.error.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(max(self.min_interval_seconds, float(2 ** (attempt - 1))))
                    continue
                raise NotamFetchError(f"notam.tokyo 接続エラー: {exc.reason}") from exc

        raise NotamFetchError(f"notam.tokyo 取得がリトライ上限に達しました: {url}")

    def _fetch_single(self, code: str) -> list[NotamRecord]:
        primary_url = f"{self.base_url}/kuko/{code.lower()}/"
        html_text = self._get_html(primary_url)

        if html_text is None:
            fallback_url = f"{self.base_url}/kuko/sonota/"
            html_text = self._get_html(fallback_url)
            if html_text is None:
                raise NotamFetchError(f"notam.tokyo に対象ページが見つかりません: {code}")
            return parse_notam_tokyo_html(html_text, icao=code, source="notam_tokyo:sonota")

        return parse_notam_tokyo_html(html_text, icao=code, source="notam_tokyo")

    def fetch(self, icao: str) -> list[NotamRecord]:
        records: list[NotamRecord] = []
        for code in split_icao_codes(icao):
            records.extend(self._fetch_single(code))
        return records


_SKYINFO_DD_RE = re.compile(
    r'<dd\b[^>]*id="dd_([^"]+)"[^>]*>(.*?)(?:<\\/dd>|<dt\b)',
    re.S | re.I,
)
_SKYINFO_NOTAM_START_RE = re.compile(r"\(([A-Z]\d{4}/\d{2}\s+NOTAM[NRC]\b)")


def _unescape_skyinfo_js_html(fragment: str) -> str:
    """map_notam.html のJS文字列リテラル内エスケープとHTMLタグを復元する。"""
    return _sanitize_raw_fragment(fragment)


def _extract_single_notam_block(cleaned: str, start_idx: int) -> str:
    """開始位置以降の (...) NOTAMブロックを末尾の閉じ括弧まで切り出す。"""
    sub = cleaned[start_idx:].strip()
    last_paren = sub.rfind(")")
    if last_paren != -1:
        return sub[: last_paren + 1].strip()
    return sub


def parse_skyinfo_script(
    script_text: str,
    icao: str,
    source: str = "skyinfo",
) -> list[NotamRecord]:
    """skyInfo.jp の map_notam.html レスポンスから対象ICAOの NotamRecord を抽出する。"""
    target_codes = set(split_icao_codes(icao))
    default_single = split_icao_codes(icao)[0] if split_icao_codes(icao) else ""
    records: list[NotamRecord] = []
    seen_keys: set[tuple[str, str]] = set()

    dd_matches = list(_SKYINFO_DD_RE.finditer(script_text))
    for match in dd_matches:
        elem_id = match.group(1).strip().upper()
        cleaned = _unescape_skyinfo_js_html(match.group(2))
        if not cleaned:
            continue

        start_match = _SKYINFO_NOTAM_START_RE.search(cleaned)
        raw_candidate = (
            _extract_single_notam_block(cleaned, start_match.start())
            if start_match
            else cleaned
        )

        elem_icao = ""
        hint_id: str | None = None
        if len(elem_id) >= 4 and elem_id[:4].isalpha():
            elem_icao = elem_id[:4]
            id_m = _NOTAM_ID_RE.search(elem_id[4:])
            if id_m:
                hint_id = id_m.group(1)

        rec = parse_raw_icao_notam(
            raw_candidate,
            default_icao=elem_icao or default_single,
            source=source,
            notam_id_hint=hint_id,
        )
        if not rec.icao:
            rec.icao = elem_icao or default_single

        key = (rec.icao, rec.notam_id)
        if (not target_codes or rec.icao in target_codes) and key not in seen_keys:
            seen_keys.add(key)
            records.append(rec)

    return records


class SkyinfoFetcher(NotamFetcher):
    """skyInfo.jp の map_notam.html からNOTAMを取得するFetcher。"""

    def __init__(
        self,
        base_url: str = "https://www.skyinfo.jp",
        referer: str = "https://www.skyinfo.jp/",
        user_agent: str = "Mozilla/5.0 (compatible; notam-discord-notifier/0.2)",
        bairitsu: str = "1",
        timeout: int = 15,
        min_interval_seconds: float = 1.5,
        max_retries: int = 2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.referer = referer
        self.user_agent = user_agent
        self.bairitsu = bairitsu
        self.timeout = timeout
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self.max_retries = max(1, max_retries)
        self._last_request_ts: float | None = None

    def _wait_politely(self) -> None:
        if self._last_request_ts is None or self.min_interval_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        remaining = self.min_interval_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _get_script(self, icao: str) -> str:
        code = icao.upper().strip()
        query = urllib.parse.urlencode(
            {
                "notamLocations": code,
                "no": "",
                "bairitsu": self.bairitsu,
            }
        )
        url = f"{self.base_url}/map_notam.html?{query}"

        for attempt in range(1, self.max_retries + 1):
            self._wait_politely()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Referer": self.referer,
                    "Accept": "*/*",
                    "Accept-Language": "ja,en;q=0.8",
                },
                method="GET",
            )
            self._last_request_ts = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After", "")
                    try:
                        wait_sec = min(float(retry_after), 30.0)
                    except ValueError:
                        wait_sec = max(self.min_interval_seconds, float(2 ** (attempt - 1)))
                    time.sleep(wait_sec)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise NotamFetchError(f"skyInfo.jp HTTPエラー ({exc.code}): {detail[:200]}") from exc
            except urllib.error.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(max(self.min_interval_seconds, float(2 ** (attempt - 1))))
                    continue
                raise NotamFetchError(f"skyInfo.jp 接続エラー: {exc.reason}") from exc

        raise NotamFetchError(f"skyInfo.jp 取得がリトライ上限に達しました: {url}")

    def fetch(self, icao: str) -> list[NotamRecord]:
        all_records: list[NotamRecord] = []
        for code in split_icao_codes(icao):
            script_text = self._get_script(code)
            all_records.extend(parse_skyinfo_script(script_text, icao=code, source="skyinfo"))
        return all_records


def build_fetcher(config: AppConfig, mock_file_override: str | None = None) -> NotamFetcher:
    """設定に応じた NotamFetcher インスタンスを生成する。"""
    source = config.source.lower().strip()
    if source == "mock":
        return MockFileFetcher(mock_file_override or config.mock_file)
    if source == "skyinfo":
        return SkyinfoFetcher(
            base_url=config.skyinfo.base_url,
            referer=config.skyinfo.referer,
            user_agent=config.skyinfo.user_agent,
            bairitsu=config.skyinfo.bairitsu,
            timeout=config.skyinfo.timeout_seconds,
            min_interval_seconds=config.skyinfo.min_interval_seconds,
            max_retries=config.skyinfo.max_retries,
        )
    if source == "notam_tokyo":
        return NotamTokyoFetcher(
            base_url=config.notam_tokyo.base_url,
            user_agent=config.notam_tokyo.user_agent,
            timeout=config.notam_tokyo.timeout_seconds,
            min_interval_seconds=config.notam_tokyo.min_interval_seconds,
            max_retries=config.notam_tokyo.max_retries,
        )
    if source == "faa_api":
        return FaaApiFetcher(
            base_url=config.faa_api.base_url,
            client_id=config.faa_api.client_id,
            client_secret=config.faa_api.client_secret,
            page_size=config.faa_api.page_size,
        )
    if source == "http_json":
        return HttpJsonFetcher(
            url_template=config.http_json.url_template,
            headers=config.http_json.headers,
        )
    raise ValueError(
        f"未対応のデータ取得ソースです: {config.source} (skyinfo / mock / notam_tokyo / faa_api / http_json)"
    )
