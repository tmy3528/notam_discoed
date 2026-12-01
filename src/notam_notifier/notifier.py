"""Discord Webhook 通知送信モジュール。"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


class DiscordNotifyError(RuntimeError):
    """Discord Webhook 送信時のエラー。"""


class DiscordNotifier:
    """Discord Webhook へペイロードを送信するクライアント。"""

    def __init__(
        self,
        webhook_url: str,
        dry_run: bool = False,
        timeout: int = 15,
        max_retries: int = 3,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.dry_run = dry_run
        self.timeout = timeout
        self.max_retries = max_retries

    def send_payloads(
        self,
        payloads: list[dict[str, Any]],
        webhook_url: str | None = None,
        label: str | None = None,
    ) -> int:
        """ペイロード一覧を順番に送信する。0件の場合は何も送信せず 0 を返す。"""
        if not payloads:
            return 0

        target_url = (webhook_url if webhook_url is not None else self.webhook_url).strip()

        if self.dry_run:
            tag = f" [{label}]" if label else ""
            for idx, payload in enumerate(payloads, start=1):
                print(f"[DRY-RUN]{tag} Discord通知ペイロード ({idx}/{len(payloads)}):")
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return len(payloads)

        if not target_url:
            raise DiscordNotifyError(
                "DISCORD_WEBHOOK_URL が未設定です。環境変数・config.json・--webhook-url のいずれかで指定してください。"
            )

        sent = 0
        for payload in payloads:
            self._post_with_retry(payload, target_url=target_url)
            sent += 1
        return sent

    def _post_with_retry(self, payload: dict[str, Any], target_url: str) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        for attempt in range(1, self.max_retries + 1):
            req = urllib.request.Request(
                target_url,
                data=data,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "notam-discord-notifier/0.1",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if 200 <= resp.status < 300:
                        return
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After", "2")
                    try:
                        wait_sec = min(float(retry_after), 30.0)
                    except ValueError:
                        wait_sec = 2.0
                    time.sleep(wait_sec)
                    continue
                if 500 <= exc.code < 600 and attempt < self.max_retries:
                    time.sleep(2 ** (attempt - 1))
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise DiscordNotifyError(f"Discord Webhook HTTPエラー ({exc.code}): {detail[:300]}") from exc
            except urllib.error.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(2 ** (attempt - 1))
                    continue
                raise DiscordNotifyError(f"Discord Webhook 接続エラー: {exc.reason}") from exc