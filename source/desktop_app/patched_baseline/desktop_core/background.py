"""P1 后台排组任务适配器（按需短命线程、可控取消、过期结果自动丢弃，无常驻进程）。

设计要点：
1. 不绑定任何 UI 框架（PySide6 / Tkinter / Electron 均可通过 on_finished 回调或 handle.wait 接入）。
2. 不启动常驻线程池或后台守护服务：每次排组按需启动单个短命工作线程，结束即退出。
3. 发起时冻结 (session_token, project_id, base_rev, input_seq, input_fingerprint)；
   若期间被显式取消、或工作区发生了编辑/切换项目/关闭窗口，返回后自动忽略过期结果。
4. 支持在受控测试中通过自定义 solver_fn（使用 threading.Event 屏障，零 sleep）精确验证时序竞争。
"""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any, Callable
import uuid

from engine.models import SolveResult
from engine.solver import solve_from_dict

from .errors import ErrorCode, ServiceError
from .models import PreviewBinding, SolvePreviewOutcome
from .service import DefenseWorkspaceService

SolverCallable = Callable[[dict[str, Any], float | None], SolveResult | dict[str, Any]]


@dataclass(frozen=True)
class BackgroundJobEvent:
    """后台排组任务完成或被忽略时的结构化事件。"""

    job_id: str
    status: str  # "applied" | "ignored_cancelled" | "ignored_stale" | "failed"
    applied: bool
    outcome: SolvePreviewOutcome | None = None
    error: ServiceError | None = None


class BackgroundSolveHandle:
    """单次后台排组任务句柄（支持取消、确定性等待与读取最终事件）。"""

    def __init__(self, job_id: str, binding: PreviewBinding) -> None:
        self.job_id = job_id
        self.binding = binding
        self._cancel_event = threading.Event()
        self._done_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._event: BackgroundJobEvent | None = None

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    @property
    def is_done(self) -> bool:
        return self._done_event.is_set()

    def cancel(self) -> None:
        self._cancel_event.set()

    def wait(self, timeout: float | None = None) -> BackgroundJobEvent | None:
        """确定性等待后台任务结束（测试与同步桥接使用，无需 sleep）。"""
        self._done_event.wait(timeout=timeout)
        if self._thread is not None and self._done_event.is_set():
            self._thread.join(timeout=timeout)
        return self._event

    def _finish(self, event: BackgroundJobEvent) -> None:
        self._event = event
        self._done_event.set()


class BackgroundSolveController:
    """为 DefenseWorkspaceService 提供取消与过期结果保护的后台排组控制器。"""

    def __init__(
        self,
        service: DefenseWorkspaceService,
        *,
        solver_fn: SolverCallable | None = None,
    ) -> None:
        self._service = service
        self._solver_fn: SolverCallable = (
            solver_fn
            if solver_fn is not None
            else (lambda data, timeout: solve_from_dict(data, timeout_seconds=timeout))
        )
        self._lock = threading.Lock()
        self._active_handle: BackgroundSolveHandle | None = None
        # 注册取消钩子：当工作区关闭、放弃修改、打开其他项目或新建草稿时自动取消在途任务
        self._service.register_cancel_hook(self.cancel_active)

    def cancel_active(self) -> bool:
        """取消当前正在执行的后台排组任务（若存在返回 True）。"""
        with self._lock:
            if self._active_handle is not None and not self._active_handle.is_done:
                self._active_handle.cancel()
                return True
            return False

    def start_solve_preview(
        self,
        *,
        timeout_seconds: float | None = 30.0,
        on_finished: Callable[[BackgroundJobEvent], None] | None = None,
    ) -> BackgroundSolveHandle:
        """发起一次按需后台排组预览；若已有在途任务，先自动取消旧任务。"""
        binding, input_copy = self._service.prepare_solve_request()
        job_id = uuid.uuid4().hex
        handle = BackgroundSolveHandle(job_id=job_id, binding=binding)

        with self._lock:
            if self._active_handle is not None and not self._active_handle.is_done:
                self._active_handle.cancel()
            self._active_handle = handle

        def _worker() -> None:
            t0 = time.perf_counter()
            try:
                raw_result = self._solver_fn(input_copy, timeout_seconds)
            except Exception as exc:
                if handle.is_cancelled:
                    ev = BackgroundJobEvent(
                        job_id=job_id,
                        status="ignored_cancelled",
                        applied=False,
                        error=ServiceError(
                            ErrorCode.SOLVE_CANCELLED,
                            "排组任务已取消，已忽略后台结果",
                        ),
                    )
                else:
                    ev = BackgroundJobEvent(
                        job_id=job_id,
                        status="failed",
                        applied=False,
                        error=ServiceError(
                            ErrorCode.SOLVE_UNKNOWN,
                            f"后台排组执行异常：{exc}",
                        ),
                    )
                self._complete_handle(handle, ev, on_finished)
                return

            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            # 1. 若任务已被显式取消（或切换项目/关窗口触发取消钩子），直接丢弃
            if handle.is_cancelled:
                ev = BackgroundJobEvent(
                    job_id=job_id,
                    status="ignored_cancelled",
                    applied=False,
                    error=ServiceError(
                        ErrorCode.SOLVE_CANCELLED,
                        "排组任务已取消，已忽略后台结果",
                    ),
                )
                self._complete_handle(handle, ev, on_finished)
                return

            # 2. 尝试通过服务层严格绑定校验应用预览
            try:
                outcome = self._service.apply_solve_preview(
                    binding,
                    raw_result,
                    elapsed_ms=elapsed_ms,
                )
            except ServiceError as exc:
                # 即使求解失败，如果恰好此时任务已被取消，也按取消忽略
                if handle.is_cancelled:
                    ev = BackgroundJobEvent(
                        job_id=job_id,
                        status="ignored_cancelled",
                        applied=False,
                        error=ServiceError(
                            ErrorCode.SOLVE_CANCELLED,
                            "排组任务已取消，已忽略后台结果",
                        ),
                    )
                else:
                    ev = BackgroundJobEvent(
                        job_id=job_id,
                        status="failed",
                        applied=False,
                        error=exc,
                    )
                self._complete_handle(handle, ev, on_finished)
                return

            if not outcome.applied:
                ev = BackgroundJobEvent(
                    job_id=job_id,
                    status="ignored_stale",
                    applied=False,
                    outcome=outcome,
                    error=ServiceError(ErrorCode.STALE_PREVIEW, outcome.message),
                )
            else:
                ev = BackgroundJobEvent(
                    job_id=job_id,
                    status="applied",
                    applied=True,
                    outcome=outcome,
                )
            self._complete_handle(handle, ev, on_finished)

        thread = threading.Thread(
            target=_worker,
            name=f"desktop-core-solve-{job_id[:8]}",
            daemon=False,
        )
        handle._thread = thread
        thread.start()
        return handle

    def _complete_handle(
        self,
        handle: BackgroundSolveHandle,
        event: BackgroundJobEvent,
        on_finished: Callable[[BackgroundJobEvent], None] | None,
    ) -> None:
        with self._lock:
            if self._active_handle is handle:
                self._active_handle = None
        handle._finish(event)
        if on_finished is not None:
            on_finished(event)
