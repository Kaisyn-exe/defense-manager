"""第十轮（ROUND-10）桌面业务控制器：
继承第九轮全部能力，接入只读资源核验、用户数据目录隔离与脱敏诊断报告。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .diagnostics import collect_sanitized_diagnostics
from .round9_controller import Round9DesktopController


class Round10DesktopController(Round9DesktopController):
    """第十轮完整桌面业务控制器。"""

    def __init__(
        self,
        dialog_provider: Any = None,
        *,
        registry_path: str | Path | None = None,
    ) -> None:
        super().__init__(dialog_provider=dialog_provider, registry_path=registry_path)

    def get_diagnostics_report(self) -> dict[str, Any]:
        return {"ok": True, "diagnostics": collect_sanitized_diagnostics()}
