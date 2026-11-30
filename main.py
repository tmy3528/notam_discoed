"""notam-discord-notifier の直接実行エントリーポイント。"""

from __future__ import annotations

import sys
from pathlib import Path

# src/ 配下を import パスに追加してインストール不要で実行可能にする
_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from notam_notifier.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
