"""第六轮（ROUND-06）学院 Excel 导入、分发与导出核验桌面应用独立开发副本。

基于第五轮补充修复验收通过的 desktop_app_5 建立，
持续复用 desktop_app/patched_baseline 第三轮补丁基线，
不覆盖前序任何模块与开发副本。
"""

from .baseline import activate_patched_baseline, verify_baseline_active

__all__ = ["activate_patched_baseline", "verify_baseline_active"]
