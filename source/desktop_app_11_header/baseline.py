"""第十轮开发（ROUND-10）统一基线加载器与打包/源码双态模块核验入口。

双态保证：
1. 源码运行态：将 desktop_app/patched_baseline 置顶插入 sys.path，确保加载第三轮修复版
   desktop_core 与 project_store，兼容 docs/round-10/check_staging.py 全部正反例检查；
2. 打包运行态（macOS .app / Windows onedir）：严格核验 desktop_core 与 project_store
   位于只读应用包根内，且同时核验第三轮两项核心补丁的实际实现特征（会话隔离守卫与
   publish_temp_file_exclusive 防覆盖原子发布），禁止混装或退回未修复模块。
"""

from __future__ import annotations

import inspect
from pathlib import Path
import sys
import unittest

from .runtime_env import get_bundle_root, is_packaged

REPO_ROOT = Path(__file__).resolve().parents[1]
PATCHED_BASELINE_DIR = REPO_ROOT / "desktop_app" / "patched_baseline"


def activate_patched_baseline() -> dict[str, str]:
    """确保修复后基线模块优先可导入（支持源码态与打包态）。"""
    if is_packaged():
        bundle_root = get_bundle_root()
        bundle_str = str(bundle_root)
        if bundle_str not in sys.path:
            sys.path.insert(0, bundle_str)
        return {
            "mode": "packaged",
            "patched_baseline": bundle_str,
            "repo_root": bundle_str,
        }

    if not PATCHED_BASELINE_DIR.is_dir():
        raise RuntimeError(f"缺少修复后基线目录：{PATCHED_BASELINE_DIR}")

    patched_str = str(PATCHED_BASELINE_DIR)
    repo_str = str(REPO_ROOT)

    if patched_str in sys.path:
        sys.path.remove(patched_str)
    sys.path.insert(0, patched_str)

    if repo_str not in sys.path:
        sys.path.append(repo_str)

    return {
        "mode": "source",
        "patched_baseline": patched_str,
        "repo_root": repo_str,
    }


def _verify_patched_behavior(dc_service: object, ps_db: object) -> None:
    """除路径外，进一步校验第三轮两项补丁的真实实现与行为特征，防止打包混入未修复版本。"""
    # 1. project_store.db 必须包含独占防覆盖原子发布函数
    pub_fn = getattr(ps_db, "publish_temp_file_exclusive", None)
    if not callable(pub_fn):
        raise RuntimeError("project_store.db 缺少第三轮同名防覆盖补丁（publish_temp_file_exclusive）")

    # 2. desktop_core.service 必须包含跨项目会话隔离守卫（session_token / workspace_session_changed）
    svc_cls = getattr(dc_service, "DefenseWorkspaceService", None)
    if svc_cls is None:
        raise RuntimeError("desktop_core.service 缺少 DefenseWorkspaceService 定义")
    save_fn = getattr(svc_cls, "save_new_revision", None)
    if save_fn is None:
        raise RuntimeError("desktop_core.service 缺少 save_new_revision 方法")
    try:
        src = inspect.getsource(save_fn) if save_fn is not None else ""
    except OSError:
        # 若仅保留字节码（.pyc），回退检查对象初始化与关键代码常量
        src = ""
    if src:
        if "workspace_session_changed" not in src or "_session_token" not in src:
            raise RuntimeError("desktop_core.service 未包含第三轮跨项目会话隔离补丁")
    else:
        consts = getattr(getattr(save_fn, "__code__", None), "co_consts", ()) or ()
        names = getattr(getattr(save_fn, "__code__", None), "co_names", ()) or ()
        if "workspace_session_changed" not in consts or "_session_token" not in names:
            raise RuntimeError("desktop_core.service 字节码未包含第三轮跨项目会话隔离补丁")


def verify_baseline_active() -> dict[str, str]:
    """核验当前进程实际加载的 desktop_core、project_store 路径与补丁身份。"""
    activate_patched_baseline()
    import desktop_core
    import desktop_core.service as dc_service
    import project_store
    import project_store.db as ps_db

    dc_file = Path(dc_service.__file__).resolve()
    ps_file = Path(ps_db.__file__).resolve()

    if is_packaged():
        base = get_bundle_root().resolve()
        if base not in dc_file.parents:
            raise RuntimeError(f"打包态 desktop_core.service 脱离只读应用包：{dc_file}")
        if base not in ps_file.parents:
            raise RuntimeError(f"打包态 project_store.db 脱离只读应用包：{ps_file}")
    else:
        base = PATCHED_BASELINE_DIR.resolve()
        if base not in dc_file.parents:
            raise RuntimeError(
                f"desktop_core.service 未加载修复副本：{dc_file}（预期位于 {base} 下）"
            )
        if base not in ps_file.parents:
            raise RuntimeError(
                f"project_store.db 未加载修复副本：{ps_file}（预期位于 {base} 下）"
            )

    _verify_patched_behavior(dc_service, ps_db)

    return {
        "desktop_core": str(Path(desktop_core.__file__).resolve()),
        "desktop_core_service": str(dc_file),
        "project_store": str(Path(project_store.__file__).resolve()),
        "project_store_db": str(ps_file),
    }


