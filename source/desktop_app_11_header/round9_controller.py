"""第九轮（ROUND-09）桌面业务控制器：
继承第八轮全部能力，承接全学年闭环、所有权安全恢复、求解超时与确定无解严格区分以及高规模压力稳定性修复。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .round8_controller import Round8DesktopController


class Round9DesktopController(Round8DesktopController):
    """第九轮完整桌面业务控制器。"""

    def __init__(
        self,
        dialog_provider: Any = None,
        *,
        registry_path: str | Path | None = None,
    ) -> None:
        super().__init__(dialog_provider=dialog_provider, registry_path=registry_path)
