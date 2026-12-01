"""設定管理と飛行場マスタ。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_AIRFIELD_NAMES: dict[str, str] = {
    "RJAH": "百里基地（茨城空港）",
    "RJNH": "浜松基地",
    "RJNG": "岐阜基地",
    "RJNK": "小松基地（小松空港）",
    "RJNA": "名古屋飛行場（小牧基地）",
    "RJNS": "静浜基地",
    "RJTY": "横田基地",
    "RJTA": "厚木基地",
    "RJSM": "三沢基地（三沢空港）",
    "RJFZ": "築城基地",
    "RJFN": "新田原基地",
    "RJCJ": "千歳基地",
    "RJCC": "新千歳空港",
    "ROAH": "那覇基地（那覇空港）",
    "RJFF": "福岡空港",
    "RJTT": "東京国際空港（羽田）",
    "RJAA": "成田国際空港",
    "RJBB": "関西国際空港",
    "RJOO": "大阪国際空港（伊丹）",
    "RJFA": "芦屋基地",
    "RJFT": "熊本空港",
    "RJFO": "大分空港",
    "RJFY": "鹿屋航空基地",
    "RJOP": "小松島航空基地",
    "RJTJ": "入間基地",
    "RJTU": "宇都宮飛行場",
    "RJAK": "霞ヶ浦駐屯地",
    "RJSO": "大湊航空基地",
    "RJST": "松島基地",
    "RJSI": "花巻空港",
}


@dataclass(slots=True)
class FaaApiConfig:
    """FAA External NOTAM API の接続設定。"""

    base_url: str = "https://external-api.faa.gov/notamapi/v1/notams"
    client_id: str = ""
    client_secret: str = ""
    page_size: int = 100


@dataclass(slots=True)
class HttpJsonConfig:
    """汎用HTTP JSON取得設定。"""

    url_template: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class NotamTokyoConfig:
    """notam.tokyo（公開HTML・SWIMベース参考データ）取得設定。"""

    base_url: str = "https://notam.tokyo"
    user_agent: str = "notam-discord-notifier/0.2 (+local-monitoring; hourly-check)"
    timeout_seconds: int = 15
    min_interval_seconds: float = 2.0
    max_retries: int = 2


@dataclass(slots=True)
class SkyinfoConfig:
    """skyInfo.jp の map_notam.html 取得設定。"""

    base_url: str = "https://www.skyinfo.jp"
    referer: str = "https://www.skyinfo.jp/"
    user_agent: str = "Mozilla/5.0 (compatible; notam-discord-notifier/0.2)"
    bairitsu: str = "1"
    timeout_seconds: int = 15
    min_interval_seconds: float = 1.5
    max_retries: int = 2


@dataclass(slots=True)
class AppConfig:
    """アプリケーション全体の設定。"""

    icao: str = "RJAH"
    source: str = "skyinfo"
    mock_file: str = "samples/rjah_initial.json"
    state_file: str = "data/state.json"
    interval_seconds: int = 3600
    baseline_on_switch: bool = True
    discord_webhook_url: str = ""
    discord_webhooks_by_icao: dict[str, str] = field(default_factory=dict)
    timezone: str = "Asia/Tokyo"
    airfields: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_AIRFIELD_NAMES))
    faa_api: FaaApiConfig = field(default_factory=FaaApiConfig)
    http_json: HttpJsonConfig = field(default_factory=HttpJsonConfig)
    notam_tokyo: NotamTokyoConfig = field(default_factory=NotamTokyoConfig)
    skyinfo: SkyinfoConfig = field(default_factory=SkyinfoConfig)

    def get_airfield_display_name(self, icao: str) -> str:
        """ICAOコードに対応する日本語基地名（またはコード）を返す。"""
        code = icao.upper().strip()
        name = self.airfields.get(code)
        if name:
            return f"{name} [{code}]"
        return code

    def get_webhook_url_for_icao(self, icao: str) -> str:
        """空港コードに対応するWebhook URLを返す（未設定時は既定URLにフォールバック）。"""
        code = icao.upper().strip()
        custom = self.discord_webhooks_by_icao.get(code, "").strip()
        if custom:
            return custom
        return self.discord_webhook_url.strip()


def load_dotenv_file(dotenv_path: Path) -> None:
    """外部ライブラリなしで簡易 .env ファイルを読み込む（既存の環境変数は上書きしない）。"""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_config(
    config_path: str | Path | None = None,
    dotenv_path: str | Path | None = ".env",
) -> AppConfig:
    """config.json・.env・環境変数から設定を読み込む。"""
    if dotenv_path is not None:
        load_dotenv_file(Path(dotenv_path))

    raw_data: dict[str, Any] = {}
    if config_path is not None:
        path = Path(config_path)
        if path.is_file():
            raw_data = json.loads(path.read_text(encoding="utf-8"))

    merged_airfields = dict(DEFAULT_AIRFIELD_NAMES)
    if isinstance(raw_data.get("airfields"), dict):
        for k, v in raw_data["airfields"].items():
            merged_airfields[str(k).upper().strip()] = str(v)

    faa_raw = raw_data.get("faa_api") if isinstance(raw_data.get("faa_api"), dict) else {}
    http_raw = raw_data.get("http_json") if isinstance(raw_data.get("http_json"), dict) else {}
    tokyo_raw = raw_data.get("notam_tokyo") if isinstance(raw_data.get("notam_tokyo"), dict) else {}

    faa_config = FaaApiConfig(
        base_url=os.getenv("FAA_API_BASE_URL", str(faa_raw.get("base_url", "https://external-api.faa.gov/notamapi/v1/notams"))),
        client_id=os.getenv("FAA_CLIENT_ID", str(faa_raw.get("client_id", ""))),
        client_secret=os.getenv("FAA_CLIENT_SECRET", str(faa_raw.get("client_secret", ""))),
        page_size=int(os.getenv("FAA_PAGE_SIZE", str(faa_raw.get("page_size", 100)))),
    )

    http_headers = dict(http_raw.get("headers", {})) if isinstance(http_raw.get("headers"), dict) else {}
    http_config = HttpJsonConfig(
        url_template=os.getenv("NOTAM_HTTP_URL", str(http_raw.get("url_template", ""))),
        headers=http_headers,
    )

    tokyo_config = NotamTokyoConfig(
        base_url=os.getenv("NOTAM_TOKYO_BASE_URL", str(tokyo_raw.get("base_url", "https://notam.tokyo"))).rstrip("/"),
        user_agent=os.getenv(
            "NOTAM_TOKYO_USER_AGENT",
            str(tokyo_raw.get("user_agent", "notam-discord-notifier/0.2 (+local-monitoring; hourly-check)")),
        ),
        timeout_seconds=int(os.getenv("NOTAM_TOKYO_TIMEOUT", str(tokyo_raw.get("timeout_seconds", 15)))),
        min_interval_seconds=float(os.getenv("NOTAM_TOKYO_MIN_INTERVAL", str(tokyo_raw.get("min_interval_seconds", 2.0)))),
        max_retries=int(os.getenv("NOTAM_TOKYO_MAX_RETRIES", str(tokyo_raw.get("max_retries", 2)))),
    )

    skyinfo_raw = raw_data.get("skyinfo") if isinstance(raw_data.get("skyinfo"), dict) else {}
    skyinfo_config = SkyinfoConfig(
        base_url=os.getenv("SKYINFO_BASE_URL", str(skyinfo_raw.get("base_url", "https://www.skyinfo.jp"))).rstrip("/"),
        referer=os.getenv("SKYINFO_REFERER", str(skyinfo_raw.get("referer", "https://www.skyinfo.jp/"))),
        user_agent=os.getenv(
            "SKYINFO_USER_AGENT",
            str(skyinfo_raw.get("user_agent", "Mozilla/5.0 (compatible; notam-discord-notifier/0.2)")),
        ),
        bairitsu=os.getenv("SKYINFO_BAIRITSU", str(skyinfo_raw.get("bairitsu", "1"))),
        timeout_seconds=int(os.getenv("SKYINFO_TIMEOUT", str(skyinfo_raw.get("timeout_seconds", 15)))),
        min_interval_seconds=float(os.getenv("SKYINFO_MIN_INTERVAL", str(skyinfo_raw.get("min_interval_seconds", 1.5)))),
        max_retries=int(os.getenv("SKYINFO_MAX_RETRIES", str(skyinfo_raw.get("max_retries", 2)))),
    )

    webhooks_by_icao: dict[str, str] = {}
    raw_webhooks = raw_data.get("discord_webhooks_by_icao")
    if isinstance(raw_webhooks, dict):
        for k, v in raw_webhooks.items():
            code = str(k).upper().strip()
            url = str(v).strip()
            if code and url:
                webhooks_by_icao[code] = url

    # 環境変数 DISCORD_WEBHOOK_URL_RJAH 等でも上書き可能にする
    for env_key, env_val in os.environ.items():
        if env_key.startswith("DISCORD_WEBHOOK_URL_") and env_val.strip():
            code = env_key[len("DISCORD_WEBHOOK_URL_") :].upper().strip()
            if code:
                webhooks_by_icao[code] = env_val.strip()

    icao = os.getenv("NOTAM_ICAO", str(raw_data.get("icao", "RJAH"))).upper().strip()
    source = os.getenv("NOTAM_SOURCE", str(raw_data.get("source", "skyinfo"))).strip()
    mock_file = os.getenv("NOTAM_MOCK_FILE", str(raw_data.get("mock_file", "samples/rjah_initial.json")))
    state_file = os.getenv("NOTAM_STATE_FILE", str(raw_data.get("state_file", "data/state.json")))
    interval_seconds = int(os.getenv("NOTAM_INTERVAL_SECONDS", str(raw_data.get("interval_seconds", 3600))))
    baseline_on_switch = _parse_bool_env(
        "NOTAM_BASELINE_ON_SWITCH",
        bool(raw_data.get("baseline_on_switch", True)),
    )
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", str(raw_data.get("discord_webhook_url", ""))).strip()
    timezone = os.getenv("NOTAM_TIMEZONE", str(raw_data.get("timezone", "Asia/Tokyo"))).strip()

    return AppConfig(
        icao=icao,
        source=source,
        mock_file=mock_file,
        state_file=state_file,
        interval_seconds=interval_seconds,
        baseline_on_switch=baseline_on_switch,
        discord_webhook_url=webhook_url,
        discord_webhooks_by_icao=webhooks_by_icao,
        timezone=timezone,
        airfields=merged_airfields,
        faa_api=faa_config,
        http_json=http_config,
        notam_tokyo=tokyo_config,
        skyinfo=skyinfo_config,
    )