def verify_round10_runtime_paths() -> dict[str, str]:
    """核验第十轮运行态实际加载的控制器、求解器、学院存储、结果存储、底层存储与业务服务路径。"""
    base_info = verify_baseline_active()
    from . import bridge as r10_bridge
    from .college_rules import solver as r10_solver, storage as r10_storage
    from .results_flow import storage as r10_rf_storage

    r10_root = Path(__file__).resolve().parent
    ctrl_file = Path(r10_bridge.__file__).resolve()
    solver_file = Path(r10_solver.__file__).resolve()
    cstore_file = Path(r10_storage.__file__).resolve()
    rf_file = Path(r10_rf_storage.__file__).resolve()
    if (
        r10_root not in ctrl_file.parents
        or r10_root not in solver_file.parents
        or r10_root not in cstore_file.parents
        or r10_root not in rf_file.parents
    ):
        raise RuntimeError(f"第十轮运行模块路径异常：{ctrl_file}, {solver_file}, {cstore_file}, {rf_file}")

    return {
        **base_info,
        "round10_controller": str(ctrl_file),
        "round10_solver": str(solver_file),
        "round10_college_storage": str(cstore_file),
        "round10_result_storage": str(rf_file),
        "round9_controller": str(ctrl_file),
        "round9_solver": str(solver_file),
        "round9_college_storage": str(cstore_file),
        "round9_result_storage": str(rf_file),
        "round8_controller": str(ctrl_file),
        "round8_college_storage": str(cstore_file),
        "round8_result_storage": str(rf_file),
        "round7_controller": str(ctrl_file),
        "round7_college_storage": str(cstore_file),
        "round7_result_storage": str(rf_file),
        "round6_controller": str(ctrl_file),
        "round6_college_storage": str(cstore_file),
    }


verify_round9_runtime_paths = verify_round10_runtime_paths
verify_round8_runtime_paths = verify_round10_runtime_paths
verify_round7_runtime_paths = verify_round10_runtime_paths
verify_round6_runtime_paths = verify_round10_runtime_paths


def run_patched_baseline_regression() -> tuple[int, int, dict[str, tuple[int, int]]]:
    """运行全部历史模块回归测试（前九轮 12 套件合计 288 项）。"""
    verify_baseline_active()
    suites_spec = [
        (
            "desktop_core (patched)",
            PATCHED_BASELINE_DIR / "desktop_core" / "tests",
            PATCHED_BASELINE_DIR,
        ),
        (
            "project_store (patched)",
            PATCHED_BASELINE_DIR / "project_store" / "tests",
            PATCHED_BASELINE_DIR,
        ),
        ("engine", REPO_ROOT / "engine" / "tests", REPO_ROOT),
        ("project_history", REPO_ROOT / "project_history", REPO_ROOT),
        ("audit", REPO_ROOT / "audit" / "tests", REPO_ROOT),
        ("desktop_app (R4)", REPO_ROOT / "desktop_app" / "tests", REPO_ROOT),
        ("desktop_app_4b (R4B)", REPO_ROOT / "desktop_app_4b" / "tests", REPO_ROOT),
        ("desktop_app_5 (R5)", REPO_ROOT / "desktop_app_5" / "tests", REPO_ROOT),
        ("desktop_app_6 (R6)", REPO_ROOT / "desktop_app_6" / "tests", REPO_ROOT / "desktop_app_6" / "tests"),
        ("desktop_app_7 (R7)", REPO_ROOT / "desktop_app_7" / "tests", REPO_ROOT / "desktop_app_7" / "tests"),
        ("desktop_app_8 (R8)", REPO_ROOT / "desktop_app_8" / "tests", REPO_ROOT / "desktop_app_8" / "tests"),
        ("desktop_app_9 (R9)", REPO_ROOT / "desktop_app_9" / "tests", REPO_ROOT / "desktop_app_9" / "tests"),
    ]
    total_run = 0
    total_failed = 0
    breakdown: dict[str, tuple[int, int]] = {}
    runner = unittest.TextTestRunner(verbosity=1)
    for label, start_dir, top_dir in suites_spec:
        # 隔离无 __init__.py 的历史测试目录，防止同名 test_* 模块跨套件冲突
        for mod_name in list(sys.modules):
            if mod_name.startswith("test_"):
                sys.modules.pop(mod_name, None)
        loader = unittest.TestLoader()
        suite = loader.discover(
            start_dir=str(start_dir),
            pattern="test_*.py",
            top_level_dir=str(top_dir),
        )
        res = runner.run(suite)
        failed = len(res.failures) + len(res.errors)
        total_run += res.testsRun
        total_failed += failed
        breakdown[label] = (res.testsRun, failed)
    return total_run, total_failed, breakdown


if __name__ == "__main__":
    info = verify_round10_runtime_paths()
    print("第十轮运行路径校验通过：")
    for k, v in info.items():
        print(f"  {k}: {v}")
    run_cnt, fail_cnt, detail = run_patched_baseline_regression()
    for lbl, (r_cnt, f_cnt) in detail.items():
        print(f"  [{lbl}] {r_cnt} 项运行，{f_cnt} 项失败")
    print(f"历史回归汇总：{run_cnt} 项运行，{fail_cnt} 项失败")
    sys.exit(0 if fail_cnt == 0 else 1)
