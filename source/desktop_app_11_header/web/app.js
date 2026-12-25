/* ROUND-10 E 方案答辩助手桌面前端（纯安全 DOM 渲染：仅 createElement 与 textContent，无硬编码专业） */
(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICON_PATHS = {
    plus: "M12 5v14 M5 12h14",
    users: "M15 8a4 4 0 1 1-8 0a4 4 0 1 1 8 0 M3 21v-2q0-4 8-4t8 4v2 M18 5q6 3 0 6 M20 15q3 1 3 5",
    board: "M3 4h18v13H3z M8 21h8 M12 17v4 M7 9h10 M7 12h6",
    groups: "M4 4h6v6H4z M14 14h6v6h-6z M7 10v7h7 M10 7h7v7",
    results: "M9 11l3 3L20 6 M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9",
    history: "M3 12a9 9 0 1 1 3 7 M3 5v7h6 M12 7v6l4 2",
    export: "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
    archive: "M3 5h18v4H3z M5 9v10h14V9 M9 13h6",
    search: "M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0 M15 15l6 6",
    chevronRight: "M9 6l6 6-6 6",
    chevronLeft: "M14 6l-6 6 6 6",
    warn: "M12 3l10 17H2z M12 9v4 M12 16v.3",
    sidebar: "M3 5h18v14H3z M10 5v14 M5.5 9h2 M5.5 12h2",
    folder: "M3 6q0-2 2-2h5l2 3h8q1 0 1 2v10H3z",
    undo: "M9 14L4 9l5-5 M4 9h10.5a5.5 5.5 0 0 1 0 11H11",
    redo: "M15 14l5-5-5-5 M20 9H9.5a5.5 5.5 0 0 0 0 11H13",
  };

  const CONSTRAINT_LABELS = {
    must_same_group: "必须同组",
    forbid_same_group: "禁止同组",
    member_only: "只能任组员",
    must_chair: "必须任组长",
  };

  const STATUS_LABELS = {
    formal: "正式参评",
    reserve: "预备教师",
    inactive: "不参评",
  };

  function makeIcon(name, extraClass) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", extraClass ? "icon " + extraClass : "icon");
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", ICON_PATHS[name] || "");
    svg.appendChild(path);
    return svg;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  const ui = {
    state: null,
    nav: "groups", // groups | students | teachers | history | export
    teachersTab: "groups", // groups | roster | constraints | majors
    viewMode: "list", // list | grid
    onlyConflicts: false,
    teacherFilter: "all",
    searchQuery: "",
    selectedGroupId: null,
    sidebarCollapsed: false,
    notice: null,
    // 手动换组 / 互换临时浮层状态
    manualPopover: null, // { studentId, mode: 'move'|'swap', step: 'pick'|'preview', targets, candidates, targetGroupFilter, query, onlyAllowed, preview, loading, error, fingerprint }
    // 拖拽进行中状态（平时为 null，不渲染拖放停靠栏）
    drag: null, // { studentId, studentName, sourceGroupId, fingerprint, overGroupId }
    popover: null, // joint_solve | teacher_groups | conflict_list
    trial: null,
    trialPollTimer: null,
    modal: null,
    lastDiffReport: null,
    // 第六轮：导出中心勾选状态与导入向导状态（不污染基础视图状态）
    exportForm: {
      initializedForStage: "",
      selectedTemplates: [],
      styleMode: "college",
      scope: "all",
      groupId: "",
      pageBreakByGroup: true,
      splitLongGroups: false,
      includeReserveTeachers: true,
      studentIncludeAdvisor: true,
      allowPartialPublish: false,
      lastBundle: null,
    },
    // 第七轮：答辩结果核对与下一轮流转页面状态（默认优先看异常）
    results: {
      matrixData: null,
      loading: false,
      filter: "attention", // attention | all | unconfirmed | authorized | participate
      selectedStudentId: null,
      checkedIds: new Set(),
      drawerDraft: null,
    },
    // 第八轮：历届项目管理、交接与恢复页面状态
    archive: {
      items: [],
      cohorts: [],
      total: 0,
      loading: false,
      cohortFilter: "",
      stageFilter: "",
      roundFilter: "",
      query: "",
      includeArchived: true,
      selectedEntryIds: new Set(),
    },
    busy: false,
  };

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function setNotice(text, type) {
    ui.notice = text ? { text: String(text), type: type || "info" } : null;
  }

  function clearTrialPolling() {
    if (ui.trialPollTimer) {
      clearTimeout(ui.trialPollTimer);
      ui.trialPollTimer = null;
    }
  }

  async function refreshState() {
    const bridge = api();
    if (!bridge) return;
    const res = await bridge.get_state();
    if (res && res.ok) {
      ui.state = res.state;
      if (!ui.state.is_open) {
        ui.selectedGroupId = null;
        ui.popover = null;
        ui.manualPopover = null;
        ui.drag = null;
        ui.trial = null;
      } else if (ui.selectedGroupId) {
        const exists = ui.state.groups.some((g) => g.id === ui.selectedGroupId);
        if (!exists) ui.selectedGroupId = null;
      }
      render();
    }
  }

  function applyStateResponse(res, fallbackMsg, opts) {
    if (!res) return false;
    if (!res.ok) {
      setNotice(res.message || "操作失败", "error");
      render();
      return false;
    }
    if (res.cancelled) {
      render();
      return false;
    }
    if (res.state) ui.state = res.state;
    if (opts && opts.clearNotice) {
      ui.notice = null;
    }
    if (res.notice) setNotice(res.notice, "info");
    else if (fallbackMsg) setNotice(fallbackMsg, "info");
    render();
    return true;
  }

  function hasUnsavedResultDraft() {
    return Boolean(ui.state && ui.state.is_open && ui.state.round7 && ui.state.round7.dirty);
  }

  function guardDirty(onProceed) {
    const grpDirty = Boolean(ui.state && ui.state.is_open && ui.state.status.dirty);
    const resDirty = hasUnsavedResultDraft();
    if (grpDirty || resDirty) {
      ui.modal = {
        kind: "dirty",
        grpDirty: grpDirty,
        resDirty: resDirty,
        onProceed: onProceed,
      };
      render();
      return;
    }
    onProceed(false, false);
  }

  // ------------------------------------------------------------------
  // 第五轮核心交互：手动换组、双人互换、锁定、撤销与重做、拖拽落点
  // ------------------------------------------------------------------

  async function openManualPopover(studentId, initialMode) {
    const bridge = api();
    if (!bridge || !ui.state || !ui.state.is_open) return;
    if (!ui.state.manual.can_manual_adjust) {
      setNotice(ui.state.manual.disabled_reason || "当前不可手动调组", "error");
      render();
      return;
    }
    ui.popover = null;
    ui.drag = null;
    ui.manualPopover = {
      studentId: String(studentId),
      mode: initialMode || "move",
      step: "pick",
      targets: [],
      candidates: [],
      targetGroupFilter: "",
      query: "",
      onlyAllowed: false,
      preview: null,
      loading: true,
      error: "",
      fingerprint: ui.state.manual.state_fingerprint,
    };
    render();
    await loadManualPickerData();
  }

  async function loadManualPickerData() {
    const bridge = api();
    const mp = ui.manualPopover;
    if (!bridge || !mp) return;
    mp.loading = true;
    mp.error = "";
    render();
    if (mp.mode === "move") {
      const res = await bridge.list_move_targets(mp.studentId);
      if (!ui.manualPopover || ui.manualPopover.studentId !== mp.studentId) return;
      mp.loading = false;
      if (res && res.ok) {
        mp.targets = res.targets || [];
        mp.fingerprint = res.state_fingerprint || mp.fingerprint;
      } else {
        mp.error = (res && res.message) || "读取目标组失败";
      }
    } else {
      const res = await bridge.list_swap_candidates(
        mp.studentId,
        mp.targetGroupFilter || null,
        mp.query || "",
        Boolean(mp.onlyAllowed)
      );
      if (!ui.manualPopover || ui.manualPopover.studentId !== mp.studentId) return;
      mp.loading = false;
      if (res && res.ok) {
        mp.candidates = res.candidates || [];
        mp.fingerprint = res.state_fingerprint || mp.fingerprint;
      } else {
        mp.error = (res && res.message) || "读取可互换学生失败";
      }
    }
    render();
  }

  async function triggerMovePreview(studentId, targetGroupId, expectedFp) {
    const bridge = api();
    if (!bridge) return;
    if (!ui.manualPopover) {
      ui.manualPopover = {
        studentId: String(studentId),
        mode: "move",
        step: "preview",
        targets: [],
        candidates: [],
        targetGroupFilter: "",
        query: "",
        onlyAllowed: false,
        preview: null,
        loading: true,
        error: "",
        fingerprint: expectedFp || (ui.state && ui.state.manual.state_fingerprint) || "",
      };
    } else {
      ui.manualPopover.mode = "move";
      ui.manualPopover.step = "preview";
      ui.manualPopover.loading = true;
      ui.manualPopover.error = "";
    }
    render();

    const res = await bridge.preview_manual_move(
      String(studentId),
      String(targetGroupId),
      expectedFp || ui.manualPopover.fingerprint || null
    );
    if (!ui.manualPopover) return;
    ui.manualPopover.loading = false;
    if (!res || !res.ok) {
      ui.manualPopover.preview = null;
      ui.manualPopover.error = (res && res.message) || "预览失败";
    } else {
      ui.manualPopover.preview = res.preview;
    }
    render();
  }

  async function triggerSwapPreview(studentAId, studentBId, expectedFp) {
    const bridge = api();
    if (!bridge) return;
    if (!ui.manualPopover) {
      ui.manualPopover = {
        studentId: String(studentAId),
        mode: "swap",
        step: "preview",
        targets: [],
        candidates: [],
        targetGroupFilter: "",
        query: "",
        onlyAllowed: false,
        preview: null,
        loading: true,
        error: "",
        fingerprint: expectedFp || (ui.state && ui.state.manual.state_fingerprint) || "",
      };
    } else {
      ui.manualPopover.mode = "swap";
      ui.manualPopover.step = "preview";
      ui.manualPopover.loading = true;
      ui.manualPopover.error = "";
    }
    render();

    const res = await bridge.preview_manual_swap(
      String(studentAId),
      String(studentBId),
      expectedFp || ui.manualPopover.fingerprint || null
    );
    if (!ui.manualPopover) return;
    ui.manualPopover.loading = false;
    if (!res || !res.ok) {
      ui.manualPopover.preview = null;
      ui.manualPopover.error = (res && res.message) || "互换预览失败";
    } else {
      ui.manualPopover.preview = res.preview;
    }
    render();
  }

  async function confirmManualAdjustment() {
    const bridge = api();
    const mp = ui.manualPopover;
    if (!bridge || !mp || !mp.preview || !mp.preview.preview_id || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.confirm_manual_preview(mp.preview.preview_id);
      if (res && res.ok) {
        ui.manualPopover = null;
        applyStateResponse(res, "已应用：" + (res.applied_label || "手动调整") + "（未保存）");
      } else {
        mp.error = (res && res.message) || "确认调整失败";
        render();
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function closeManualPopover() {
    const bridge = api();
    const pid =
      ui.manualPopover && ui.manualPopover.preview ? ui.manualPopover.preview.preview_id : null;
    ui.manualPopover = null;
    if (bridge && pid) {
      const res = await bridge.cancel_manual_preview(pid);
      if (res && res.ok && res.state) ui.state = res.state;
    }
    render();
  }

  async function handleToggleLock(student) {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.set_student_lock_manual(student.id, !Boolean(student.locked));
      applyStateResponse(res, null);
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function handleUndo() {
    const bridge = api();
    if (!bridge || ui.busy || !ui.state || !ui.state.manual.can_undo) return;
    ui.busy = true;
    render();
    try {
      ui.manualPopover = null;
      const res = await bridge.undo();
      applyStateResponse(res, null);
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function handleRedo() {
    const bridge = api();
    if (!bridge || ui.busy || !ui.state || !ui.state.manual.can_redo) return;
    ui.busy = true;
    render();
    try {
      ui.manualPopover = null;
      const res = await bridge.redo();
      applyStateResponse(res, null);
    } finally {
      ui.busy = false;
      render();
    }
  }

  // ------------------------------------------------------------------
  // 常规项目操作（沿用 4B 并加固旧版只读与保存门禁）
  // ------------------------------------------------------------------

  async function handleOpenProject(forceFlag, discardResultDraft) {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.open_project_dialog(Boolean(forceFlag), Boolean(discardResultDraft));
      if (res && !res.ok && (res.error_code === "UNSAVED_CHANGES" || res.error_code === "UNSAVED_RESULT_DRAFT")) {
        ui.modal = {
          kind: "dirty",
          grpDirty: Boolean(ui.state && ui.state.status && ui.state.status.dirty),
          resDirty: res.error_code === "UNSAVED_RESULT_DRAFT" || hasUnsavedResultDraft(),
          onProceed: (f, d) => handleOpenProject(f, d),
        };
      } else if (res && res.ok && !res.cancelled) {
        ui.nav = "groups";
        ui.selectedGroupId = null;
        ui.onlyConflicts = false;
        ui.searchQuery = "";
        ui.popover = null;
        ui.manualPopover = null;
        ui.drag = null;
        ui.trial = null;
        ui.lastDiffReport = null;
        ui.results.matrixData = null;
        ui.results.selectedStudentId = null;
        ui.results.drawerDraft = null;
        ui.results.checkedIds = new Set();
        applyStateResponse(res, null, { clearNotice: true });
      } else {
        applyStateResponse(res, null);
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  function openNewProjectModal(forceFlag, discardResultDraft, initialMode) {
    clearTrialPolling();
    ui.popover = null;
    ui.manualPopover = null;
    ui.trial = null;
    ui.modal = {
      kind: "new",
      mode: initialMode || "blank", // blank | cohort | rules
      forceFlag: Boolean(forceFlag),
      discardResultDraft: Boolean(discardResultDraft),
      title: "2028 届第 1 次开题答辩",
      cohort: 2028,
      stage: "proposal",
      round: 1,
      maxSizeDiff: 1,
      groupCount: 15,
      defaultCapacity: 36,
      // 沿用上届选项（两个复选框相互独立、默认均关闭）
      sourceEntryId: "",
      sourcePath: "",
      sourceLabel: "",
      sourceRev: null,
      includeTeachers: false,
      includeRooms: false,
      cohortPlan: null,
      // 从仅规则 JSON 文件新建
      rulesPath: "",
      rulesInfo: null,
      error: "",
    };
    loadArchiveProjectsList();
    render();
  }

  function openRuleSettingsModal() {
    if (!ui.state || !ui.state.college) return;
    const rs = ui.state.college.rule_settings;
    ui.popover = null;
    ui.manualPopover = null;
    ui.modal = {
      kind: "rules",
      maxSizeDiffText: rs.max_size_diff === null || rs.max_size_diff === undefined ? "1" : String(rs.max_size_diff),
      error: "",
    };
    render();
  }

  async function startTrial(kind, opts) {
    const bridge = api();
    if (!bridge) return;
    clearTrialPolling();
    ui.manualPopover = null;
    ui.trial = {
      status: "running",
      kind: kind,
      trial_id: null,
      summary: null,
      issues: [],
      suggestions: [],
      message: kind === "teacher_groups" ? "正在自动组合答辩教师..." : "正在联合计算教师与学生排组...",
    };
    render();
    const res =
      kind === "teacher_groups"
        ? await bridge.start_auto_teacher_groups_trial()
        : await bridge.start_joint_solve_trial(Boolean(opts && opts.keepExistingTeachers));
    if (!res || !res.ok) {
      ui.trial = {
        status: "failed",
        kind: kind,
        trial_id: null,
        summary: null,
        issues: [],
        suggestions: [],
        message: (res && res.message) || "启动试算失败",
      };
      render();
      return;
    }
    ui.trial.trial_id = res.trial_id;
    pollTrialStatus(res.trial_id);
  }

  async function pollTrialStatus(trialId) {
    const bridge = api();
    if (!bridge) return;
    const res = await bridge.get_trial_status(trialId);
    if (!res || !res.ok || !res.trial) return;
    if (!ui.trial || ui.trial.trial_id !== trialId) return;
    ui.trial = res.trial;
    render();
    if (res.trial.status === "running") {
      ui.trialPollTimer = setTimeout(() => pollTrialStatus(trialId), 60);
    }
  }

  async function cancelTrialAndClosePopover() {
    clearTrialPolling();
    const bridge = api();
    if (bridge) {
      const res = await bridge.cancel_trial();
      if (res && res.ok && res.state) ui.state = res.state;
    }
    ui.trial = null;
    ui.popover = null;
    render();
  }

  async function confirmApplyTrial() {
    const bridge = api();
    if (!bridge || !ui.trial || !ui.trial.trial_id) return;
    const res = await bridge.apply_trial(ui.trial.trial_id);
    if (applyStateResponse(res, null)) {
      ui.trial = null;
      ui.popover = null;
      ui.onlyConflicts = false;
      render();
    } else {
      ui.trial = {
        status: "failed",
        kind: ui.trial.kind,
        trial_id: null,
        summary: null,
        issues: [],
        suggestions: [],
        message: (res && res.message) || "应用预览失败",
      };
      render();
    }
  }

  async function handleRunAudit() {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.run_audit();
      if (!applyStateResponse(res, "独立规则校验已通过，可以保存或手动微调。")) {
        if (res && res.details && res.details.findings) {
          ui.popover = {
            kind: "conflict_list",
            title: "独立校验未通过",
            items: res.details.findings,
          };
          render();
        }
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function handleSaveConfirm(noteText, discardResultDraft) {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.save_revision(noteText || "", Boolean(discardResultDraft));
      if (res && res.ok && !res.cancelled) {
        ui.modal = null;
        applyStateResponse(res, "已保存为第 " + res.rev + " 版。");
      } else if (res && !res.ok) {
        if (ui.modal && ui.modal.kind === "save") {
          ui.modal.error = res.message || "保存失败";
          render();
        } else {
          setNotice(res.message || "保存失败", "error");
          render();
        }
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function handleExportExcel() {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.export_excel();
      if (res && res.ok && !res.cancelled) {
        const exp = res.export || {};
        setNotice("已导出核对表并通过回读核验（共 " + (exp.student_rows || 0) + " 行）。", "info");
      } else if (res && !res.ok) {
        setNotice(res.message || "导出失败", "error");
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function handleBackupProject() {
    const bridge = api();
    if (!bridge || ui.busy) return;
    ui.busy = true;
    render();
    try {
      const res = await bridge.backup_project();
      if (res && res.ok && !res.cancelled) {
        setNotice("已完成项目在线备份并自检（含完整历史版本，未加密，请妥善保管）。", "info");
      } else if (res && !res.ok) {
        setNotice(res.message || "备份失败", "error");
      }
    } finally {
      ui.busy = false;
      render();
    }
  }

  // ------------------------------------------------------------------
  // 渲染：侧边栏（完全保持 E 方案 6 项，底部完全留白）
  // ------------------------------------------------------------------

  function renderSidebar() {
    const aside = el("aside", ui.sidebarCollapsed ? "sidebar collapsed" : "sidebar");
    const top = el("div", "sidebar-top");
    const collapseBtn = el("button", "icon-btn");
    collapseBtn.type = "button";
    collapseBtn.title = "收起侧栏";
    collapseBtn.appendChild(makeIcon("sidebar"));
    collapseBtn.addEventListener("click", () => {
      ui.sidebarCollapsed = true;
      render();
    });
    top.appendChild(collapseBtn);
    aside.appendChild(top);

    const open = ui.state && ui.state.is_open;
    const newBtn = el("button", "nav-item");
    newBtn.type = "button";
    newBtn.appendChild(makeIcon("plus"));
    newBtn.appendChild(el("span", "", "新建项目"));
    newBtn.addEventListener("click", () => guardDirty((f, d) => openNewProjectModal(f, d)));
    aside.appendChild(newBtn);

    aside.appendChild(el("hr", "nav-sep"));

    [
      { id: "students", icon: "users", label: "学生名单" },
      { id: "teachers", icon: "board", label: "教师与教室" },
      { id: "groups", icon: "groups", label: "分组" },
      { id: "results", icon: "results", label: "答辩结果" },
    ].forEach((it) => {
      const btn = el("button", ui.nav === it.id && open ? "nav-item active" : "nav-item");
      btn.type = "button";
      btn.disabled = !open;
      btn.setAttribute("data-nav-id", it.id);
      btn.appendChild(makeIcon(it.icon));
      btn.appendChild(el("span", "", it.label));
      btn.addEventListener("click", () => {
        ui.nav = it.id;
        ui.selectedGroupId = null;
        ui.popover = null;
        ui.manualPopover = null;
        if (it.id === "results") {
          loadResultReviewMatrix();
        }
        render();
      });
      aside.appendChild(btn);
    });

    aside.appendChild(el("hr", "nav-sep"));

    [
      { id: "history", icon: "history", label: "历史版本", requiresOpen: true },
      { id: "export", icon: "export", label: "导出材料", requiresOpen: true },
      { id: "archive", icon: "archive", label: "历届项目", requiresOpen: false },
    ].forEach((it) => {
      const isAct = ui.nav === it.id && (open || !it.requiresOpen);
      const btn = el("button", isAct ? "nav-item active" : "nav-item");
      btn.type = "button";
      btn.disabled = it.requiresOpen && !open;
      btn.setAttribute("data-nav-id", it.id);
      btn.appendChild(makeIcon(it.icon));
      btn.appendChild(el("span", "", it.label));
      btn.addEventListener("click", () => {
        ui.nav = it.id;
        ui.selectedGroupId = null;
        ui.popover = null;
        ui.manualPopover = null;
        if (it.id === "archive") {
          loadArchiveProjectsList();
        }
        render();
      });
      aside.appendChild(btn);
    });

    return aside;
  }

  // ------------------------------------------------------------------
  // 渲染：顶栏（加入极简撤销/重做按钮 + 旧版只读保护）
  // ------------------------------------------------------------------

  function renderTopbar() {
    const header = el("header", "topbar");
    if (ui.sidebarCollapsed) {
      const expBtn = el("button", "icon-btn");
      expBtn.type = "button";
      expBtn.title = "展开侧栏";
      expBtn.appendChild(makeIcon("sidebar"));
      expBtn.addEventListener("click", () => {
        ui.sidebarCollapsed = false;
        render();
      });
      header.appendChild(expBtn);
    }

    if (ui.state && ui.state.is_open) {
      const tw = el("div", "topbar-title-wrap");
      tw.appendChild(el("span", "project-title", ui.state.meta.title));
      if (ui.state.status.dirty || (ui.state.round7 && ui.state.round7.dirty)) {
        const dirty = el("span", "dirty-indicator");
        dirty.appendChild(el("span", "dirty-dot"));
        dirty.appendChild(el("span", "", ui.state.status.dirty ? "未保存" : "结果草稿未保存"));
        tw.appendChild(dirty);
      }
      header.appendChild(tw);
    }

    header.appendChild(el("div", "spacer"));

    if (ui.state && ui.state.is_open) {
      const man = ui.state.manual || {};
      if (!ui.state.status.is_legacy) {
        const ur = el("div", "undo-redo-group");
        const undoB = el("button", "icon-btn circle");
        undoB.type = "button";
        undoB.disabled = !man.can_undo || ui.busy;
        undoB.title = man.can_undo ? "撤销：" + man.last_undo_label : "无可撤销操作";
        undoB.setAttribute("aria-label", "撤销");
        undoB.appendChild(makeIcon("undo"));
        undoB.addEventListener("click", handleUndo);

        const redoB = el("button", "icon-btn circle");
        redoB.type = "button";
        redoB.disabled = !man.can_redo || ui.busy;
        redoB.title = man.can_redo ? "重做：" + man.last_redo_label : "无可重做操作";
        redoB.setAttribute("aria-label", "重做");
        redoB.appendChild(makeIcon("redo"));
        redoB.addEventListener("click", handleRedo);

        ur.appendChild(undoB);
        ur.appendChild(redoB);
        header.appendChild(ur);
      }

      const sbox = el("div", "search-box");
      sbox.appendChild(makeIcon("search"));
      const inp = el("input");
      inp.type = "text";
      inp.placeholder = "搜索";
      inp.value = ui.searchQuery;
      inp.addEventListener("input", (e) => {
        ui.searchQuery = e.target.value;
        render();
      });
      sbox.appendChild(inp);
      if (ui.searchQuery) {
        const clr = el("button", "search-clear", "✕");
        clr.type = "button";
        clr.addEventListener("click", () => {
          ui.searchQuery = "";
          render();
        });
        sbox.appendChild(clr);
      }
      header.appendChild(sbox);

      const st = ui.state.status;
      if (st.conflict_count > 0) {
        const warnBtn = el("button", "btn-conflict", "冲突 " + st.conflict_count);
        warnBtn.type = "button";
        warnBtn.addEventListener("click", () => {
          ui.popover = {
            kind: "conflict_list",
            title: "当前冲突提示（" + st.conflict_count + " 项）",
            items: ui.state.conflicts,
          };
          render();
        });
        header.appendChild(warnBtn);
      }

      if (st.is_archived_readonly) {
        const roTag = el("span", "readonly-badge", "归档只读");
        roTag.setAttribute("data-testid", "archived-readonly-badge");
        header.appendChild(roTag);
        const unarchJump = el("button", "btn-secondary", "管理归档");
        unarchJump.type = "button";
        unarchJump.addEventListener("click", () => {
          ui.nav = "archive";
          loadArchiveProjectsList();
          render();
        });
        header.appendChild(unarchJump);
      }

      if (st.is_legacy) {
        const saveAsBtn = el("button", "btn-secondary", "另存为学院项目");
        saveAsBtn.type = "button";
        saveAsBtn.disabled = ui.busy;
        saveAsBtn.addEventListener("click", async () => {
          const res = await api().save_as_college_project(null);
          applyStateResponse(res, "已另存为新学院规则项目，请补录专业后排组。");
        });
        header.appendChild(saveAsBtn);
      } else {
        if (ui.state.assignment_mode === "official" && !st.audit_passed) {
          const auditBtn = el("button", "btn-secondary", "独立检查");
          auditBtn.type = "button";
          auditBtn.disabled = ui.busy;
          auditBtn.addEventListener("click", handleRunAudit);
          header.appendChild(auditBtn);
        }
        const saveBtn = el("button", st.dirty && st.can_save ? "btn-primary" : "btn-secondary", "保存");
        saveBtn.type = "button";
        saveBtn.disabled = ui.busy || !st.can_save;
        saveBtn.title = st.can_save ? "保存为新版本" : "请先通过独立检查后再保存";
        saveBtn.addEventListener("click", () => {
          if (hasUnsavedResultDraft()) {
            guardDirty((_f, discRes) => {
              ui.modal = { kind: "save", note: "", error: "", discardResultDraft: Boolean(discRes) };
              render();
            });
            return;
          }
          ui.modal = { kind: "save", note: "", error: "", discardResultDraft: false };
          render();
        });
        header.appendChild(saveBtn);
      }

      const openBtn = el("button", "icon-btn circle");
      openBtn.type = "button";
      openBtn.title = "打开其他项目";
      openBtn.appendChild(makeIcon("folder"));
      openBtn.addEventListener("click", () => guardDirty((f, d) => handleOpenProject(f, d)));
      header.appendChild(openBtn);
    }
    return header;
  }

  function renderEmptyState() {
    const wrap = el("div", "empty-state");
    wrap.appendChild(el("h1", "", "答辩助手"));
    const actions = el("div", "empty-actions");
    const openB = el("button", "btn-primary", "打开项目");
    openB.type = "button";
    openB.addEventListener("click", () => handleOpenProject(false));
    const newB = el("button", "btn-secondary", "新建项目");
    newB.type = "button";
    newB.addEventListener("click", openNewProjectModal);
    const archB = el("button", "btn-secondary", "历届项目与换机恢复");
    archB.type = "button";
    archB.addEventListener("click", () => {
      ui.nav = "archive";
      loadArchiveProjectsList();
      render();
    });
    actions.appendChild(openB);
    actions.appendChild(newB);
    actions.appendChild(archB);
    wrap.appendChild(actions);
    return wrap;
  }

  // ------------------------------------------------------------------
  // 渲染：分组总览 & 组内名单（含悬停/聚焦换组 + 原生拖拽）
  // ------------------------------------------------------------------

  function renderGroupsPage() {
    if (ui.selectedGroupId) return renderGroupDetailPage(ui.selectedGroupId);

    const frag = document.createDocumentFragment();
    const st = ui.state;
    const isCollege = Boolean(st.college);

    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "分组"));
    const subParts = [st.groups.length + " 组", st.students.length + " 人"];
    if (st.assignment_mode === "previous_pending") subParts.push("旧安排待复核");
    if (st.status.is_legacy) subParts.push("旧版只读兼容");
    tg.appendChild(el("span", "page-subtitle", subParts.join(" · ")));
    tools.appendChild(tg);

    const rightControls = el("div", "toolbar-controls");
    if (isCollege) {
      const ruleBtn = el("button", "btn-secondary", "规则设置");
      ruleBtn.type = "button";
      ruleBtn.addEventListener("click", openRuleSettingsModal);
      rightControls.appendChild(ruleBtn);

      const solveBtn = el("button", "btn-primary", "自动排组");
      solveBtn.type = "button";
      solveBtn.disabled = ui.busy;
      solveBtn.addEventListener("click", () => {
        ui.popover = { kind: "joint_solve" };
        startTrial("joint_solve", { keepExistingTeachers: false });
      });
      rightControls.appendChild(solveBtn);
    }

    const seg = el("div", "segmented");
    ["list", "grid"].forEach((mode) => {
      const b = el("button", ui.viewMode === mode ? "active" : "", mode === "list" ? "列表" : "看板");
      b.type = "button";
      b.addEventListener("click", () => {
        ui.viewMode = mode;
        render();
      });
      seg.appendChild(b);
    });
    rightControls.appendChild(seg);
    tools.appendChild(rightControls);
    frag.appendChild(tools);

    if (isCollege && st.college.metrics && st.assignment_mode === "official") {
      const m = st.college.metrics;
      const line = el("div", "metrics-line");
      line.appendChild(
        el(
          "span",
          "",
          "人数区间 " + m.min_group_size + "–" + m.max_group_size + "（极差 " + m.size_diff + " / 上限 " + (m.max_size_diff_limit !== null ? m.max_size_diff_limit : "不限") + "）"
        )
      );
      line.appendChild(el("span", "", "跨组班级 " + m.split_classes_count + " 个"));
      if (st.manual && st.manual.net_changed_from_saved > 0) {
        line.appendChild(el("span", "", "相对最近保存版净调组 " + st.manual.net_changed_from_saved + " 人"));
      }
      if (m.history_status === "unchecked") {
        line.appendChild(el("span", "", "历史组长回避：未核对"));
      } else {
        line.appendChild(el("span", "", "历史组长重复 " + m.history_chair_repeat_count + " 人"));
      }
      frag.appendChild(line);
    }

    const q = ui.searchQuery.trim().toLowerCase();
    const filtered = st.groups.filter((g) => {
      if (ui.onlyConflicts && g.conflict_count === 0) return false;
      if (!q) return true;
      return [g.id, g.room, g.main_major_name, g.chair_name, g.teachers.join(" "), g.secretary, g.assistant]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });

    if (filtered.length === 0) {
      frag.appendChild(renderFilterEmpty());
      return frag;
    }

    if (ui.viewMode === "grid") {
      const grid = el("div", "group-grid");
      filtered.forEach((g) => {
        const card = el("button", g.conflict_count > 0 ? "group-card has-conflict" : "group-card");
        card.type = "button";
        card.addEventListener("click", () => {
          ui.selectedGroupId = g.id;
          render();
        });
        const r1 = el("div", "card-row-1");
        r1.appendChild(el("span", "card-group-id", g.id));
        if (g.main_major_name) r1.appendChild(el("span", "tag-inline", g.main_major_name));
        if (g.conflict_count > 0) {
          const w = el("span", "warn-inline");
          w.appendChild(makeIcon("warn"));
          w.appendChild(el("span", "", g.conflict_count + " 项"));
          r1.appendChild(w);
        }
        card.appendChild(r1);
        card.appendChild(el("div", "card-meta", g.room + " · " + g.count + " / " + g.capacity + " 人"));
        const tText = g.chair_name
          ? "组长 " + g.chair_name + " · " + (g.members || []).map((x) => x.name).join("、")
          : g.teachers.join("  ");
        card.appendChild(el("div", "card-teachers", tText));
        grid.appendChild(card);
      });
      frag.appendChild(grid);
      return frag;
    }

    const list = el("div", "table-list");
    const head = el("div", "group-4b-row head");
    ["组别", "教室", "主专业", "评委（组长 / 组员）", "人数", "待处理", ""].forEach((c) =>
      head.appendChild(el("span", "", c))
    );
    list.appendChild(head);

    filtered.forEach((g) => {
      const row = el("button", "group-4b-row");
      row.type = "button";
      row.addEventListener("click", () => {
        ui.selectedGroupId = g.id;
        render();
      });
      row.appendChild(el("span", "", g.id));
      row.appendChild(el("span", "", g.room));
      row.appendChild(el("span", "", g.main_major_name || "—"));
      const tLine = g.chair_name
        ? g.chair_name + "（组长）  " + (g.members || []).map((m) => m.name).join("  ")
        : g.teachers.join("  ");
      row.appendChild(el("span", "teachers-cell", tLine));
      row.appendChild(el("span", "", g.count + " / " + g.capacity));
      if (g.conflict_count > 0) {
        const warn = el("span", "warn-inline");
        warn.appendChild(makeIcon("warn"));
        warn.appendChild(el("span", "", g.conflict_label));
        row.appendChild(warn);
      } else {
        row.appendChild(el("span", ""));
      }
      row.appendChild(makeIcon("chevronRight", "chevron"));
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderGroupDetailPage(groupId) {
    const frag = document.createDocumentFragment();
    const g = ui.state.groups.find((x) => x.id === groupId);
    if (!g) {
      ui.selectedGroupId = null;
      return renderGroupsPage();
    }

    const tools = el("div", "page-tools");
    const left = el("div", "page-title-group");
    const backBtn = el("button", "icon-btn");
    backBtn.type = "button";
    backBtn.appendChild(makeIcon("chevronLeft"));
    backBtn.addEventListener("click", () => {
      ui.selectedGroupId = null;
      ui.popover = null;
      ui.manualPopover = null;
      ui.drag = null;
      render();
    });
    left.appendChild(backBtn);
    left.appendChild(el("h1", "", g.id + " · " + g.room));
    const metaDesc = [
      g.count + " / " + g.capacity + " 人",
      g.main_major_name ? "主专业：" + g.main_major_name : "",
    ]
      .filter(Boolean)
      .join(" · ");
    left.appendChild(el("span", "page-subtitle", metaDesc));
    tools.appendChild(left);
    frag.appendChild(tools);

    if (ui.state.college) {
      if (g.teacher_matches && g.teacher_matches.length > 0) {
        const basis = el("div", "detail-basis-list");
        g.teacher_matches.forEach((tm) => {
          basis.appendChild(el("div", "", tm.role + " " + tm.teacher_name + "（" + tm.teacher_id + "）：" + tm.basis));
        });
        frag.appendChild(basis);
      }

      const staffBar = el("div", "staff-bar");
      const secLbl = el("label", "", "答辩秘书");
      const secInp = el("input");
      secInp.type = "text";
      secInp.placeholder = "可留空";
      secInp.value = g.secretary || "";
      secLbl.appendChild(secInp);
      staffBar.appendChild(secLbl);

      const asstLbl = el("label", "", "答辩助理");
      const asstInp = el("input");
      asstInp.type = "text";
      asstInp.placeholder = "可留空";
      asstInp.value = g.assistant || "";
      asstLbl.appendChild(asstInp);
      staffBar.appendChild(asstLbl);

      const saveStaffBtn = el("button", "btn-text", "更新秘书/助理");
      saveStaffBtn.type = "button";
      saveStaffBtn.addEventListener("click", async () => {
        const res = await api().update_group_staff(g.id, secInp.value, asstInp.value, null, false);
        applyStateResponse(res, "已更新 " + g.id + " 的答辩秘书与助理。");
      });
      staffBar.appendChild(saveStaffBtn);

      if (g.main_major_tie && g.tied_major_ids && g.tied_major_ids.length > 1) {
        const tieLbl = el("label", "", "并列主专业指定");
        const sel = el("select");
        const defOpt = el("option", "", "请选择主专业");
        defOpt.value = "";
        sel.appendChild(defOpt);
        g.tied_major_ids.forEach((mid) => {
          const mj = ui.state.college.majors.find((x) => x.major_id === mid);
          const opt = el("option", "", mj ? mj.name : mid);
          opt.value = mid;
          if (g.preferred_main_major_id === mid) opt.selected = true;
          sel.appendChild(opt);
        });
        sel.addEventListener("change", async () => {
          const res = await api().update_group_staff(g.id, null, null, sel.value || null, true);
          applyStateResponse(res, "已指定 " + g.id + " 的主专业。");
        });
        tieLbl.appendChild(sel);
        staffBar.appendChild(tieLbl);
      }
      frag.appendChild(staffBar);
    }

    if (g.conflicts && g.conflicts.length > 0) {
      const cp = el("div", "conflict-panel");
      const ct = el("div", "conflict-panel-title");
      ct.appendChild(makeIcon("warn"));
      ct.appendChild(el("span", "", "本组待处理问题（" + g.conflicts.length + " 项）"));
      cp.appendChild(ct);
      const ul = el("ul", "conflict-panel-list");
      g.conflicts.forEach((c) => ul.appendChild(el("li", "", c.message)));
      cp.appendChild(ul);
      frag.appendChild(cp);
    }

    const q = ui.searchQuery.trim().toLowerCase();
    const members = ui.state.students.filter((s) => {
      if (s.group_id !== g.id) return false;
      if (!q) return true;
      return (s.id + " " + s.name + " " + s.class_name + " " + s.major_name + " " + s.advisor).toLowerCase().includes(q);
    });

    if (members.length === 0) {
      frag.appendChild(renderFilterEmpty());
      return frag;
    }

    const canManual = Boolean(ui.state.manual && ui.state.manual.can_manual_adjust);
    const list = el("div", "table-list");
    const head = el("div", "student-4b-row head");
    ["学号", "姓名", "班级", "专业", "指导教师", "锁定", "状态", "操作"].forEach((c) =>
      head.appendChild(el("span", "", c))
    );
    list.appendChild(head);

    members.forEach((s) => {
      const isLocked = Boolean(s.locked);
      const canDrag = canManual && !isLocked;
      const isDragging = ui.drag && ui.drag.studentId === s.id;
      const cls =
        "student-4b-row" +
        (canDrag ? " draggable-row" : "") +
        (isDragging ? " dragging" : "");
      const row = el("div", cls);
      row.setAttribute("data-student-id", s.id);
      row.tabIndex = 0;

      if (canDrag) {
        row.draggable = true;
        row.addEventListener("dragstart", (ev) => {
          const fp = ui.state.manual.state_fingerprint;
          ui.drag = {
            studentId: s.id,
            studentName: s.name,
            sourceGroupId: g.id,
            fingerprint: fp,
            overGroupId: null,
          };
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            ev.dataTransfer.setData("text/plain", s.id);
          }
          // 延后一帧避免打断浏览器抓取快照
          setTimeout(() => render(), 0);
        });
        row.addEventListener("dragend", () => {
          if (ui.drag) {
            ui.drag = null;
            render();
          }
        });
      }

      row.appendChild(el("span", "", s.id));
      row.appendChild(el("span", "", s.name));
      row.appendChild(el("span", "", s.class_name || "—"));
      row.appendChild(el("span", "", s.major_name || "—"));
      row.appendChild(el("span", "", s.advisor_name + (s.advisor_name !== s.advisor ? " " + s.advisor : "")));
      row.appendChild(el("span", isLocked ? "tag-inline accent" : "", isLocked ? "已锁" : ""));
      if (s.has_conflict) {
        const w = el("span", "warn-inline");
        w.appendChild(makeIcon("warn"));
        w.appendChild(el("span", "", "冲突"));
        row.appendChild(w);
      } else {
        row.appendChild(el("span", ""));
      }

      const ops = el("span", "row-ops-cell");
      if (!ui.state.status.is_legacy) {
        if (canManual) {
          const moveBtn = el("button", "row-action-btn hover-only", "换组");
          moveBtn.type = "button";
          moveBtn.setAttribute("data-action", "open-manual-move");
          moveBtn.setAttribute("data-student-id", s.id);
          moveBtn.addEventListener("click", () => openManualPopover(s.id, "move"));
          ops.appendChild(moveBtn);
        }
        const lockBtn = el("button", "row-action-btn hover-only", isLocked ? "解锁" : "锁定");
        lockBtn.type = "button";
        lockBtn.setAttribute("data-action", "toggle-lock");
        lockBtn.setAttribute("data-student-id", s.id);
        lockBtn.addEventListener("click", () => handleToggleLock(s));
        ops.appendChild(lockBtn);
      }
      row.appendChild(ops);
      list.appendChild(row);
    });

    frag.appendChild(list);
    return frag;
  }

  // ------------------------------------------------------------------
  // 渲染：拖拽时临时浮现的目标组停靠栏（平时绝不常驻）
  // ------------------------------------------------------------------

  function renderDragDropDock() {
    if (!ui.drag || !ui.state || !ui.state.is_open) return null;
    const dock = el("div", "drag-drop-dock");
    dock.setAttribute("data-testid", "drag-drop-dock");
    const head = el("div", "drag-dock-head");
    head.appendChild(el("span", "", "拖至目标组：" + ui.drag.studentName + "（" + ui.drag.studentId + "）"));
    dock.appendChild(head);

    const list = el("div", "drag-dock-list");
    // 拖拽边缘自动滚动（P1）
    list.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      const rect = list.getBoundingClientRect();
      if (ev.clientY < rect.top + 36) list.scrollTop -= 16;
      else if (ev.clientY > rect.bottom - 36) list.scrollTop += 16;
    });

    ui.state.groups.forEach((g) => {
      if (g.id === ui.drag.sourceGroupId) return;
      const isOver = ui.drag.overGroupId === g.id;
      const card = el("div", isOver ? "drag-target-card drag-over" : "drag-target-card");
      card.setAttribute("data-drop-group-id", g.id);
      card.addEventListener("dragover", (ev) => {
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
        if (ui.drag && ui.drag.overGroupId !== g.id) {
          ui.drag.overGroupId = g.id;
          card.classList.add("drag-over");
        }
      });
      card.addEventListener("dragleave", () => {
        if (ui.drag && ui.drag.overGroupId === g.id) {
          ui.drag.overGroupId = null;
          card.classList.remove("drag-over");
        }
      });
      card.addEventListener("drop", (ev) => {
        ev.preventDefault();
        if (!ui.drag) return;
        const sid = ui.drag.studentId;
        const fp = ui.drag.fingerprint;
        ui.drag = null;
        render();
        triggerMovePreview(sid, g.id, fp);
      });

      const r1 = el("div", "dt-row1");
      r1.appendChild(el("span", "", g.id + " · " + g.room));
      r1.appendChild(el("span", "", g.count + " / " + g.capacity));
      card.appendChild(r1);
      card.appendChild(el("div", "dt-row2", g.main_major_name || (g.chair_name ? "组长 " + g.chair_name : "")));
      list.appendChild(card);
    });
    dock.appendChild(list);
    return dock;
  }

  // ------------------------------------------------------------------
  // 渲染：第五轮按需换组 / 互换临时浮层
  // ------------------------------------------------------------------

  function renderManualPopover() {
    const mp = ui.manualPopover;
    if (!mp || !ui.state || !ui.state.is_open) return null;
    const stu = ui.state.students.find((s) => s.id === mp.studentId);
    if (!stu) return null;

    const layer = el("div", "popover-layer centered");
    layer.addEventListener("click", (ev) => {
      if (ev.target === layer) closeManualPopover();
    });

    const card = el("div", "popover-card wide");
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("data-testid", "manual-popover");

    const head = el("div", "popover-head");
    head.appendChild(
      el(
        "h2",
        "",
        mp.step === "preview"
          ? mp.mode === "swap"
            ? "学生互换影响预览"
            : "学生换组影响预览"
          : "调整分组 · " + stu.name + "（" + stu.id + "）"
      )
    );
    const closeBtn = el("button", "icon-btn", "✕");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "关闭");
    closeBtn.addEventListener("click", closeManualPopover);
    head.appendChild(closeBtn);
    card.appendChild(head);

    if (mp.step === "pick") {
      card.appendChild(
        el(
          "div",
          "popover-scope",
          "当前组：" + stu.group_id + (stu.major_name ? " · " + stu.major_name : "") + " · 导师 " + stu.advisor_name + (stu.locked ? " · 已锁定" : "")
        )
      );

      const seg = el("div", "segmented");
      [
        { id: "move", label: "移至其他组" },
        { id: "swap", label: "与学生互换" },
      ].forEach((tab) => {
        const b = el("button", mp.mode === tab.id ? "active" : "", tab.label);
        b.type = "button";
        b.setAttribute("data-manual-mode", tab.id);
        b.addEventListener("click", () => {
          mp.mode = tab.id;
          mp.preview = null;
          loadManualPickerData();
        });
        seg.appendChild(b);
      });
      card.appendChild(seg);

      if (mp.mode === "swap") {
        // 互换模式也提供可拖放源标签（拖动至候选学生行触发互换预览）
        if (!stu.locked) {
          const dragPill = el("div", "swap-drag-pill", "拖动 " + stu.name + "（" + stu.id + "）到下方学生行互换，或直接点击");
          dragPill.setAttribute("data-testid", "swap-drag-pill");
          dragPill.setAttribute("data-drag-student-id", stu.id);
          dragPill.draggable = true;
          dragPill.addEventListener("dragstart", (ev) => {
            if (ev.dataTransfer) {
              ev.dataTransfer.effectAllowed = "move";
              ev.dataTransfer.setData("text/plain", stu.id);
            }
          });
          card.appendChild(dragPill);
        }

        const fbar = el("div", "manual-filter-bar");
        const selG = el("select");
        const allOpt = el("option", "", "全部其他组");
        allOpt.value = "";
        selG.appendChild(allOpt);
        ui.state.groups.forEach((g) => {
          if (g.id === stu.group_id) return;
          const opt = el("option", "", g.id + "（" + g.count + "/" + g.capacity + "）");
          opt.value = g.id;
          if (mp.targetGroupFilter === g.id) opt.selected = true;
          selG.appendChild(opt);
        });
        selG.addEventListener("change", (e) => {
          mp.targetGroupFilter = e.target.value;
          loadManualPickerData();
        });
        fbar.appendChild(selG);

        const qInp = el("input");
        qInp.type = "text";
        qInp.placeholder = "按学号 / 姓名 / 组号筛选";
        qInp.value = mp.query;
        qInp.addEventListener("input", (e) => {
          mp.query = e.target.value;
          loadManualPickerData();
        });
        fbar.appendChild(qInp);
        card.appendChild(fbar);
      }

      if (mp.loading) {
        card.appendChild(el("p", "popover-desc", "正在核对可选目标..."));
      } else if (mp.error) {
        card.appendChild(el("p", "popover-error", mp.error));
      } else if (mp.mode === "move") {
        const list = el("div", "manual-option-list");
        (mp.targets || []).forEach((t) => {
          const btn = el("button", t.allowed ? "manual-option-item" : "manual-option-item blocked");
          btn.type = "button";
          btn.setAttribute("data-target-group", t.group_id);
          btn.addEventListener("click", () => triggerMovePreview(stu.id, t.group_id, mp.fingerprint));
          const top = el("div", "manual-option-top");
          top.appendChild(el("span", "", t.group_id + " · " + t.room));
          top.appendChild(el("span", "", t.count + " / " + t.capacity + " 人"));
          btn.appendChild(top);
          if (!t.allowed) {
            btn.appendChild(el("div", "manual-option-reason", t.reason));
          } else if (t.warnings && t.warnings.length > 0) {
            btn.appendChild(el("div", "manual-option-sub", t.warnings[0].message));
          }
          list.appendChild(btn);
        });
        card.appendChild(list);
      } else {
        const list = el("div", "manual-option-list");
        const cands = mp.candidates || [];
        if (cands.length === 0) {
          card.appendChild(el("p", "popover-desc", "没有符合筛选条件的学生。"));
        } else {
          cands.forEach((c) => {
            const btn = el("button", c.allowed ? "manual-option-item" : "manual-option-item blocked");
            btn.type = "button";
            btn.setAttribute("data-swap-student", c.student_id);
            btn.addEventListener("click", () => triggerSwapPreview(stu.id, c.student_id, mp.fingerprint));
            btn.addEventListener("dragover", (ev) => {
              ev.preventDefault();
              btn.classList.add("drag-over");
            });
            btn.addEventListener("dragleave", () => btn.classList.remove("drag-over"));
            btn.addEventListener("drop", (ev) => {
              ev.preventDefault();
              btn.classList.remove("drag-over");
              triggerSwapPreview(stu.id, c.student_id, mp.fingerprint);
            });
            const top = el("div", "manual-option-top");
            top.appendChild(el("span", "", c.name + "（" + c.student_id + "）"));
            top.appendChild(el("span", "", c.group_id + " · " + c.room + "（" + c.group_count + "/" + c.group_capacity + "）"));
            btn.appendChild(top);
            btn.appendChild(
              el(
                "div",
                "manual-option-sub",
                [c.class_name, c.major_name, c.locked ? "已锁定" : ""].filter(Boolean).join(" · ")
              )
            );
            if (!c.allowed) {
              btn.appendChild(el("div", "manual-option-reason", c.reason));
            } else if (c.warnings && c.warnings.length > 0) {
              btn.appendChild(el("div", "manual-option-sub", c.warnings[0].message));
            }
            list.appendChild(btn);
          });
          card.appendChild(list);
        }
      }

      card.appendChild(el("hr", "popover-divider"));
      const foot = el("div", "popover-footer");
      foot.appendChild(el("span", "popover-scope", "Esc 或点击空白取消"));
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.addEventListener("click", closeManualPopover);
      foot.appendChild(cB);
      card.appendChild(foot);
      layer.appendChild(card);
      return layer;
    }

    // 影响预览步骤（step === 'preview'）
    if (mp.loading) {
      card.appendChild(el("p", "popover-desc", "正在执行学院规则独立校验..."));
    } else if (mp.error) {
      card.appendChild(el("p", "popover-error", mp.error));
    } else if (mp.preview) {
      const p = mp.preview;
      if (p.status === "ok") {
        const chList = el("div", "change-list");
        (p.changes || []).forEach((ch) => {
          const item = el("div", "change-item");
          item.appendChild(el("span", "student-label", ch.student_name + "（" + ch.student_id + "）"));
          const route = el("span", "change-route");
          route.appendChild(el("span", "from", ch.from_group));
          route.appendChild(makeIcon("chevronRight", "chevron"));
          route.appendChild(el("span", "", ch.to_group));
          item.appendChild(route);
          chList.appendChild(item);
        });
        card.appendChild(chList);

        const dg = el("div", "delta-grid");
        (p.group_deltas || []).forEach((gd) => {
          const r = el("div", "delta-row");
          r.appendChild(el("span", "", gd.group_id + "（" + gd.room + "）"));
          const majText =
            gd.before_main_major === gd.after_main_major
              ? gd.after_main_major
              : gd.before_main_major + " → " + gd.after_main_major;
          r.appendChild(
            el(
              "span",
              "",
              gd.before_count + " → " + gd.after_count + " / " + gd.capacity + " 人" + (majText ? " · " + majText : "")
            )
          );
          dg.appendChild(r);
        });
        const rStat = el("div", "delta-row");
        rStat.appendChild(el("span", "", "本次受影响 " + p.affected_student_count + " 人"));
        rStat.appendChild(
          el(
            "span",
            "",
            "相对最近保存版净变动 " + p.net_changed_from_saved + " 人" + (p.has_previous ? " · 相对旧安排 " + p.moved_from_previous_count + " 人" : "")
          )
        );
        dg.appendChild(rStat);
        card.appendChild(dg);

        if (p.warnings && p.warnings.length > 0) {
          const wb = el("div", "soft-warn-box");
          p.warnings.forEach((w) => wb.appendChild(el("div", "", w.message)));
          card.appendChild(wb);
        }
      } else {
        card.appendChild(el("p", "popover-error", p.message || "该调整不符合规则"));
        if (p.findings && p.findings.length > 1) {
          const ul = el("ul", "conflict-panel-list");
          p.findings.forEach((f) => ul.appendChild(el("li", "", f.message)));
          card.appendChild(ul);
        }
      }
    }

    card.appendChild(el("hr", "popover-divider"));
    const foot = el("div", "popover-footer");
    const backB = el("button", "btn-text", "返回重选");
    backB.type = "button";
    backB.addEventListener("click", async () => {
      if (mp.preview && mp.preview.preview_id) {
        await api().cancel_manual_preview(mp.preview.preview_id);
      }
      mp.step = "pick";
      mp.preview = null;
      mp.error = "";
      loadManualPickerData();
    });
    foot.appendChild(backB);

    const rightBtns = el("div", "history-actions");
    const cancelB = el("button", "btn-secondary", "取消");
    cancelB.type = "button";
    cancelB.addEventListener("click", closeManualPopover);
    rightBtns.appendChild(cancelB);

    if (mp.preview && mp.preview.status === "ok" && mp.preview.preview_id) {
      const okB = el("button", "btn-primary", "确认调整");
      okB.type = "button";
      okB.disabled = ui.busy;
      okB.setAttribute("data-action", "confirm-manual-preview");
      okB.addEventListener("click", confirmManualAdjustment);
      rightBtns.appendChild(okB);
    }
    foot.appendChild(rightBtns);
    card.appendChild(foot);
    layer.appendChild(card);
    return layer;
  }

  // ------------------------------------------------------------------
  // 其余页面：学生名单 / 教师与教室 / 历史版本 / 导出材料 / 通用浮层与弹窗
  // ------------------------------------------------------------------

  function renderStudentsPage() {
    const frag = document.createDocumentFragment();
    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "学生名单"));
    tg.appendChild(el("span", "page-subtitle", ui.state.students.length + " 人"));
    tools.appendChild(tg);

    if (ui.state.college) {
      const acts = el("div", "toolbar-controls");
      const xlBtn = el("button", "btn-primary", "导入 Excel");
      xlBtn.type = "button";
      xlBtn.setAttribute("data-action", "open-excel-import");
      xlBtn.addEventListener("click", () => openExcelImportWizard("replace_students"));
      acts.appendChild(xlBtn);

      const pasteBtn = el("button", "btn-secondary", "粘贴导入");
      pasteBtn.type = "button";
      pasteBtn.addEventListener("click", () => openExcelImportWizard("replace_students", true));
      acts.appendChild(pasteBtn);
      tools.appendChild(acts);
    }
    frag.appendChild(tools);

    const q = ui.searchQuery.trim().toLowerCase();
    const filtered = ui.state.students.filter((s) => {
      if (!q) return true;
      return (s.id + " " + s.name + " " + s.class_name + " " + s.major_name + " " + s.advisor + " " + s.group_id)
        .toLowerCase()
        .includes(q);
    });
    if (filtered.length === 0) {
      frag.appendChild(renderFilterEmpty());
      return frag;
    }

    const canManual = Boolean(ui.state.manual && ui.state.manual.can_manual_adjust);
    const list = el("div", "table-list");
    const head = el("div", "student-4b-row head");
    ["学号", "姓名", "班级", "专业", "指导教师", "组别", "状态", "操作"].forEach((c) =>
      head.appendChild(el("span", "", c))
    );
    list.appendChild(head);

    filtered.slice(0, 300).forEach((s) => {
      const row = el("div", "student-4b-row");
      row.appendChild(el("span", "", s.id));
      row.appendChild(el("span", "", s.name));
      row.appendChild(el("span", "", s.class_name || "—"));
      row.appendChild(el("span", "", s.major_name || "—"));
      row.appendChild(el("span", "", s.advisor_name || s.advisor));
      row.appendChild(el("span", "", s.group_id || "—"));
      row.appendChild(el("span", s.locked ? "tag-inline accent" : "", s.locked ? "已锁" : ""));
      const ops = el("span", "row-ops-cell");
      if (canManual) {
        const mvB = el("button", "row-action-btn hover-only", "换组");
        mvB.type = "button";
        mvB.addEventListener("click", () => openManualPopover(s.id, "move"));
        ops.appendChild(mvB);
      }
      if (s.group_id) {
        const loc = el("button", "row-action-btn hover-only", "查看");
        loc.type = "button";
        loc.addEventListener("click", () => {
          ui.nav = "groups";
          ui.selectedGroupId = s.group_id;
          render();
        });
        ops.appendChild(loc);
      }
      row.appendChild(ops);
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderTeachersHubPage() {
    const frag = document.createDocumentFragment();
    const college = ui.state.college;
    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "教师与教室"));
    if (college) {
      const ts = college.teacher_stats;
      tg.appendChild(
        el(
          "span",
          "page-subtitle",
          "正式 " + ts.formal_count + "/" + ts.required_formal + " · 组长资格 " + ts.eligible_chair_count + " · 预备 " + ts.reserve_count
        )
      );
    } else {
      tg.appendChild(el("span", "page-subtitle", ui.state.groups.length + " 组（旧版只读兼容）"));
    }
    tools.appendChild(tg);

    if (college) {
      const seg = el("div", "segmented");
      [
        { id: "groups", label: "教师分组" },
        { id: "roster", label: "教师名单" },
        { id: "constraints", label: "特殊限制" },
        { id: "majors", label: "专业管理" },
      ].forEach((tab) => {
        const b = el("button", ui.teachersTab === tab.id ? "active" : "", tab.label);
        b.type = "button";
        b.addEventListener("click", () => {
          ui.teachersTab = tab.id;
          render();
        });
        seg.appendChild(b);
      });
      tools.appendChild(seg);
    }
    frag.appendChild(tools);

    if (!college) {
      const box = el("div", "conflict-panel");
      box.appendChild(el("div", "conflict-panel-title", "旧版项目未包含动态专业与教师角色字段"));
      box.appendChild(el("div", "popover-desc", "当前为只读兼容模式，如需修改或排组，请点击右上角“另存为学院项目”。"));
      frag.appendChild(box);
      return frag;
    }

    if (ui.teachersTab === "majors") return renderMajorsTab(frag, college);
    if (ui.teachersTab === "roster") return renderTeacherRosterTab(frag, college);
    if (ui.teachersTab === "constraints") return renderTeacherConstraintsTab(frag, college);
    return renderTeacherGroupsTab(frag, college);
  }

  function renderTeacherGroupsTab(frag, college) {
    const bar = el("div", "section-bar");
    bar.appendChild(el("h2", "", "自动教师分组与答辩秘书/助理"));
    const act = el("div", "toolbar-controls");
    const impPanelBtn = el("button", "btn-secondary", "导入教师分组表");
    impPanelBtn.type = "button";
    impPanelBtn.addEventListener("click", () => openExcelImportWizard("import_panels"));
    act.appendChild(impPanelBtn);

    const autoBtn = el("button", "btn-primary", "自动教师分组");
    autoBtn.type = "button";
    autoBtn.addEventListener("click", () => {
      ui.popover = { kind: "teacher_groups" };
      startTrial("teacher_groups", {});
    });
    act.appendChild(autoBtn);
    bar.appendChild(act);
    frag.appendChild(bar);

    const list = el("div", "table-list");
    const head = el("div", "teacher-group-row head");
    ["组别", "教室", "组长", "两名组员", "答辩秘书", "答辩助理", ""].forEach((c) => head.appendChild(el("span", "", c)));
    list.appendChild(head);

    ui.state.groups.forEach((g) => {
      const row = el("div", "teacher-group-row");
      row.appendChild(el("span", "", g.id));
      row.appendChild(el("span", "", g.room));
      const chWrap = el("span", "");
      chWrap.appendChild(el("span", "tag-inline accent", "组长"));
      chWrap.appendChild(document.createTextNode(g.chair_name || "未指定"));
      row.appendChild(chWrap);
      row.appendChild(el("span", "teachers-cell", (g.members || []).map((m) => m.name + "（" + m.id + "）").join("、")));

      const secInp = el("input", "inline-input");
      secInp.type = "text";
      secInp.placeholder = "留空";
      secInp.value = g.secretary || "";
      row.appendChild(secInp);

      const asstInp = el("input", "inline-input");
      asstInp.type = "text";
      asstInp.placeholder = "留空";
      asstInp.value = g.assistant || "";
      row.appendChild(asstInp);

      const saveB = el("button", "btn-text", "保存");
      saveB.type = "button";
      saveB.addEventListener("click", async () => {
        const res = await api().update_group_staff(g.id, secInp.value, asstInp.value, null, false);
        applyStateResponse(res, "已保存 " + g.id + " 的答辩秘书与助理。");
      });
      row.appendChild(saveB);
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderTeacherRosterTab(frag, college) {
    const bar = el("div", "section-bar");
    const inactiveCount = college.teachers.filter((t) => t.status === "inactive").length;
    const fSeg = el("div", "segmented");
    [
      { id: "all", label: "全部 (" + college.teachers.length + ")" },
      { id: "formal", label: "正式参评 (" + college.teacher_stats.formal_count + ")" },
      { id: "reserve", label: "预备教师 (" + college.teacher_stats.reserve_count + ")" },
      { id: "inactive", label: "不参评 (" + inactiveCount + ")" },
    ].forEach((f) => {
      const b = el("button", ui.teacherFilter === f.id ? "active" : "", f.label);
      b.type = "button";
      b.addEventListener("click", () => {
        ui.teacherFilter = f.id;
        render();
      });
      fSeg.appendChild(b);
    });
    bar.appendChild(fSeg);

    const acts = el("div", "toolbar-controls");
    const pasteBtn = el("button", "btn-secondary", "粘贴批量录入");
    pasteBtn.type = "button";
    pasteBtn.addEventListener("click", () => {
      ui.modal = { kind: "teacher_paste", text: "", replace_existing: false, error: "", details: null, pendingConfirm: null };
      render();
    });
    const addBtn = el("button", "btn-primary", "新增教师");
    addBtn.type = "button";
    addBtn.addEventListener("click", () => {
      const enabledMajors = college.majors.filter((m) => m.enabled);
      ui.modal = {
        kind: "teacher_edit",
        isNew: true,
        original_id: "",
        id: "",
        name: "",
        major_ids: enabledMajors.length ? [enabledMajors[0].major_id] : [],
        title: "讲师",
        can_chair: false,
        status: "formal",
        error: "",
      };
      render();
    });
    acts.appendChild(pasteBtn);
    acts.appendChild(addBtn);
    bar.appendChild(acts);
    frag.appendChild(bar);

    const q = ui.searchQuery.trim().toLowerCase();
    const filtered = college.teachers.filter((t) => {
      if (ui.teacherFilter !== "all" && t.status !== ui.teacherFilter) return false;
      if (!q) return true;
      return (t.id + " " + t.name + " " + t.major_names.join(" ") + " " + t.title).toLowerCase().includes(q);
    });

    const list = el("div", "table-list");
    const head = el("div", "teacher-row head");
    ["编号", "姓名", "所属专业（多选）", "职称", "组长资格", "状态", "操作"].forEach((c) =>
      head.appendChild(el("span", "", c))
    );
    list.appendChild(head);

    filtered.forEach((t) => {
      const row = el("div", "teacher-row");
      row.appendChild(el("span", "", t.id));
      row.appendChild(el("span", "", t.name));
      const mCell = el("span", "");
      t.major_names.forEach((mn) => mCell.appendChild(el("span", "tag-inline", mn)));
      row.appendChild(mCell);
      row.appendChild(el("span", "", t.title || "—"));
      row.appendChild(el("span", "", t.can_chair ? "可任组长" : "—"));
      row.appendChild(
        el(
          "span",
          t.status === "reserve" ? "tag-inline warn" : t.status === "formal" ? "tag-inline accent" : "tag-inline",
          STATUS_LABELS[t.status] || t.status
        )
      );
      const ops = el("div", "history-actions");
      const editB = el("button", "btn-text", "编辑");
      editB.type = "button";
      editB.addEventListener("click", () => {
        ui.modal = {
          kind: "teacher_edit",
          isNew: false,
          original_id: t.id,
          id: t.id,
          name: t.name,
          major_ids: t.major_ids.slice(),
          title: t.title || "",
          can_chair: Boolean(t.can_chair),
          status: t.status,
          error: "",
        };
        render();
      });
      const delB = el("button", "btn-text", "删除");
      delB.type = "button";
      delB.addEventListener("click", async () => {
        const res = await api().delete_teacher(t.id);
        applyStateResponse(res, "已移除教师 " + t.name + "。");
      });
      ops.appendChild(editB);
      ops.appendChild(delB);
      row.appendChild(ops);
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderTeacherConstraintsTab(frag, college) {
    const bar = el("div", "section-bar");
    bar.appendChild(el("h2", "", "教师特殊分组限制（硬限制）"));
    const addBtn = el("button", "btn-primary", "添加限制");
    addBtn.type = "button";
    addBtn.addEventListener("click", () => {
      ui.modal = {
        kind: "constraint_edit",
        constraint_id: "",
        kindVal: "must_same_group",
        teacher_ids: [],
        note: "",
        searchText: "",
        error: "",
      };
      render();
    });
    bar.appendChild(addBtn);
    frag.appendChild(bar);

    if (!college.constraint_ok && college.constraint_findings.length > 0) {
      const cp = el("div", "conflict-panel");
      const ct = el("div", "conflict-panel-title");
      ct.appendChild(makeIcon("warn"));
      ct.appendChild(el("span", "", "检测到限制矛盾（" + college.constraint_findings.length + " 项）"));
      cp.appendChild(ct);
      const ul = el("ul", "conflict-panel-list");
      college.constraint_findings.forEach((f) => ul.appendChild(el("li", "", f.message)));
      cp.appendChild(ul);
      frag.appendChild(cp);
    }

    if (college.constraints.length === 0) {
      frag.appendChild(el("div", "filter-empty", "当前未设置教师特殊限制。"));
      return frag;
    }

    const list = el("div", "table-list");
    const head = el("div", "constraint-row head");
    ["编号", "限制类型", "涉及教师", "备注", "操作"].forEach((c) => head.appendChild(el("span", "", c)));
    list.appendChild(head);

    college.constraints.forEach((c) => {
      const row = el("div", "constraint-row");
      row.appendChild(el("span", "", c.constraint_id));
      row.appendChild(el("span", "tag-inline accent", CONSTRAINT_LABELS[c.kind] || c.kind));
      row.appendChild(el("span", "", c.teacher_labels.join("、")));
      row.appendChild(el("span", "", c.note || "—"));
      const ops = el("div", "history-actions");
      const editB = el("button", "btn-text", "编辑");
      editB.type = "button";
      editB.addEventListener("click", () => {
        ui.modal = {
          kind: "constraint_edit",
          constraint_id: c.constraint_id,
          kindVal: c.kind,
          teacher_ids: (c.teacher_ids || []).slice(),
          note: c.note || "",
          searchText: "",
          error: "",
        };
        render();
      });
      const delB = el("button", "btn-text", "取消");
      delB.type = "button";
      delB.addEventListener("click", async () => {
        const res = await api().delete_constraint(c.constraint_id);
        applyStateResponse(res, "已取消限制 " + c.constraint_id + "。");
      });
      ops.appendChild(editB);
      ops.appendChild(delB);
      row.appendChild(ops);
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderMajorsTab(frag, college) {
    const bar = el("div", "section-bar");
    bar.appendChild(el("h2", "", "动态专业目录与有向替代关系"));
    const acts = el("div", "toolbar-controls");
    const relBtn = el("button", "btn-secondary", "设置互换关系");
    relBtn.type = "button";
    relBtn.addEventListener("click", () => {
      const enabled = college.majors.filter((m) => m.enabled);
      ui.modal = {
        kind: "major_relation",
        source_id: enabled[0] ? enabled[0].major_id : "",
        target_id: enabled[1] ? enabled[1].major_id : "",
        mode: "two_way",
        error: "",
      };
      render();
    });
    const addBtn = el("button", "btn-primary", "新增专业");
    addBtn.type = "button";
    addBtn.addEventListener("click", () => {
      ui.modal = { kind: "major_edit", isNew: true, major_id: "", name: "", short_name: "", aliasesText: "", error: "" };
      render();
    });
    acts.appendChild(relBtn);
    acts.appendChild(addBtn);
    bar.appendChild(acts);
    frag.appendChild(bar);

    const list = el("div", "table-list");
    const head = el("div", "major-row head");
    ["编号", "专业名称", "简称", "导入别名", "可用评委专业（按优先级，禁链式推导）", "操作"].forEach((c) =>
      head.appendChild(el("span", "", c))
    );
    list.appendChild(head);

    college.majors.forEach((m) => {
      const row = el("div", m.enabled ? "major-row" : "major-row disabled");
      row.appendChild(el("span", "", m.major_id));
      const nmSpan = el("span", "");
      nmSpan.appendChild(document.createTextNode(m.name));
      if (!m.enabled) {
        nmSpan.appendChild(document.createTextNode(" "));
        nmSpan.appendChild(el("span", "tag-inline warn", "已停用"));
      }
      row.appendChild(nmSpan);
      row.appendChild(el("span", "", m.short_name));
      row.appendChild(el("span", "", (m.aliases || []).join("、") || "—"));
      const ruleCell = el("span", "");
      (m.allowed_details || []).forEach((ad) => {
        const dirText = ad.direction === "self" ? "本专业" : ad.direction === "two_way" ? "双向" : "单向借用";
        ruleCell.appendChild(
          el("span", ad.direction === "self" ? "tag-inline accent" : "tag-inline", ad.rank + ". " + ad.short_name + "（" + dirText + "）")
        );
      });
      row.appendChild(ruleCell);
      const ops = el("div", "history-actions");
      const editB = el("button", "btn-text", "编辑");
      editB.type = "button";
      editB.addEventListener("click", () => {
        ui.modal = {
          kind: "major_edit",
          isNew: false,
          major_id: m.major_id,
          name: m.name,
          short_name: m.short_name,
          aliasesText: (m.aliases || []).join("、"),
          allowed_teacher_majors: (m.allowed_details || []).map((ad) => ad.major_id),
          error: "",
        };
        render();
      });
      const toggleB = el("button", "btn-text", m.enabled ? "停用" : "启用");
      toggleB.type = "button";
      toggleB.addEventListener("click", async () => {
        const res = await api().toggle_major_enabled(m.major_id, !m.enabled);
        applyStateResponse(res, null);
      });
      ops.appendChild(editB);
      ops.appendChild(toggleB);
      row.appendChild(ops);
      list.appendChild(row);
    });
    frag.appendChild(list);
    return frag;
  }

  function renderHistoryPage() {
    const frag = document.createDocumentFragment();
    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "历史版本"));
    tg.appendChild(el("span", "page-subtitle", ui.state.history.length + " 个已保存版本"));
    tools.appendChild(tg);
    frag.appendChild(tools);

    if (ui.state.history.length === 0) {
      frag.appendChild(el("div", "filter-empty", "当前草稿尚未保存，保存后将在此记录只读历史版本。"));
      return frag;
    }

    const list = el("div", "table-list");
    const head = el("div", "history-row head");
    ["版本", "保存时间（UTC）", "备注", "规模", "状态", "操作"].forEach((c) => head.appendChild(el("span", "", c)));
    list.appendChild(head);

    const latestRev = ui.state.history[ui.state.history.length - 1].rev;
    ui.state.history
      .slice()
      .reverse()
      .forEach((h) => {
        const row = el("div", "history-row");
        row.appendChild(el("span", "", "第 " + h.rev + " 版"));
        row.appendChild(el("span", "", h.created_at));
        row.appendChild(el("span", "", h.note || "—"));
        row.appendChild(el("span", "", h.group_count + " 组 · " + h.student_count + " 人"));
        row.appendChild(el("span", "", h.has_result ? "已排组" : "待排组"));

        const acts = el("div", "history-actions");
        if (h.rev < latestRev) {
          const cmpBtn = el("button", "btn-text", "对比最新");
          cmpBtn.type = "button";
          cmpBtn.addEventListener("click", async () => {
            const res = await api().compare_revisions(h.rev, latestRev);
            if (res && res.ok) {
              ui.lastDiffReport = "第 " + h.rev + " 版 → 第 " + latestRev + " 版\n" + res.report_text;
              render();
            } else {
              setNotice((res && res.message) || "对比失败", "error");
              render();
            }
          });
          acts.appendChild(cmpBtn);

          if (!ui.state.status.is_legacy) {
            const restoreBtn = el("button", "btn-text", "恢复为新版");
            restoreBtn.type = "button";
            restoreBtn.addEventListener("click", () => {
              guardDirty(async (forceFlag, discRes) => {
                const res = await api().restore_revision(h.rev, Boolean(forceFlag), Boolean(discRes));
                if (applyStateResponse(res, "已将第 " + h.rev + " 版（含对应结果快照）恢复为新版本。")) {
                  ui.results.matrixData = null;
                }
              });
            });
            acts.appendChild(restoreBtn);
          }
        }
        row.appendChild(acts);
        list.appendChild(row);
      });
    frag.appendChild(list);
    if (ui.lastDiffReport) frag.appendChild(el("div", "diff-summary-box", ui.lastDiffReport));
    return frag;
  }

  // ------------------------------------------------------------------
  // 第六轮：学院分发导出中心 & Excel 导入向导 & 打印预览
  // ------------------------------------------------------------------

  function syncExportFormDefaults() {
    const r6 = ui.state && ui.state.round6;
    if (!r6) return;
    const stageKey = (ui.state.meta.stage || "") + ":" + (ui.state.meta.round || 1);
    if (ui.exportForm.initializedForStage !== stageKey) {
      ui.exportForm.initializedForStage = stageKey;
      ui.exportForm.selectedTemplates = (r6.default_templates || []).slice();
      if (!ui.exportForm.groupId && ui.state.groups.length > 0) {
        ui.exportForm.groupId = ui.state.groups[0].id;
      }
    }
    if (r6.last_export_bundle) {
      ui.exportForm.lastBundle = r6.last_export_bundle;
    }
  }

  const IMPORT_MODE_LABELS = {
    replace_students: "替换当前学生名单",
    merge_students: "合并补充学生名单",
    import_panels: "导入教师分组与预备教师",
    import_history_chairs: "仅导入历史答辩组长回避关联",
  };

  function invalidateImportPreview(m, staleNotice) {
    if (!m || m.kind !== "excel_import") return;
    const oldId = m.previewId;
    m.previewId = "";
    m.contentHash = "";
    m.previewedPasteText = null;
    m.parsed = null;
    m.diffVsCurrent = null;
    m.allowedModes = [];
    m.modeReadiness = {};
    m.advisorAnalysis = null;
    m.historyAnalysis = null;
    m.impactSummary = null;
    m.staleNotice = staleNotice || "";
    if (oldId && api()) {
      api().cancel_import_preview(oldId);
    }
  }

  function openExcelImportWizard(defaultMode, startPaste) {
    const meta = (ui.state && ui.state.meta) || {};
    const curStage = meta.stage || "defense";
    const curRound = Number(meta.round || 1);
    const defaultHistStage = curRound >= 2 ? curStage : "proposal";
    const defaultHistRound = curRound >= 2 ? curRound - 1 : 1;

    ui.modal = {
      kind: "excel_import",
      tab: startPaste ? "paste" : "file", // file | paste
      applyMode: defaultMode || "replace_students",
      preserveLocks: true,
      confirmExternalAdvisors: false,
      historySourceCohort: Number(meta.cohort || 2027),
      historySourceStage: defaultHistStage,
      historySourceRound: defaultHistRound,
      historyMergePolicy: "merge", // merge | replace
      confirmSwitchSource: false,
      inspection: null,
      selectedSheet: "",
      pasteText: "",
      previewedPasteText: null,
      columnOverrides: {},
      majorOverrides: {},
      advisorOverrides: {},
      chairOverrides: {},
      chairTeacherIdOverrides: {},
      previewId: "",
      contentHash: "",
      parsed: null,
      diffVsCurrent: null,
      allowedModes: [],
      modeReadiness: {},
      advisorAnalysis: null,
      historyAnalysis: null,
      impactSummary: null,
      staleNotice: "",
      error: "",
      loading: false,
    };
    render();
  }

  async function handlePickExcelForImport() {
    const m = ui.modal;
    if (!m || m.kind !== "excel_import") return;
    m.error = "";
    const res = await api().pick_excel_file_dialog();
    if (!res || res.cancelled) return;
    if (!res.ok) {
      m.error = res.message || "选择文件失败";
      render();
      return;
    }
    const insp = res.inspection;
    if (!insp || !insp.ok) {
      m.inspection = null;
      invalidateImportPreview(m, "");
      m.error = (insp && insp.message) || "无法识别所选工作簿";
      render();
      return;
    }
    m.inspection = insp;
    const firstSel = (insp.sheets || []).find((s) => s.selectable) || (insp.sheets || [])[0];
    m.selectedSheet = firstSel ? firstSel.sheet : "";
    m.columnOverrides = {};
    m.majorOverrides = {};
    m.advisorOverrides = {};
    m.chairOverrides = {};
    m.chairTeacherIdOverrides = {};
    m.confirmExternalAdvisors = false;
    m.confirmSwitchSource = false;
    invalidateImportPreview(m, "");
    render();
    if (firstSel && firstSel.selectable) {
      await runExcelImportPreview();
    }
  }

  function applyPreviewEnvelopeToModal(m, res) {
    m.previewId = res.preview_id || "";
    m.contentHash = res.content_hash || "";
    m.parsed = res.parsed || null;
    m.diffVsCurrent = res.diff_vs_current || null;
    m.allowedModes = res.allowed_modes || [];
    m.modeReadiness = res.mode_readiness || {};
    m.advisorAnalysis = res.advisor_analysis || null;
    m.historyAnalysis = res.history_analysis || null;
    m.impactSummary = res.impact_summary || null;
    m.staleNotice = "";
    if (res.suggested_history_source && !m.historyUserTouched) {
      m.historySourceStage = res.suggested_history_source.stage;
      m.historySourceRound = res.suggested_history_source.round;
    }
  }

  async function runExcelImportPreview() {
    const m = ui.modal;
    if (!m || m.kind !== "excel_import") return;
    m.loading = true;
    m.error = "";
    m.staleNotice = "";
    render();
    try {
      let res;
      if (m.tab === "paste") {
        const snapshotPaste = m.pasteText;
        res = await api().preview_paste_import(
          snapshotPaste,
          m.columnOverrides,
          m.majorOverrides,
          m.advisorOverrides,
          m.chairOverrides,
          m.chairTeacherIdOverrides
        );
        if (res && res.ok) {
          m.previewedPasteText = snapshotPaste;
        }
      } else {
        if (!m.inspection || !m.inspection.path) {
          m.error = "请先选择 .xlsx 工作簿";
          m.loading = false;
          render();
          return;
        }
        res = await api().preview_excel_import(
          m.inspection.path,
          m.selectedSheet || null,
          m.columnOverrides,
          m.majorOverrides,
          m.chairOverrides,
          m.advisorOverrides,
          m.chairTeacherIdOverrides
        );
      }
      if (!res || !res.ok) {
        invalidateImportPreview(m, "");
        m.error = (res && res.message) || "预览失败";
      } else {
        applyPreviewEnvelopeToModal(m, res);
      }
    } finally {
      m.loading = false;
      render();
    }
  }

  async function confirmExcelImportApply() {
    const m = ui.modal;
    if (!m || !m.previewId) {
      if (m) {
        m.error = "预览已失效或尚未解析，请先重新解析预览后再确认导入。";
        render();
      }
      return;
    }
    if (m.tab === "paste" && m.pasteText !== m.previewedPasteText) {
      invalidateImportPreview(m, "粘贴内容已修改，旧预览已自动失效，请重新点击“解析预览”。");
      m.error = "粘贴内容在预览后发生了变化，禁止应用旧预览。";
      render();
      return;
    }
    m.loading = true;
    m.error = "";
    render();
    try {
      const res = await api().apply_import_preview(
        m.previewId,
        m.applyMode,
        m.preserveLocks,
        m.confirmExternalAdvisors,
        m.applyMode === "import_history_chairs" ? m.historySourceStage : null,
        m.applyMode === "import_history_chairs" ? Number(m.historySourceRound) : null,
        m.historyMergePolicy,
        m.confirmSwitchSource,
        m.contentHash || null,
        m.applyMode === "import_history_chairs" ? Number(m.historySourceCohort || (ui.state && ui.state.meta ? ui.state.meta.cohort : 2027)) : null
      );
      if (res && res.ok) {
        ui.modal = null;
        const okMsg =
          m.applyMode === "import_history_chairs"
            ? "已导入 " + (res.matched_history_chairs || 0) + " 条历史答辩组长关联（原有学生与分组保持不变，请重新执行独立校验）。"
            : "已完成学院表格导入，请复核名单并重新排组或校验。";
        applyStateResponse(res, okMsg);
      } else {
        m.error = (res && res.message) || "导入失败";
        render();
      }
    } finally {
      m.loading = false;
      render();
    }
  }

  async function closeExcelImportModal() {
    const m = ui.modal;
    if (m && m.previewId && api()) {
      await api().cancel_import_preview(m.previewId);
    }
    ui.modal = null;
    render();
  }

  async function handleExportCollegePackage() {
    const ef = ui.exportForm;
    if (!ef.selectedTemplates || ef.selectedTemplates.length === 0) {
      setNotice("请至少勾选一种需要导出的分发材料。", "error");
      render();
      return;
    }
    ui.busy = true;
    render();
    try {
      const res = await api().export_college_materials({
        templates: ef.selectedTemplates,
        style_mode: ef.styleMode,
        scope: ef.scope,
        group_id: ef.scope === "single_group" ? ef.groupId : null,
        page_break_by_group: ef.pageBreakByGroup,
        split_long_groups: ef.splitLongGroups,
        include_reserve_teachers: ef.includeReserveTeachers,
        student_edition_include_advisor: ef.studentIncludeAdvisor,
        allow_partial_publish: ef.allowPartialPublish,
      });
      if (!res || res.cancelled) {
        render();
        return;
      }
      if (!res.ok) {
        setNotice(res.message || "导出材料包失败", "error");
        render();
        return;
      }
      ef.lastBundle = { export: res.export, verification: res.verification };
      const ver = res.verification || {};
      setNotice(
        ver.ok
          ? "已生成 " + (res.export.files || []).length + " 份分发材料，独立回读核验全部通过。"
          : "材料已生成，但回读核验发现 " + (ver.total_errors || 0) + " 项异常，请查看核验明细。",
        ver.ok ? "info" : "error"
      );
      await refreshState();
    } finally {
      ui.busy = false;
      render();
    }
  }

  async function openPrintPreviewForFile(xlsxPath) {
    ui.busy = true;
    render();
    try {
      const res = await api().get_export_print_preview(xlsxPath, 3);
      if (!res || !res.ok) {
        setNotice((res && res.message) || "加载打印预览失败", "error");
        return;
      }
      ui.modal = { kind: "print_preview", preview: res.preview };
    } finally {
      ui.busy = false;
      render();
    }
  }

  function renderExportPage() {
    const frag = document.createDocumentFragment();
    const st = ui.state.status;
    syncExportFormDefaults();
    const ef = ui.exportForm;
    const r6 = ui.state.round6;

    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "导出材料"));
    const revTxt = ui.state.base_rev ? "绑定已保存第 " + ui.state.base_rev + " 版" : "未保存草稿";
    tg.appendChild(el("span", "page-subtitle", revTxt + (st.audit_passed ? " · 独立校验通过" : " · 待校验")));
    tools.appendChild(tg);

    const rightBtns = el("div", "toolbar-controls");
    if (ui.state.assignment_mode === "official" && !st.audit_passed) {
      const auditB = el("button", "btn-secondary", "独立检查");
      auditB.type = "button";
      auditB.addEventListener("click", handleRunAudit);
      rightBtns.appendChild(auditB);
    }
    if (!st.is_draft) {
      const bakB = el("button", "btn-secondary", "备份项目");
      bakB.type = "button";
      bakB.addEventListener("click", handleBackupProject);
      rightBtns.appendChild(bakB);
    }
    const pkgBtn = el("button", st.can_export_college_package ? "btn-primary" : "btn-secondary", "生成分发材料包");
    pkgBtn.type = "button";
    pkgBtn.disabled = !st.can_export_college_package || ui.busy;
    pkgBtn.setAttribute("data-action", "export-college-package");
    pkgBtn.addEventListener("click", handleExportCollegePackage);
    rightBtns.appendChild(pkgBtn);
    tools.appendChild(rightBtns);
    frag.appendChild(tools);

    if (!st.can_export_college_package) {
      const warn = el("div", "conflict-panel");
      warn.appendChild(el("div", "conflict-panel-title", "当前暂不可生成分发材料包"));
      warn.appendChild(el("div", "popover-desc", st.export_package_block_reason || "请先保存当前版本并通过独立校验。"));
      frag.appendChild(warn);
    }

    const wrap = el("div", "export-center-wrap");

    // 导出选项条
    const optBar = el("div", "export-options-bar");
    const scopeLbl = el("label", "", "导出范围");
    const scopeSel = el("select");
    [
      { v: "all", t: "整场全部组别" },
      { v: "single_group", t: "仅导出单个组" },
    ].forEach((o) => {
      const op = el("option", "", o.t);
      op.value = o.v;
      if (ef.scope === o.v) op.selected = true;
      scopeSel.appendChild(op);
    });
    scopeSel.addEventListener("change", (e) => {
      ef.scope = e.target.value;
      render();
    });
    scopeLbl.appendChild(scopeSel);
    optBar.appendChild(scopeLbl);

    if (ef.scope === "single_group") {
      const gSel = el("select");
      ui.state.groups.forEach((g) => {
        const op = el("option", "", g.id + " · " + g.room);
        op.value = g.id;
        if (ef.groupId === g.id) op.selected = true;
        gSel.appendChild(op);
      });
      gSel.addEventListener("change", (e) => {
        ef.groupId = e.target.value;
      });
      optBar.appendChild(gSel);
    }

    const styleLbl = el("label", "", "样式");
    const styleSel = el("select");
    [
      { v: "college", t: "学院标准打印模板" },
      { v: "plain", t: "纯净无样式内容" },
    ].forEach((o) => {
      const op = el("option", "", o.t);
      op.value = o.v;
      if (ef.styleMode === o.v) op.selected = true;
      styleSel.appendChild(op);
    });
    styleSel.addEventListener("change", (e) => {
      ef.styleMode = e.target.value;
    });
    styleLbl.appendChild(styleSel);
    optBar.appendChild(styleLbl);

    [
      { key: "pageBreakByGroup", text: "按组分页打印" },
      { key: "splitLongGroups", text: "超长组跨页续表" },
      { key: "includeReserveTeachers", text: "教师快查含预备教师" },
      { key: "studentIncludeAdvisor", text: "学生版保留指导老师" },
    ].forEach((ck) => {
      const lbl = el("label");
      const inp = el("input");
      inp.type = "checkbox";
      inp.checked = Boolean(ef[ck.key]);
      inp.addEventListener("change", (e) => {
        ef[ck.key] = e.target.checked;
      });
      lbl.appendChild(inp);
      lbl.appendChild(document.createTextNode(ck.text));
      optBar.appendChild(lbl);
    });
    wrap.appendChild(optBar);

    // 按用途分组展示可选模板与字段清单
    if (r6 && r6.catalog) {
      const groupsDef = [
        { id: "internal", title: "内部汇总与自查" },
        { id: "scene", title: "现场签到表" },
        { id: "teacher", title: "发给评委与教师快查" },
        { id: "student", title: "发给学生公示与快查" },
        { id: "result_convert", title: "已获准答辩结果查询表（仅导出已确认且授权公开的结果）" },
        { id: "legacy", title: "历年兼容版式（按需）" },
      ];
      const r7 = ui.state.round7;
      if (r7 && r7.counts) {
        const resInfo = el(
          "div",
          "results-summary-bar",
          "当前结果确认状态：已保存结果批次第 " +
            (r7.batch_rev || 0) +
            " 批 · 已确认 " +
            r7.counts.confirmed_count +
            " / " +
            r7.counts.total +
            " 人 · 已授权公开 " +
            r7.counts.publish_authorized_count +
            " 人（仅导出已确认且获准公开的结论与可公开备注，内部备注物理排除）"
        );
        wrap.appendChild(resInfo);
      }
      const stage = ui.state.meta.stage || "proposal";
      groupsDef.forEach((gd) => {
        const items = r6.catalog.filter(
          (it) => it.category === gd.id && (it.stage_hint === "both" || it.stage_hint === stage)
        );
        if (items.length === 0) return;
        const sec = el("div", "export-group-section");
        sec.appendChild(el("div", "export-group-title", gd.title));
        const list = el("div", "export-checklist");
        items.forEach((it) => {
          const row = el("label", "export-check-row");
          const cb = el("input");
          cb.type = "checkbox";
          cb.checked = ef.selectedTemplates.includes(it.key);
          cb.setAttribute("data-template-key", it.key);
          cb.addEventListener("change", (e) => {
            if (e.target.checked) {
              if (!ef.selectedTemplates.includes(it.key)) ef.selectedTemplates.push(it.key);
            } else {
              ef.selectedTemplates = ef.selectedTemplates.filter((k) => k !== it.key);
            }
          });
          row.appendChild(cb);
          const body = el("div", "export-check-body");
          body.appendChild(el("span", "export-check-label", it.label));
          body.appendChild(el("span", "export-check-desc", it.fields_desc));
          row.appendChild(body);
          list.appendChild(row);
        });
        sec.appendChild(list);
        wrap.appendChild(sec);
      });
    }

    // 最近一次导出的独立回读核验结果与打印预览入口
    if (ef.lastBundle && ef.lastBundle.verification) {
      const ver = ef.lastBundle.verification;
      const box = el("div", "verify-report-box");
      box.setAttribute("data-testid", "export-verify-report");
      box.appendChild(
        el(
          "div",
          "export-group-title",
          "独立回读核验报告（第 " +
            ver.saved_rev +
            " 版 · " +
            ver.passed_files +
            "/" +
            ver.checked_files +
            " 份通过 · " +
            ver.expected_students +
            " 人 / " +
            ver.expected_groups +
            " 组）"
        )
      );
      (ver.file_reports || []).forEach((fr) => {
        const r = el("div", "verify-file-row");
        r.appendChild(el("span", "", fr.file));
        r.appendChild(el("span", fr.ok ? "verify-badge-ok" : "verify-badge-fail", fr.ok ? "回读通过" : fr.errors.length + " 项异常"));
        const metaText =
          fr.template_key === "teacher_query_internal"
            ? (fr.sheet_count || 2) + " 张表 · 白名单公式"
            : (fr.max_row || 0) + " 行 · " + (fr.page_breaks || 0) + " 处分页";
        r.appendChild(el("span", "section-meta", metaText));
        const pvBtn = el("button", "btn-text", "打印预览");
        pvBtn.type = "button";
        pvBtn.setAttribute("data-action", "print-preview");
        pvBtn.setAttribute("data-file", fr.file);
        pvBtn.addEventListener("click", () => openPrintPreviewForFile(fr.path));
        r.appendChild(pvBtn);
        box.appendChild(r);
      });
      wrap.appendChild(box);
    }

    frag.appendChild(wrap);
    return frag;
  }

  function renderFilterEmpty() {
    const box = el("div", "filter-empty");
    box.appendChild(el("span", "", "没有符合当前筛选条件的内容。"));
    if (ui.searchQuery || ui.onlyConflicts) {
      const clr = el("button", "btn-text", "清除筛选");
      clr.type = "button";
      clr.addEventListener("click", () => {
        ui.searchQuery = "";
        ui.onlyConflicts = false;
        render();
      });
      box.appendChild(clr);
    }
    return box;
  }

  function renderPopover() {
    if (!ui.popover || !ui.state || !ui.state.is_open) return null;
    const layer = el("div", "popover-layer centered");
    const card = el("div", "popover-card wide");
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");

    const head = el("div", "popover-head");
    const closeBtn = el("button", "icon-btn", "✕");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", cancelTrialAndClosePopover);

    if (ui.popover.kind === "conflict_list") {
      head.appendChild(el("h2", "", ui.popover.title || "冲突提示"));
      head.appendChild(closeBtn);
      card.appendChild(head);
      const items = ui.popover.items || [];
      if (items.length === 0) {
        card.appendChild(el("p", "popover-desc", "当前未发现冲突。"));
      } else {
        const ul = el("ul", "conflict-panel-list");
        items.slice(0, 14).forEach((it) => ul.appendChild(el("li", "", typeof it === "string" ? it : it.message)));
        card.appendChild(ul);
      }
      card.appendChild(el("hr", "popover-divider"));
      const foot = el("div", "popover-footer");
      foot.appendChild(el("span", "popover-scope", "硬性限制不会被自动放宽"));
      const okB = el("button", "btn-primary", "知道了");
      okB.type = "button";
      okB.addEventListener("click", () => {
        ui.popover = null;
        render();
      });
      foot.appendChild(okB);
      card.appendChild(foot);
      layer.appendChild(card);
      return layer;
    }

    const isTeacherTrial = ui.popover.kind === "teacher_groups";
    head.appendChild(el("h2", "", isTeacherTrial ? "自动教师分组预览" : "联合自动排组预览"));
    head.appendChild(closeBtn);
    card.appendChild(head);

    if (ui.trial && ui.trial.status === "running") {
      card.appendChild(el("p", "popover-desc", ui.trial.message || "正在后台计算..."));
    } else if (ui.trial && ui.trial.status === "failed") {
      card.appendChild(el("p", "popover-error", ui.trial.message || "无法生成可行方案"));
      if (ui.trial.issues && ui.trial.issues.length > 0) {
        const ul = el("ul", "conflict-panel-list");
        ui.trial.issues.slice(0, 6).forEach((iss) => ul.appendChild(el("li", "", iss.message)));
        card.appendChild(ul);
      }
    } else if (ui.trial && ui.trial.status === "ready" && ui.trial.summary) {
      card.appendChild(el("p", "popover-desc", ui.trial.message));
    }

    card.appendChild(el("hr", "popover-divider"));
    const foot = el("div", "popover-footer");
    const cancelB = el("button", "btn-text", "取消");
    cancelB.type = "button";
    cancelB.addEventListener("click", cancelTrialAndClosePopover);
    foot.appendChild(cancelB);
    if (ui.trial && ui.trial.status === "ready") {
      const applyB = el("button", "btn-primary", "应用预览");
      applyB.type = "button";
      applyB.addEventListener("click", confirmApplyTrial);
      foot.appendChild(applyB);
    }
    card.appendChild(foot);
    layer.appendChild(card);
    return layer;
  }

  function renderModal() {
    if (!ui.modal) return null;
    const shade = el("div", "modal-shade");
    const m = ui.modal;
    const sheetClass =
      m.kind === "print_preview"
        ? "modal-sheet print-modal"
        : m.kind === "excel_import"
        ? "modal-sheet xl"
        : m.kind === "teacher_paste" || m.kind === "student_paste"
        ? "modal-sheet wide"
        : "modal-sheet";
    const sheet = el("div", sheetClass);
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-modal", "true");

    if (m.kind === "excel_import") {
      sheet.setAttribute("data-testid", "excel-import-modal");
      sheet.appendChild(el("h2", "", "导入学院 Excel 表格"));

      const tabSeg = el("div", "segmented");
      [
        { id: "file", label: "选择 .xlsx 文件" },
        { id: "paste", label: "从 Excel / WPS 粘贴" },
      ].forEach((tb) => {
        const b = el("button", m.tab === tb.id ? "active" : "", tb.label);
        b.type = "button";
        b.setAttribute("data-import-tab", tb.id);
        b.addEventListener("click", () => {
          if (m.tab !== tb.id) {
            m.tab = tb.id;
            m.error = "";
            invalidateImportPreview(m, "");
            render();
          }
        });
        tabSeg.appendChild(b);
      });
      sheet.appendChild(tabSeg);

      // 目标用途选择（严格按来源表型匹配，避免误把教师表导入学生或把学生表导入历史）
      const modeCard = el("div", "fields-card");
      modeCard.style.marginTop = "12px";
      const rMode = el("div", "field-row");
      rMode.appendChild(el("label", "", "导入用途"));
      const modeSel = el("select");
      modeSel.setAttribute("data-import-field", "apply-mode");
      Object.keys(IMPORT_MODE_LABELS).forEach((mk) => {
        const op = el("option", "", IMPORT_MODE_LABELS[mk]);
        op.value = mk;
        if (m.applyMode === mk) op.selected = true;
        modeSel.appendChild(op);
      });
      modeSel.addEventListener("change", (e) => {
        m.applyMode = e.target.value;
        m.error = "";
        render();
      });
      rMode.appendChild(modeSel);
      modeCard.appendChild(rMode);

      if (m.applyMode === "import_history_chairs") {
        const rStage = el("div", "field-row");
        rStage.appendChild(el("label", "", "历史来源阶段与次数"));
        const hWrap = el("div", "toolbar-controls");
        const stSel = el("select");
        stSel.setAttribute("data-import-field", "history-stage");
        [
          { v: "proposal", t: "开题答辩" },
          { v: "defense", t: "毕业论文答辩" },
        ].forEach((o) => {
          const op = el("option", "", o.t);
          op.value = o.v;
          if (m.historySourceStage === o.v) op.selected = true;
          stSel.appendChild(op);
        });
        stSel.addEventListener("change", (e) => {
          m.historySourceStage = e.target.value;
          m.historyUserTouched = true;
        });
        hWrap.appendChild(stSel);

        const rdSel = el("select");
        rdSel.setAttribute("data-import-field", "history-round");
        [1, 2, 3].forEach((n) => {
          const op = el("option", "", "第 " + n + " 次");
          op.value = String(n);
          if (Number(m.historySourceRound) === n) op.selected = true;
          rdSel.appendChild(op);
        });
        rdSel.addEventListener("change", (e) => {
          m.historySourceRound = Number(e.target.value);
          m.historyUserTouched = true;
        });
        hWrap.appendChild(rdSel);
        rStage.appendChild(hWrap);
        modeCard.appendChild(rStage);
      }
      sheet.appendChild(modeCard);

      if (m.tab === "file") {
        const fCard = el("div", "fields-card");
        const r1 = el("div", "field-row");
        r1.appendChild(el("label", "", m.inspection ? m.inspection.filename : "尚未选择工作簿"));
        const pickB = el("button", "btn-secondary", "选择文件");
        pickB.type = "button";
        pickB.addEventListener("click", handlePickExcelForImport);
        r1.appendChild(pickB);
        fCard.appendChild(r1);

        if (m.inspection && m.inspection.sheets && m.inspection.sheets.length > 0) {
          const r2 = el("div", "field-row");
          r2.appendChild(el("label", "", "工作表"));
          const sSel = el("select");
          sSel.setAttribute("data-import-field", "sheet-select");
          m.inspection.sheets.forEach((sh) => {
            const label =
              sh.sheet +
              "（" +
              sh.detected_kind +
              (sh.selectable ? "" : " · 不可选") +
              "）";
            const op = el("option", "", label);
            op.value = sh.sheet;
            op.disabled = !sh.selectable;
            if (m.selectedSheet === sh.sheet) op.selected = true;
            sSel.appendChild(op);
          });
          sSel.addEventListener("change", (e) => {
            m.selectedSheet = e.target.value;
            m.columnOverrides = {};
            m.majorOverrides = {};
            m.advisorOverrides = {};
            m.chairOverrides = {};
            m.chairTeacherIdOverrides = {};
            invalidateImportPreview(m, "");
            runExcelImportPreview();
          });
          r2.appendChild(sSel);
          fCard.appendChild(r2);
        }
        sheet.appendChild(fCard);
      } else {
        const ta = el("textarea");
        ta.setAttribute("data-testid", "import-paste-textarea");
        ta.rows = 6;
        ta.style.width = "100%";
        ta.style.marginTop = "10px";
        ta.placeholder = "直接从 Excel 或 WPS 复制含表头区域粘贴至此（支持制表符分隔）";
        ta.value = m.pasteText || "";
        ta.addEventListener("input", (e) => {
          m.pasteText = e.target.value;
          // 粘贴文本任何改动立即清除旧报错并作废旧预览，防止“预览A后改B直接确认”
          if (m.previewId || m.parsed || m.error || m.staleNotice) {
            m.error = "";
            invalidateImportPreview(m, m.previewId || m.parsed ? "粘贴内容已修改，旧预览已失效，请重新点击“解析预览”。" : "");
            const errEl = sheet.querySelector(".popover-error");
            if (errEl) errEl.remove();
            if (m.staleNotice) render();
          }
        });
        sheet.appendChild(ta);
        const pvBtn = el("button", "btn-secondary", "解析预览");
        pvBtn.type = "button";
        pvBtn.setAttribute("data-action", "parse-paste-preview");
        pvBtn.style.marginTop = "8px";
        pvBtn.addEventListener("click", runExcelImportPreview);
        sheet.appendChild(pvBtn);
      }

      if (m.staleNotice) sheet.appendChild(el("div", "soft-warn-box", m.staleNotice));
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

      const readiness = (m.modeReadiness && m.modeReadiness[m.applyMode]) || null;

      if (m.parsed) {
        const p = m.parsed;
        const st = p.stats || {};
        const strip = el("div", "import-summary-strip");
        strip.appendChild(el("span", "", "识别类型：" + p.kind));
        if (st.valid_students !== undefined) strip.appendChild(el("span", "", "有效学生 " + st.valid_students + " 人"));
        if (st.group_count) strip.appendChild(el("span", "", "分组 " + st.group_count + " 组"));
        if (st.formal_teachers !== undefined) strip.appendChild(el("span", "", "正式教师 " + st.formal_teachers + " 人"));
        if (st.reserve_teachers) strip.appendChild(el("span", "", "预备教师 " + st.reserve_teachers + " 人"));
        if (st.empty_slot_rows_skipped) strip.appendChild(el("span", "", "跳过空白占位行 " + st.empty_slot_rows_skipped));
        if (st.blank_rows_skipped) strip.appendChild(el("span", "", "跳过空行 " + st.blank_rows_skipped));
        if (st.recovered_leading_zeros_count) {
          strip.appendChild(el("span", "", "无损还原前导零 " + st.recovered_leading_zeros_count + " 条"));
        }
        strip.appendChild(el("span", "", "错误 " + (st.error_count || 0) + " 项"));
        sheet.appendChild(strip);

        // 用途与来源表型不匹配时给出明确拦截原因
        if (readiness && !readiness.allowed) {
          sheet.appendChild(el("p", "popover-error", readiness.reason));
        }

        // 学生替换/合并影响摘要与锁定保护
        if ((m.applyMode === "replace_students" || m.applyMode === "merge_students") && m.impactSummary && readiness && readiness.allowed) {
          const imp = m.impactSummary;
          const impBox = el("div", "delta-grid");
          const afterCnt = m.applyMode === "replace_students" ? imp.replace_after_count : imp.merge_after_count;
          const remCnt = m.applyMode === "replace_students" ? imp.replace_removed_count : 0;
          impBox.appendChild(
            el(
              "div",
              "delta-row",
              "导入影响：原 " +
                imp.before_student_count +
                " 人 → 导入后 " +
                afterCnt +
                " 人 · 将移除 " +
                remCnt +
                " 人 · 原锁定学生 " +
                imp.before_locked_count +
                " 人（匹配学号保留 " +
                imp.replace_preserved_locked_count +
                " 人）"
            )
          );
          const lkLbl = el("label");
          const lkCb = el("input");
          lkCb.type = "checkbox";
          lkCb.checked = Boolean(m.preserveLocks);
          lkCb.addEventListener("change", (e) => (m.preserveLocks = e.target.checked));
          lkLbl.appendChild(lkCb);
          lkLbl.appendChild(document.createTextNode(" 保留已有匹配学号的学生锁定状态"));
          impBox.appendChild(lkLbl);
          sheet.appendChild(impBox);
        }

        if (p.ambiguous_columns && p.ambiguous_columns.length > 0) {
          const box = el("div", "soft-warn-box");
          p.ambiguous_columns.forEach((ac) => {
            const row = el("div", "delta-row");
            row.appendChild(el("span", "", "歧义列 " + ac.col_letter + "（" + ac.header + "）请确认含义："));
            const sel = el("select");
            [
              { v: "", t: "请选择" },
              { v: "advisor", t: "指导老师" },
              { v: "ignore", t: "忽略此列" },
            ].forEach((o) => {
              const op = el("option", "", o.t);
              op.value = o.v;
              if (m.columnOverrides[String(ac.col_index)] === o.v) op.selected = true;
              sel.appendChild(op);
            });
            sel.addEventListener("change", (e) => {
              m.columnOverrides[String(ac.col_index)] = e.target.value;
              invalidateImportPreview(m, "");
              runExcelImportPreview();
            });
            row.appendChild(sel);
            box.appendChild(row);
          });
          sheet.appendChild(box);
        }

        if (m.applyMode !== "import_history_chairs" && p.unmatched_majors && p.unmatched_majors.length > 0 && ui.state && ui.state.college) {
          const box = el("div", "soft-warn-box");
          p.unmatched_majors.forEach((um) => {
            const row = el("div", "delta-row");
            row.appendChild(el("span", "", "未识别专业“" + um.raw + "”（" + um.rows.length + " 行），请映射到启用专业："));
            const sel = el("select");
            const emptyOp = el("option", "", "请选择专业");
            emptyOp.value = "";
            sel.appendChild(emptyOp);
            ui.state.college.majors
              .filter((mj) => mj.enabled)
              .forEach((mj) => {
                const op = el("option", "", mj.name);
                op.value = mj.major_id;
                if (m.majorOverrides[um.raw] === mj.major_id) op.selected = true;
                sel.appendChild(op);
              });
            sel.addEventListener("change", (e) => {
              m.majorOverrides[um.raw] = e.target.value;
              invalidateImportPreview(m, "");
              runExcelImportPreview();
            });
            row.appendChild(sel);
            box.appendChild(row);
          });
          sheet.appendChild(box);
        }

        // 导师为空 / 同名多候选 / 校外导师确认区（仅学生导入用途显示）
        if ((m.applyMode === "replace_students" || m.applyMode === "merge_students") && m.advisorAnalysis && readiness && readiness.allowed) {
          const aa = m.advisorAnalysis;
          const allTeachers = (ui.state && ui.state.college && ui.state.college.teachers) || [];

          if (aa.missing_advisors && aa.missing_advisors.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "missing-advisors-box");
            box.appendChild(el("div", "", "以下学生缺少指导老师（共 " + aa.missing_advisors.length + " 人，禁止占位符代替，请补选教师编号）："));
            const list = el("div", "import-scroll-list");
            aa.missing_advisors.slice(0, 15).forEach((ma) => {
              const row = el("div", "delta-row");
              row.appendChild(el("span", "", "第 " + ma.row + " 行 · " + ma.student_name + "（" + ma.student_id + "）"));
              const sel = el("select");
              sel.setAttribute("data-missing-advisor-sid", ma.student_id);
              const defOp = el("option", "", "选择教师编号");
              defOp.value = "";
              sel.appendChild(defOp);
              allTeachers.forEach((t) => {
                const op = el("option", "", t.name + "（" + t.id + (t.title ? " · " + t.title : "") + "）");
                op.value = t.id;
                if (m.advisorOverrides[ma.student_id] === t.id) op.selected = true;
                sel.appendChild(op);
              });
              sel.addEventListener("change", (e) => {
                m.advisorOverrides[ma.student_id] = e.target.value;
                invalidateImportPreview(m, "");
                runExcelImportPreview();
              });
              row.appendChild(sel);
              list.appendChild(row);
            });
            box.appendChild(list);
            sheet.appendChild(box);
          }

          if (aa.ambiguous_advisors && aa.ambiguous_advisors.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "ambiguous-advisors-box");
            box.appendChild(el("div", "", "以下导师姓名命中多位同名教师（共 " + aa.ambiguous_advisors.length + " 行），请明确指定具体教师编号："));
            const list = el("div", "import-scroll-list");
            aa.ambiguous_advisors.slice(0, 15).forEach((amb) => {
              const row = el("div", "delta-row");
              row.appendChild(el("span", "", "第 " + amb.row + " 行 · " + amb.student_name + "（" + amb.student_id + "）· 导师“" + amb.advisor_name + "”"));
              const sel = el("select");
              sel.setAttribute("data-ambiguous-advisor-sid", amb.student_id);
              const defOp = el("option", "", "请选择具体编号");
              defOp.value = "";
              sel.appendChild(defOp);
              (amb.candidates || []).forEach((cand) => {
                const op = el(
                  "option",
                  "",
                  cand.id + " · " + cand.name + (cand.title ? "（" + cand.title + "）" : "") + (cand.major_names && cand.major_names.length ? " · " + cand.major_names.join("/") : "")
                );
                op.value = cand.id;
                if (m.advisorOverrides[amb.student_id] === cand.id) op.selected = true;
                sel.appendChild(op);
              });
              sel.addEventListener("change", (e) => {
                m.advisorOverrides[amb.student_id] = e.target.value;
                invalidateImportPreview(m, "");
                runExcelImportPreview();
              });
              row.appendChild(sel);
              list.appendChild(row);
            });
            box.appendChild(list);
            sheet.appendChild(box);
          }

          if (aa.external_advisors && aa.external_advisors.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "external-advisors-box");
            const namesPreview = aa.external_advisors
              .slice(0, 6)
              .map((x) => x.advisor_name + "（" + x.student_id + "）")
              .join("、");
            box.appendChild(el("div", "", "检测到 " + aa.external_advisors.length + " 行导师不在当前评委库中：" + namesPreview));
            const extLbl = el("label");
            const extCb = el("input");
            extCb.type = "checkbox";
            extCb.checked = Boolean(m.confirmExternalAdvisors);
            extCb.setAttribute("data-action", "confirm-external-advisors");
            extCb.addEventListener("change", (e) => {
              m.confirmExternalAdvisors = e.target.checked;
              render();
            });
            extLbl.appendChild(extCb);
            extLbl.appendChild(document.createTextNode(" 确认以上为真实校外/非参评导师（不强制加入评委池）"));
            box.appendChild(extLbl);
            sheet.appendChild(box);
          }
        }

        // 历史答辩组长导入：单一生效来源模型 + 差异解释 + 逐组确认 + 同名编号选择 + 显式切换确认
        if (m.applyMode === "import_history_chairs" && m.historyAnalysis && readiness && readiness.allowed) {
          const ha = m.historyAnalysis;
          const hStrip = el("div", "delta-grid");
          hStrip.setAttribute("data-testid", "history-match-summary");
          const curCoh = Number(m.historySourceCohort || (ui.state && ui.state.meta ? ui.state.meta.cohort : 2027));
          const sameSource =
            ha.existing_history_count > 0 &&
            !ha.existing_source_unknown &&
            !ha.existing_source_mixed_untraceable &&
            Number(ha.existing_source_cohort || curCoh) === curCoh &&
            String(ha.existing_source_stage || "") === String(m.historySourceStage || "") &&
            Number(ha.existing_source_round || 0) === Number(m.historySourceRound || 0);
          const sourceConflict = ha.existing_history_count > 0 && !sameSource;

          if (ha.mixed_warning) {
            hStrip.appendChild(el("div", "popover-error", ha.mixed_warning));
          }
          hStrip.appendChild(
            el(
              "div",
              "delta-row",
              "学号关联明细：已匹配 " +
                ha.matched_count +
                " 人 · 本届缺失 " +
                ha.missing_count +
                " 人 · 历史多余 " +
                ha.unknown_count +
                " 人 · 冲突 " +
                ha.conflict_count +
                " 人" +
                (sameSource
                  ? " · 同源新增 " + (ha.added_count || 0) + " / 修改 " + ha.changed_count + " / 保留 " + (ha.retained_on_merge_count || 0) + " 人"
                  : "")
            )
          );
          if (ha.existing_history_count > 0) {
            const newStageCn = m.historySourceStage === "defense" ? "毕业论文答辩" : "开题答辩";
            const newDesc = curCoh + "届 第" + m.historySourceRound + "次" + newStageCn;
            if (sourceConflict) {
              hStrip.appendChild(
                el(
                  "div",
                  "popover-error",
                  "历史来源不一致，禁止默认合并：当前生效来源为“" +
                    (ha.existing_source_desc || "未知来源") +
                    "”（" +
                    ha.existing_history_count +
                    " 人），本次导入为“" +
                    newDesc +
                    "”（匹配 " +
                    ha.matched_count +
                    " 人）。若确认切换来源，仅启用本次匹配的 " +
                    ha.matched_count +
                    " 人，原未匹配的 " +
                    (ha.deactivated_on_switch_count || 0) +
                    " 人将不再生效并标为“缺少该轮历史”。"
                )
              );
              if (m.historyMergePolicy === "merge") {
                m.historyMergePolicy = "replace";
              }
            }
            const polRow = el("div", "delta-row");
            polRow.appendChild(el("span", "", "既有历史（" + (ha.existing_source_desc || "未知") + " · " + ha.existing_history_count + " 人）："));
            const polSel = el("select");
            polSel.setAttribute("data-import-field", "history-merge-policy");
            const policies = sourceConflict
              ? [{ v: "replace", t: "明确确认切换为单一新来源（其余 " + (ha.deactivated_on_switch_count || 0) + " 人标为缺少该轮历史）" }]
              : [
                  { v: "merge", t: "同来源按学号补录（新增 " + (ha.added_count || 0) + " / 修改 " + ha.changed_count + " / 保留 " + (ha.retained_on_merge_count || 0) + " 人）" },
                  { v: "replace", t: "切换并替换为本次单一来源" },
                ];
            policies.forEach((o) => {
              const op = el("option", "", o.t);
              op.value = o.v;
              if (m.historyMergePolicy === o.v) op.selected = true;
              polSel.appendChild(op);
            });
            polSel.addEventListener("change", (e) => {
              m.historyMergePolicy = e.target.value;
              m.confirmSwitchSource = false;
              render();
            });
            polRow.appendChild(polSel);
            hStrip.appendChild(polRow);
            if (m.historyMergePolicy === "replace") {
              const swLbl = el("label");
              const swCb = el("input");
              swCb.type = "checkbox";
              swCb.checked = Boolean(m.confirmSwitchSource);
              swCb.setAttribute("data-action", "confirm-switch-history-source");
              swCb.addEventListener("change", (e) => {
                m.confirmSwitchSource = e.target.checked;
                render();
              });
              swLbl.appendChild(swCb);
              swLbl.appendChild(
                document.createTextNode(
                  " 我已核对差异并确认切换为“" +
                    newDesc +
                    "”（仅启用 " +
                    ha.matched_count +
                    " 人，其余 " +
                    (ha.deactivated_on_switch_count || 0) +
                    " 人不再生效）"
                )
              );
              hStrip.appendChild(swLbl);
            }
          }
          sheet.appendChild(hStrip);

          if (ha.unconfirmed_chairs && ha.unconfirmed_chairs.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "unconfirmed-chairs-box");
            box.appendChild(el("div", "", "以下分组未明确标注组长（共 " + ha.unconfirmed_chairs.length + " 组），请逐组选择答辩组长（不默认首位）："));
            const list = el("div", "import-scroll-list");
            ha.unconfirmed_chairs.forEach((uc) => {
              const row = el("div", "delta-row");
              row.appendChild(el("span", "", uc.group_label + "（第 " + uc.header_row + " 行）"));
              const sel = el("select");
              sel.setAttribute("data-chair-group-id", uc.group_id);
              const defOp = el("option", "", "请选择组长");
              defOp.value = "";
              sel.appendChild(defOp);
              (uc.teachers || []).forEach((tnm) => {
                const op = el("option", "", tnm);
                op.value = tnm;
                if (m.chairOverrides[uc.group_id] === tnm) op.selected = true;
                sel.appendChild(op);
              });
              sel.addEventListener("change", (e) => {
                m.chairOverrides[uc.group_id] = e.target.value;
                invalidateImportPreview(m, "");
                runExcelImportPreview();
              });
              row.appendChild(sel);
              list.appendChild(row);
            });
            box.appendChild(list);
            sheet.appendChild(box);
          }

          if (ha.ambiguous_chair_teachers && ha.ambiguous_chair_teachers.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "ambiguous-chairs-box");
            box.appendChild(el("div", "", "以下历史组长存在同名教师，请选择具体教师编号（禁止用姓名冒充编号）："));
            const list = el("div", "import-scroll-list");
            ha.ambiguous_chair_teachers.forEach((ac) => {
              const row = el("div", "delta-row");
              row.appendChild(el("span", "", ac.group_label + " · 组长“" + ac.chair_name + "”"));
              const sel = el("select");
              sel.setAttribute("data-chair-tid-group-id", ac.group_id);
              const defOp = el("option", "", "请选择教师编号");
              defOp.value = "";
              sel.appendChild(defOp);
              (ac.candidates || []).forEach((cand) => {
                const op = el("option", "", cand.id + " · " + cand.name + (cand.title ? "（" + cand.title + "）" : ""));
                op.value = cand.id;
                if (m.chairTeacherIdOverrides[ac.group_id] === cand.id) op.selected = true;
                sel.appendChild(op);
              });
              sel.addEventListener("change", (e) => {
                m.chairTeacherIdOverrides[ac.group_id] = e.target.value;
                invalidateImportPreview(m, "");
                runExcelImportPreview();
              });
              row.appendChild(sel);
              list.appendChild(row);
            });
            box.appendChild(list);
            sheet.appendChild(box);
          }

          if (ha.unmatched_chair_teachers && ha.unmatched_chair_teachers.length > 0) {
            const box = el("div", "soft-warn-box");
            box.setAttribute("data-testid", "unmatched-chairs-box");
            box.appendChild(el("div", "", "以下历史组长不在当前教师库中，请关联已有教师编号或确认为历届场外组长："));
            const list = el("div", "import-scroll-list");
            const allTeachers = (ui.state && ui.state.college && ui.state.college.teachers) || [];
            ha.unmatched_chair_teachers.forEach((um) => {
              const row = el("div", "delta-row");
              row.appendChild(el("span", "", um.group_label + " · 组长“" + um.chair_name + "”"));
              const sel = el("select");
              sel.setAttribute("data-chair-tid-group-id", um.group_id);
              const defOp = el("option", "", "请选择对应教师");
              defOp.value = "";
              sel.appendChild(defOp);
              const extOp = el("option", "", "确认为历届场外/离任组长（" + um.chair_name + "）");
              extOp.value = "external_chair:" + um.chair_name;
              sel.appendChild(extOp);
              allTeachers.forEach((t) => {
                const op = el("option", "", t.id + " · " + t.name);
                op.value = t.id;
                sel.appendChild(op);
              });
              sel.addEventListener("change", (e) => {
                m.chairTeacherIdOverrides[um.group_id] = e.target.value;
                invalidateImportPreview(m, "");
                runExcelImportPreview();
              });
              row.appendChild(sel);
              list.appendChild(row);
            });
            box.appendChild(list);
            sheet.appendChild(box);
          }
        }

        if (p.errors && p.errors.length > 0) {
          const errList = el("div", "import-scroll-list");
          p.errors.slice(0, 20).forEach((er) => {
            errList.appendChild(el("div", "popover-error", "[" + (er.cell || "行" + er.row) + "] " + er.message));
          });
          sheet.appendChild(errList);
        }

        if (m.diffVsCurrent && m.diffVsCurrent.has_diff) {
          const ds = m.diffVsCurrent.summary;
          const dBox = el("div", "delta-grid");
          dBox.appendChild(
            el(
              "div",
              "delta-row",
              "与当前工作区差异：新增 " +
                ds.added_students +
                " 人 · 减少 " +
                ds.removed_students +
                " 人 · 换组 " +
                ds.moved_students +
                " 人 · 评委变更 " +
                ds.teacher_group_changes +
                " 组"
            )
          );
          sheet.appendChild(dBox);
        }
      }

      const foot = el("div", "modal-footer");
      const cancelB = el("button", "btn-secondary", "取消");
      cancelB.type = "button";
      cancelB.addEventListener("click", closeExcelImportModal);
      foot.appendChild(cancelB);

      const extPending =
        (m.applyMode === "replace_students" || m.applyMode === "merge_students") &&
        m.advisorAnalysis &&
        m.advisorAnalysis.external_advisors &&
        m.advisorAnalysis.external_advisors.length > 0 &&
        !m.confirmExternalAdvisors;
      const histReplacePending =
        m.applyMode === "import_history_chairs" &&
        m.historyAnalysis &&
        m.historyAnalysis.existing_history_count > 0 &&
        m.historyMergePolicy === "replace" &&
        !m.confirmSwitchSource;
      const canConfirm = Boolean(
        m.previewId &&
          m.parsed &&
          readiness &&
          readiness.allowed &&
          readiness.ready &&
          !extPending &&
          !histReplacePending
      );

      if (canConfirm) {
        const okB = el("button", "btn-primary", "确认导入");
        okB.type = "button";
        okB.disabled = m.loading;
        okB.setAttribute("data-action", "confirm-excel-import");
        okB.addEventListener("click", confirmExcelImportApply);
        foot.appendChild(okB);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "print_preview" && m.preview) {
      const pv = m.preview;
      sheet.setAttribute("data-testid", "print-preview-modal");
      sheet.appendChild(el("h2", "", "打印预览 · " + pv.filename));
      sheet.appendChild(
        el(
          "div",
          "popover-scope",
          "工作表：" +
            pv.sheet +
            " · " +
            (pv.orientation === "landscape" ? "横向 A4" : "纵向 A4") +
            " · 共 " +
            pv.total_pages +
            " 页（当前展示前 " +
            pv.shown_pages +
            " 页）"
        )
      );

      const pagesWrap = el("div", "pv-pages-wrap");
      (pv.pages || []).forEach((pg) => {
        const pgCard = el("div", "pv-page-sheet");
        pgCard.appendChild(
          el("div", "pv-page-meta", "第 " + pg.page_number + " / " + pv.total_pages + " 页 · 行 " + pg.start_row + "–" + pg.end_row)
        );
        const tbl = el("table", "pv-table");
        const cg = document.createElement("colgroup");
        (pv.col_pcts || []).forEach((pct) => {
          const colEl = document.createElement("col");
          colEl.style.width = pct + "%";
          cg.appendChild(colEl);
        });
        tbl.appendChild(cg);
        const tb = document.createElement("tbody");
        (pg.rows || []).forEach((rowCells) => {
          const tr = document.createElement("tr");
          rowCells.forEach((cell) => {
            const td = document.createElement("td");
            if (cell.kind === "title") td.className = "pv-title";
            else if (cell.kind === "header") td.className = "pv-header";
            if (cell.rowspan > 1) td.rowSpan = cell.rowspan;
            if (cell.colspan > 1) td.colSpan = cell.colspan;
            const lines = String(cell.text || "").split("\n");
            lines.forEach((ln, idx) => {
              if (idx > 0) td.appendChild(document.createElement("br"));
              td.appendChild(document.createTextNode(ln));
            });
            tr.appendChild(td);
          });
          tb.appendChild(tr);
        });
        tbl.appendChild(tb);
        pgCard.appendChild(tbl);
        pagesWrap.appendChild(pgCard);
      });
      sheet.appendChild(pagesWrap);

      const foot = el("div", "modal-footer");
      const closeB = el("button", "btn-primary", "关闭预览");
      closeB.type = "button";
      closeB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      foot.appendChild(closeB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "rules" && ui.state && ui.state.college) {
      const rs = ui.state.college.rule_settings;
      const hl = ui.state.college.history_link;
      sheet.appendChild(el("h2", "", "分组规则设置"));
      const c1 = el("div", "fields-card");
      const r1 = el("div", "field-row");
      r1.appendChild(el("label", "", "各组最多相差人数"));
      const diffInp = el("input");
      diffInp.type = "text";
      diffInp.value = m.maxSizeDiffText;
      diffInp.addEventListener("input", (e) => (m.maxSizeDiffText = e.target.value));
      r1.appendChild(diffInp);
      c1.appendChild(r1);
      sheet.appendChild(c1);
      sheet.appendChild(
        el(
          "span",
          "field-hint",
          "非负整数，0 表示必须等人数。当前 " + ui.state.students.length + " 人分 " + ui.state.groups.length + " 组，理论最小差值 " + rs.theoretical_min_diff + " 人。"
        )
      );
      const c2 = el("div", "fields-card");
      const r2 = el("div", "field-row");
      r2.appendChild(el("label", "", "历史答辩组长回避"));
      const histRight = el("div", "toolbar-controls");
      histRight.appendChild(el("span", "section-meta", hl.checked ? "已关联：" + hl.source_label + "（" + (hl.mapped_count || 0) + "人）" : "未核对"));
      const impHistBtn = el("button", "btn-text", "从 Excel 导入历史组长");
      impHistBtn.type = "button";
      impHistBtn.setAttribute("data-action", "open-history-excel-import");
      impHistBtn.addEventListener("click", () => openExcelImportWizard("import_history_chairs", false));
      histRight.appendChild(impHistBtn);
      r2.appendChild(histRight);
      c2.appendChild(r2);
      sheet.appendChild(c2);
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "应用设置");
      okB.type = "button";
      okB.addEventListener("click", async () => {
        const res = await api().update_rule_settings(m.maxSizeDiffText);
        if (res && res.ok) {
          ui.modal = null;
          applyStateResponse(res, "已更新分组规则设置。");
        } else {
          m.error = (res && res.message) || "设置无效";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "save") {
      sheet.appendChild(el("h2", "", "保存新版本"));
      const card = el("div", "fields-card");
      const r = el("div", "field-row");
      r.appendChild(el("label", "", "版本备注"));
      const inp = el("input");
      inp.type = "text";
      inp.placeholder = "例如：手动微调分组并保存";
      inp.value = m.note || "";
      inp.addEventListener("input", (e) => (m.note = e.target.value));
      r.appendChild(inp);
      card.appendChild(r);
      sheet.appendChild(card);
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "保存");
      okB.type = "button";
      okB.addEventListener("click", () => handleSaveConfirm(m.note, Boolean(m.discardResultDraft)));
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "dirty") {
      const hasRes = Boolean(m.resDirty || hasUnsavedResultDraft());
      const hasGrp = Boolean(m.grpDirty || (ui.state && ui.state.is_open && ui.state.status.dirty));
      sheet.setAttribute("data-testid", "unsaved-draft-modal");
      sheet.appendChild(el("h2", "", hasRes ? "有尚未保存的答辩结果草稿" : "有尚未保存的更改"));
      sheet.appendChild(
        el(
          "p",
          "popover-desc",
          hasRes && hasGrp
            ? "当前同时存在未保存的分组改动和答辩结果草稿。请先保存，或明确选择放弃后再继续。"
            : hasRes
              ? "当前答辩结果核对与决定存在未保存草稿（含撤销记录）。离开或保存分组前请先保存结果批次，或明确放弃结果草稿。"
              : "离开前是否先保存当前版本？"
        )
      );
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-text", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "dirty-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const discB = el("button", "btn-secondary", hasRes ? "放弃结果草稿并继续" : "放弃修改");
      discB.type = "button";
      discB.setAttribute("data-action", "dirty-discard");
      discB.addEventListener("click", () => {
        const fn = m.onProceed;
        ui.modal = null;
        render();
        if (fn) fn(true, true);
      });
      foot.appendChild(cB);
      foot.appendChild(discB);
      if (hasRes) {
        const saveResB = el("button", "btn-primary", "保存结果批次");
        saveResB.type = "button";
        saveResB.setAttribute("data-action", "dirty-save-result");
        saveResB.addEventListener("click", async () => {
          const r = await api().save_result_flow("离开前保存答辩结果批次");
          if (r && r.ok) {
            ui.modal = null;
            applyStateResponse(r, "已保存答辩结果批次。");
            await loadResultReviewMatrix();
          } else {
            m.error = (r && r.message) || "保存结果批次失败，草稿已保留。";
            render();
          }
        });
        foot.appendChild(saveResB);
      } else {
        const saveB = el("button", "btn-primary", "去保存");
        saveB.type = "button";
        saveB.addEventListener("click", () => {
          ui.modal = { kind: "save", note: "", error: "", discardResultDraft: false };
          render();
        });
        foot.appendChild(saveB);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "new") {
      return renderRound8NewProjectModal(m, shade, sheet);
    }

    if (
      m.kind === "archive_scan" ||
      m.kind === "handover_export" ||
      m.kind === "handover_verify_restore" ||
      m.kind === "rules_only_export"
    ) {
      return renderRound8Modal(m, shade, sheet);
    }

    if (
      m.kind === "result_import" ||
      m.kind === "result_batch_preview" ||
      m.kind === "result_source_diff" ||
      m.kind === "next_round_create"
    ) {
      return renderRound7Modal(m, shade, sheet);
    }

    if (m.kind === "major_edit") {
      sheet.setAttribute("data-testid", "major-edit-modal");
      sheet.appendChild(el("h2", "", m.isNew ? "新增专业" : "编辑专业"));
      const card = el("div", "fields-card");
      const makeField = (label, key, placeholder, fieldAttr) => {
        const r = el("div", "field-row");
        r.appendChild(el("label", "", label));
        const inp = el("input");
        inp.type = "text";
        inp.placeholder = placeholder || "";
        inp.value = m[key] || "";
        inp.setAttribute("data-field", fieldAttr);
        inp.addEventListener("input", (e) => {
          m[key] = e.target.value;
        });
        r.appendChild(inp);
        card.appendChild(r);
      };
      makeField("专业名称", "name", "输入专业全称", "major-name");
      makeField("专业简称", "short_name", "输入专业简称", "major-short-name");
      makeField("导入别名", "aliasesText", "多个用顿号或逗号分隔", "major-aliases");
      sheet.appendChild(card);

      if (!m.isNew && ui.state && ui.state.college && Array.isArray(m.allowed_teacher_majors) && m.allowed_teacher_majors.length > 1) {
        const mById = {};
        ui.state.college.majors.forEach((mj) => {
          mById[mj.major_id] = mj;
        });
        const pCard = el("div", "fields-card");
        const pHead = el("div", "field-row");
        pHead.appendChild(el("label", "", "可借用专业优先级（本专业始终第 1）"));
        pCard.appendChild(pHead);
        const pList = el("div", "priority-list");
        m.allowed_teacher_majors.forEach((mid, idx) => {
          const item = el("div", "priority-item");
          const mj = mById[mid];
          const labelTxt = (idx + 1) + ". " + (mj ? mj.name + "（" + mj.short_name + "）" : mid) + (mid === m.major_id ? " · 本专业" : "");
          item.appendChild(el("span", "", labelTxt));
          const pOps = el("div", "history-actions");
          if (idx > 1) {
            const upB = el("button", "btn-text", "上移");
            upB.type = "button";
            upB.addEventListener("click", () => {
              const arr = m.allowed_teacher_majors.slice();
              const tmp = arr[idx - 1];
              arr[idx - 1] = arr[idx];
              arr[idx] = tmp;
              m.allowed_teacher_majors = arr;
              render();
            });
            pOps.appendChild(upB);
          }
          if (idx >= 1 && idx < m.allowed_teacher_majors.length - 1) {
            const dnB = el("button", "btn-text", "下移");
            dnB.type = "button";
            dnB.addEventListener("click", () => {
              const arr = m.allowed_teacher_majors.slice();
              const tmp = arr[idx + 1];
              arr[idx + 1] = arr[idx];
              arr[idx] = tmp;
              m.allowed_teacher_majors = arr;
              render();
            });
            pOps.appendChild(dnB);
          }
          item.appendChild(pOps);
          pList.appendChild(item);
        });
        pCard.appendChild(pList);
        sheet.appendChild(pCard);
      }

      if (m.isNew) {
        sheet.appendChild(
          el("span", "field-hint", "新增专业默认仅匹配本专业，保存后请在“设置互换关系”中确认可借用专业与优先级。")
        );
      }
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "modal-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "保存");
      okB.type = "button";
      okB.setAttribute("data-action", "modal-submit");
      okB.addEventListener("click", async () => {
        const payload = {
          major_id: m.major_id,
          name: m.name,
          short_name: m.short_name,
          aliases: m.aliasesText,
        };
        if (!m.isNew && Array.isArray(m.allowed_teacher_majors) && m.allowed_teacher_majors.length > 0) {
          payload.allowed_teacher_majors = m.allowed_teacher_majors.slice();
        }
        const res = await api().upsert_major(payload);
        if (res && res.ok) {
          ui.modal = null;
          applyStateResponse(res, res.notice || "已保存专业配置。");
        } else {
          m.error = (res && res.message) || "保存专业失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "major_relation" && ui.state && ui.state.college) {
      sheet.setAttribute("data-testid", "major-relation-modal");
      const enabled = ui.state.college.majors.filter((x) => x.enabled);
      if (enabled.length > 0 && !enabled.some((x) => x.major_id === m.source_id)) {
        m.source_id = enabled[0].major_id;
      }
      if (enabled.length > 1 && !enabled.some((x) => x.major_id === m.target_id)) {
        m.target_id = enabled[1].major_id;
      }
      sheet.appendChild(el("h2", "", "设置专业互换 / 单向借用关系"));
      const card = el("div", "fields-card");
      const makeSel = (label, key, fieldAttr) => {
        const r = el("div", "field-row");
        r.appendChild(el("label", "", label));
        const sel = el("select");
        sel.setAttribute("data-field", fieldAttr);
        enabled.forEach((mj) => {
          const opt = el("option", "", mj.name + "（" + mj.major_id + "）");
          opt.value = mj.major_id;
          if (m[key] === mj.major_id) opt.selected = true;
          sel.appendChild(opt);
        });
        sel.addEventListener("change", (e) => {
          m[key] = e.target.value;
          m.error = "";
        });
        r.appendChild(sel);
        card.appendChild(r);
      };
      makeSel("学生主专业（A）", "source_id", "relation-source");
      makeSel("可用教师专业（B）", "target_id", "relation-target");

      const rMode = el("div", "field-row");
      rMode.appendChild(el("label", "", "替代方向"));
      const selM = el("select");
      selM.setAttribute("data-field", "relation-mode");
      [
        ["two_way", "双向互换（A↔B 两条方向均允许）"],
        ["one_way", "单向借用（仅 A 缺人时可借 B，B 不能反向借 A）"],
        ["none", "取消互换（不允许互相替代）"],
      ].forEach(([v, txt]) => {
        const opt = el("option", "", txt);
        opt.value = v;
        if (m.mode === v) opt.selected = true;
        selM.appendChild(opt);
      });
      selM.addEventListener("change", (e) => {
        m.mode = e.target.value;
        m.error = "";
      });
      rMode.appendChild(selM);
      card.appendChild(rMode);
      sheet.appendChild(card);
      sheet.appendChild(
        el("span", "field-hint", "替代关系仅按显式配置生效，禁止通过间接关系自动链式推导。")
      );

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "modal-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "确认");
      okB.type = "button";
      okB.setAttribute("data-action", "modal-submit");
      okB.addEventListener("click", async () => {
        const res = await api().set_major_relation(m.source_id, m.target_id, m.mode);
        if (res && res.ok) {
          ui.modal = null;
          applyStateResponse(res, "已更新专业替代关系。");
        } else {
          m.error = (res && res.message) || "更新替代关系失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "teacher_edit" && ui.state && ui.state.college) {
      sheet.setAttribute("data-testid", "teacher-edit-modal");
      const enabledMajors = ui.state.college.majors.filter((x) => x.enabled);
      sheet.appendChild(el("h2", "", m.isNew ? "新增教师" : "编辑教师"));
      const card = el("div", "fields-card");
      const addInput = (label, key, ph, fieldAttr) => {
        const r = el("div", "field-row");
        r.appendChild(el("label", "", label));
        const inp = el("input");
        inp.type = "text";
        inp.placeholder = ph || "";
        inp.value = m[key] || "";
        inp.setAttribute("data-field", fieldAttr);
        inp.addEventListener("input", (e) => {
          m[key] = e.target.value;
        });
        r.appendChild(inp);
        card.appendChild(r);
      };
      addInput("教师编号", "id", "例如：T046", "teacher-id");
      addInput("教师姓名", "name", "例如：模拟张老师", "teacher-name");
      addInput("职称（仅记录）", "title", "教授 / 副教授 / 讲师", "teacher-title");

      const rM = el("div", "field-row");
      rM.appendChild(el("label", "", "所属专业（可多选）"));
      const chips = el("div", "chips-wrap");
      enabledMajors.forEach((mj) => {
        const isSel = m.major_ids.includes(mj.major_id);
        const ch = el("button", isSel ? "chip-check selected" : "chip-check", mj.short_name);
        ch.type = "button";
        ch.setAttribute("data-major-id", mj.major_id);
        ch.setAttribute("aria-pressed", isSel ? "true" : "false");
        ch.addEventListener("click", () => {
          if (m.major_ids.includes(mj.major_id)) {
            m.major_ids = m.major_ids.filter((x) => x !== mj.major_id);
          } else {
            m.major_ids.push(mj.major_id);
          }
          render();
        });
        chips.appendChild(ch);
      });
      rM.appendChild(chips);
      card.appendChild(rM);

      const rCh = el("div", "field-row");
      rCh.appendChild(el("label", "", "具有组长资格"));
      const tog = el("input", "toggle");
      tog.type = "checkbox";
      tog.setAttribute("data-field", "teacher-can-chair");
      tog.checked = Boolean(m.can_chair);
      tog.addEventListener("change", (e) => {
        m.can_chair = e.target.checked;
      });
      rCh.appendChild(tog);
      card.appendChild(rCh);

      const rSt = el("div", "field-row");
      rSt.appendChild(el("label", "", "参评身份"));
      const sel = el("select");
      sel.setAttribute("data-field", "teacher-status");
      [
        ["formal", "正式参评教师"],
        ["reserve", "预备答辩教师（不自动参与排组）"],
        ["inactive", "本次不参评"],
      ].forEach(([v, txt]) => {
        const opt = el("option", "", txt);
        opt.value = v;
        if (m.status === v) opt.selected = true;
        sel.appendChild(opt);
      });
      sel.addEventListener("change", (e) => {
        m.status = e.target.value;
      });
      rSt.appendChild(sel);
      card.appendChild(rSt);
      sheet.appendChild(card);

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "modal-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "保存");
      okB.type = "button";
      okB.setAttribute("data-action", "modal-submit");
      okB.addEventListener("click", async () => {
        const res = await api().upsert_teacher({
          original_id: m.original_id,
          id: m.id,
          name: m.name,
          major_ids: m.major_ids,
          title: m.title,
          can_chair: m.can_chair,
          status: m.status,
        });
        if (res && res.ok) {
          ui.modal = null;
          applyStateResponse(res, "已保存教师信息。");
        } else {
          m.error = (res && res.message) || "保存教师失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "constraint_edit" && ui.state && ui.state.college) {
      sheet.setAttribute("data-testid", "constraint-edit-modal");
      const formalTeachers = ui.state.college.teachers.filter((t) => t.status === "formal");
      sheet.appendChild(el("h2", "", m.constraint_id ? "编辑特殊限制" : "添加教师特殊限制"));
      const card = el("div", "fields-card");
      const rK = el("div", "field-row");
      rK.appendChild(el("label", "", "限制类型"));
      const sel = el("select");
      sel.setAttribute("data-field", "constraint-kind");
      Object.keys(CONSTRAINT_LABELS).forEach((k) => {
        const opt = el("option", "", CONSTRAINT_LABELS[k]);
        opt.value = k;
        if (m.kindVal === k) opt.selected = true;
        sel.appendChild(opt);
      });
      sel.addEventListener("change", (e) => {
        m.kindVal = e.target.value;
      });
      rK.appendChild(sel);
      card.appendChild(rK);

      if (formalTeachers.length > 12) {
        const rSearch = el("div", "field-row");
        rSearch.appendChild(el("label", "", "筛选正式教师"));
        const sInp = el("input");
        sInp.type = "text";
        sInp.placeholder = "按姓名或编号筛选";
        sInp.value = m.searchText || "";
        sInp.setAttribute("data-field", "constraint-search");
        sInp.addEventListener("input", (e) => {
          m.searchText = e.target.value;
          render();
        });
        rSearch.appendChild(sInp);
        card.appendChild(rSearch);
      }

      const rT = el("div", "field-row field-row-stack");
      rT.appendChild(el("label", "", "选择正式教师（已选 " + m.teacher_ids.length + " 人）"));
      if (formalTeachers.length === 0) {
        rT.appendChild(el("span", "section-meta", "当前暂无正式参评教师，请先录入正式教师。"));
      } else {
        const sq = (m.searchText || "").trim().toLowerCase();
        const visibleTeachers = formalTeachers.filter(
          (t) => !sq || m.teacher_ids.includes(t.id) || (t.id + " " + t.name).toLowerCase().includes(sq)
        );
        const chips = el("div", "chips-wrap chips-scroll");
        visibleTeachers.forEach((t) => {
          const isSel = m.teacher_ids.includes(t.id);
          const ch = el("button", isSel ? "chip-check selected" : "chip-check", t.name + " " + t.id);
          ch.type = "button";
          ch.setAttribute("data-teacher-id", t.id);
          ch.setAttribute("aria-pressed", isSel ? "true" : "false");
          ch.addEventListener("click", () => {
            if (m.teacher_ids.includes(t.id)) {
              m.teacher_ids = m.teacher_ids.filter((x) => x !== t.id);
            } else {
              m.teacher_ids.push(t.id);
            }
            render();
          });
          chips.appendChild(ch);
        });
        rT.appendChild(chips);
      }
      card.appendChild(rT);

      const rN = el("div", "field-row");
      rN.appendChild(el("label", "", "说明备注"));
      const nInp = el("input");
      nInp.type = "text";
      nInp.placeholder = "例如：同组搭档或回避原因（选填）";
      nInp.value = m.note || "";
      nInp.setAttribute("data-field", "constraint-note");
      nInp.addEventListener("input", (e) => {
        m.note = e.target.value;
      });
      rN.appendChild(nInp);
      card.appendChild(rN);
      sheet.appendChild(card);

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "modal-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "保存限制");
      okB.type = "button";
      okB.setAttribute("data-action", "modal-submit");
      okB.addEventListener("click", async () => {
        const res = await api().upsert_constraint({
          constraint_id: m.constraint_id,
          kind: m.kindVal,
          teacher_ids: m.teacher_ids,
          note: m.note,
        });
        if (res && res.ok) {
          ui.modal = null;
          applyStateResponse(res, res.constraint_ok ? "已保存教师限制。" : "已保存限制，系统检测到限制冲突请核对。");
        } else {
          m.error = (res && res.message) || "保存限制失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "teacher_paste") {
      sheet.setAttribute("data-testid", "teacher-paste-modal");
      sheet.appendChild(el("h2", "", "从 Excel / WPS 粘贴批量录入教师"));
      sheet.appendChild(
        el(
          "span",
          "field-hint",
          "标准 6 列（从《空白模板-教师名单与资格导入.xlsx》直接复制）：教师编号 | 教师姓名 | 所属专业（多个用/分隔） | 职称 | 可任组长（是/否） | 参评状态（正式/预备/不参评）"
        )
      );
      const ta = el("textarea", "textarea-paste");
      ta.setAttribute("data-field", "teacher-paste-text");
      ta.placeholder = "T001\t模拟张老师\t专业甲/专业乙\t副教授\t是\t正式\nT002\t模拟李老师\t专业丙\t讲师\t否\t预备";
      ta.value = m.text || "";
      sheet.appendChild(ta);

      const optCard = el("div", "fields-card");
      optCard.style.marginTop = "12px";
      const rRep = el("div", "field-row");
      rRep.appendChild(el("label", "", "替换当前全部教师（关闭则按编号新增/更新）"));
      const repTog = el("input", "toggle");
      repTog.type = "checkbox";
      repTog.setAttribute("data-field", "teacher-paste-replace");
      repTog.checked = Boolean(m.replace_existing);
      rRep.appendChild(repTog);
      optCard.appendChild(rRep);
      sheet.appendChild(optCard);

      const fbBox = el("div", "paste-feedback-box");
      fbBox.setAttribute("data-testid", "teacher-paste-feedback");
      if (m.pendingConfirm) {
        const pc = m.pendingConfirm;
        const warnBox = el("div", "soft-warn-box");
        warnBox.setAttribute("data-testid", "teacher-update-confirm-box");
        warnBox.appendChild(
          el(
            "div",
            "",
            "请核对已有教师关键变更（拟新增 " +
              (pc.added_count || 0) +
              " 人、更新 " +
              (pc.updated_count || 0) +
              " 人、未变化 " +
              (pc.unchanged_count || 0) +
              " 人" +
              (pc.replace_existing ? "、移除 " + (pc.removed_count || 0) + " 人" : "") +
              "）："
          )
        );
        const ul = el("ul", "conflict-panel-list");
        (pc.sensitive_updates || []).slice(0, 12).forEach((su) => {
          const parts = [];
          if (su.old_name !== su.new_name) parts.push("姓名：" + su.old_name + " → " + su.new_name);
          if (su.old_status !== su.new_status) parts.push("参评状态：" + su.old_status_label + " → " + su.new_status_label);
          ul.appendChild(el("li", "", "编号 " + su.id + "（" + parts.join("；") + "）"));
        });
        warnBox.appendChild(ul);
        fbBox.appendChild(warnBox);
      } else {
        if (m.error) fbBox.appendChild(el("p", "popover-error", m.error));
        if (m.details && m.details.row_errors && m.details.row_errors.length > 0) {
          const ul = el("ul", "conflict-panel-list");
          m.details.row_errors.slice(0, 10).forEach((re) => {
            const prefix =
              re.lines && re.lines.length > 1
                ? "第 " + re.lines.join("、") + " 行："
                : "第 " + re.line + " 行：";
            ul.appendChild(el("li", "", prefix + re.reason));
          });
          fbBox.appendChild(ul);
        }
      }
      sheet.appendChild(fbBox);

      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.setAttribute("data-action", "modal-cancel");
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", m.pendingConfirm ? "确认变更并导入" : "校验并导入");
      okB.type = "button";
      okB.setAttribute("data-action", "modal-submit");

      const clearStalePasteFeedback = () => {
        if (m.error || m.details || m.pendingConfirm) {
          m.error = "";
          m.details = null;
          m.pendingConfirm = null;
          while (fbBox.firstChild) fbBox.removeChild(fbBox.firstChild);
          okB.textContent = "校验并导入";
        }
      };
      ta.addEventListener("input", (e) => {
        m.text = e.target.value;
        clearStalePasteFeedback();
      });
      repTog.addEventListener("change", (e) => {
        m.replace_existing = e.target.checked;
        clearStalePasteFeedback();
      });

      okB.addEventListener("click", async () => {
        const confirmFlag = Boolean(m.pendingConfirm);
        const res = await api().import_teachers_paste(m.text, Boolean(m.replace_existing), confirmFlag);
        if (res && res.ok) {
          ui.modal = null;
          const fallback =
            "教师批量录入完成：新增 " +
            (res.added_count || 0) +
            " 人、更新 " +
            (res.updated_count || 0) +
            " 人、未变化 " +
            (res.unchanged_count || 0) +
            " 人。";
          applyStateResponse(res, fallback);
        } else if (res && res.error_code === "TEACHER_UPDATE_CONFIRM_REQUIRED" && res.details) {
          m.error = "";
          m.details = null;
          m.pendingConfirm = res.details;
          render();
        } else {
          m.pendingConfirm = null;
          m.error = (res && res.message) || "导入校验未通过";
          m.details = res && res.details ? res.details : null;
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    return null;
  }

  // ------------------------------------------------------------------
  // 总渲染入口 & 键盘快捷键（输入框内不抢原生撤销）
  // ------------------------------------------------------------------

  function render() {
    const root = document.getElementById("app");
    if (!root) return;
    while (root.firstChild) root.removeChild(root.firstChild);

    root.appendChild(renderSidebar());

    const main = el("main", "main-pane");
    main.appendChild(renderTopbar());

    if (ui.notice) {
      const bar = el("div", ui.notice.type === "error" ? "notice-bar error" : "notice-bar");
      bar.appendChild(el("span", "", ui.notice.text));
      const x = el("button", "icon-btn", "✕");
      x.type = "button";
      x.addEventListener("click", () => {
        ui.notice = null;
        render();
      });
      bar.appendChild(x);
      main.appendChild(bar);
    }

    const scroll = el("div", "content-scroll");
    if (ui.nav === "archive") scroll.appendChild(renderArchivePage());
    else if (!ui.state || !ui.state.is_open) scroll.appendChild(renderEmptyState());
    else if (ui.nav === "students") scroll.appendChild(renderStudentsPage());
    else if (ui.nav === "teachers") scroll.appendChild(renderTeachersHubPage());
    else if (ui.nav === "results") scroll.appendChild(renderResultsPage());
    else if (ui.nav === "history") scroll.appendChild(renderHistoryPage());
    else if (ui.nav === "export") scroll.appendChild(renderExportPage());
    else scroll.appendChild(renderGroupsPage());
    main.appendChild(scroll);
    root.appendChild(main);

    const dock = renderDragDropDock();
    if (dock) root.appendChild(dock);

    const mpop = renderManualPopover();
    if (mpop) root.appendChild(mpop);

    const pop = renderPopover();
    if (pop) root.appendChild(pop);

    const mod = renderModal();
    if (mod) root.appendChild(mod);
  }

  document.addEventListener("keydown", (e) => {
    const tag = document.activeElement ? document.activeElement.tagName : "";
    const inEditable = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

    if (e.key === "Escape") {
      if (ui.drag) {
        ui.drag = null;
        render();
      } else if (ui.modal) {
        ui.modal = null;
        render();
      } else if (ui.manualPopover) {
        closeManualPopover();
      } else if (ui.popover) {
        cancelTrialAndClosePopover();
      }
      return;
    }

    // 撤销 / 重做平台快捷键（结果页支持撤销未保存结果草稿；输入框内保留文本原生撤销）
    if (!inEditable && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !e.shiftKey && ui.nav === "results" && hasUnsavedResultDraft()) {
      e.preventDefault();
      api() && api().undo_result_draft().then((res) => {
        if (applyStateResponse(res, "已撤销上一步结果草稿。")) loadResultReviewMatrix();
      });
      return;
    }

    if (e.key === "Enter" && !inEditable && document.activeElement && document.activeElement.tagName === "BUTTON") {
      // 确保真实按键与纯键盘自动化测试在聚焦按钮上按 Enter 均可可靠激活，避免重复触发
      if (!e.isTrusted) {
        e.preventDefault();
        document.activeElement.click();
      }
      return;
    }

    // 撤销 / 重做平台快捷键（输入框编辑时保留文本自身撤销）
    if (!inEditable && (e.metaKey || e.ctrlKey)) {
      const k = e.key.toLowerCase();
      if (k === "z" && !e.shiftKey) {
        e.preventDefault();
        handleUndo();
      } else if ((k === "z" && e.shiftKey) || k === "y") {
        e.preventDefault();
        handleRedo();
      }
    }
  });

  window.__onNativeCloseRequested = function () {
    ui.modal = {
      kind: "dirty",
      onProceed: async () => {
        const bridge = api();
        if (bridge) await bridge.request_window_close(true);
      },
    };
    render();
  };

  // ------------------------------------------------------------------
  // 第七轮：答辩结果收集、多来源核对、教师独立确认与下一轮创建（E 方案极简）
  // ------------------------------------------------------------------

  const DECISION_LABELS = {
    pending: "待定",
    participate: "参加",
    not_participate: "不参加",
  };

  async function loadResultReviewMatrix() {
    const bridge = api();
    if (!bridge || !ui.state || !ui.state.is_open) return null;
    ui.results.loading = true;
    render();
    try {
      const res = await bridge.get_result_review_state();
      if (res && res.ok) {
        ui.results.matrixData = res;
        // 清理已不在当前列表的勾选与选中项
        const validSet = new Set(((res.matrix && res.matrix.rows) || []).map((r) => r.student_id));
        const nextChecked = new Set();
        ui.results.checkedIds.forEach((sid) => {
          if (validSet.has(sid)) nextChecked.add(sid);
        });
        ui.results.checkedIds = nextChecked;
        if (ui.results.selectedStudentId && !validSet.has(ui.results.selectedStudentId)) {
          ui.results.selectedStudentId = null;
          ui.results.drawerDraft = null;
        } else if (ui.results.selectedStudentId) {
          syncDrawerDraftFromRow(ui.results.selectedStudentId);
        }
      }
      return res;
    } finally {
      ui.results.loading = false;
      render();
    }
  }

  function syncDrawerDraftFromRow(sid) {
    const rows = (ui.results.matrixData && ui.results.matrixData.matrix && ui.results.matrixData.matrix.rows) || [];
    const row = rows.find((r) => r.student_id === sid);
    if (!row) {
      ui.results.drawerDraft = null;
      return;
    }
    const d = row.decision || {};
    ui.results.drawerDraft = {
      student_id: sid,
      final_conclusion: d.final_conclusion || "",
      public_note: d.public_note || "",
      internal_note: d.internal_note || "",
      result_confirmed: Boolean(d.result_confirmed),
      publish_authorized: Boolean(d.publish_authorized),
      next_round_decision: d.next_round_decision || "pending",
      decision_basis: d.decision_basis || "",
      adopted_source_id: d.adopted_source_id || "",
      error: "",
    };
  }

  function getFilteredResultRows() {
    const rows = (ui.results.matrixData && ui.results.matrixData.matrix && ui.results.matrixData.matrix.rows) || [];
    const q = (ui.searchQuery || "").trim().toLowerCase();
    const flt = ui.results.filter || "attention";
    return rows.filter((r) => {
      if (flt === "attention" && !(r.flags && r.flags.needs_attention)) return false;
      if (flt === "unconfirmed" && r.decision && r.decision.result_confirmed) return false;
      if (flt === "authorized" && !(r.decision && r.decision.publish_authorized)) return false;
      if (flt === "participate" && !(r.decision && r.decision.next_round_decision === "participate")) return false;
      if (!q) return true;
      return (
        String(r.student_id || "").toLowerCase().includes(q) ||
        String(r.name || "").toLowerCase().includes(q) ||
        String(r.group_id || "").toLowerCase().includes(q) ||
        String(r.advisor_name || "").toLowerCase().includes(q) ||
        String((r.decision && r.decision.final_conclusion) || "").toLowerCase().includes(q)
      );
    });
  }

  function openResultImportModal(startPaste) {
    const meta = (ui.state && ui.state.meta) || {};
    ui.modal = {
      kind: "result_import",
      tab: startPaste ? "paste" : "file",
      filePath: "",
      filename: "",
      sheetName: "",
      sheets: [],
      pasteText: "",
      sourceLabel: "",
      sourcePurpose: "organized_result",
      cohort: Number(meta.cohort || 2027),
      stage: meta.stage || "proposal",
      roundNum: Number(meta.round || 1),
      previewId: "",
      contentHash: "",
      preview: null,
      loading: false,
      error: "",
    };
    render();
  }

  async function runResultImportPreview() {
    const m = ui.modal;
    if (!m || m.kind !== "result_import" || !api()) return;
    m.loading = true;
    m.error = "";
    m.previewId = "";
    m.preview = null;
    render();
    try {
      let res;
      if (m.tab === "paste") {
        res = await api().preview_result_paste_import(
          m.pasteText || "",
          m.sourceLabel || "",
          m.sourcePurpose,
          Number(m.cohort),
          m.stage,
          Number(m.roundNum)
        );
      } else {
        if (!m.filePath) {
          m.error = "请先选择需要收集的 Excel 结果/意见表";
          return;
        }
        res = await api().preview_result_excel_import(
          m.filePath,
          m.sheetName || null,
          m.sourceLabel || "",
          m.sourcePurpose,
          Number(m.cohort),
          m.stage,
          Number(m.roundNum)
        );
      }
      if (!res || !res.ok) {
        m.error = (res && res.message) || "结果来源解析失败";
        return;
      }
      m.previewId = res.preview_id || "";
      m.contentHash = res.content_hash || "";
      m.preview = res;
      m.sheets = res.sheets || [];
      m.sheetName = res.sheet || m.sheetName;
    } finally {
      m.loading = false;
      render();
    }
  }

  async function confirmResultImportApply() {
    const m = ui.modal;
    if (!m || !m.previewId || !api()) return;
    m.loading = true;
    m.error = "";
    render();
    try {
      const res = await api().apply_result_import_preview(m.previewId, m.contentHash || null);
      if (!res || !res.ok) {
        m.error = (res && res.message) || "导入结果来源失败";
        return;
      }
      ui.modal = null;
      applyStateResponse(
        res,
        res.idempotent_noop
          ? res.message
          : "已收集来源“" + (res.source_label || "") + "”（" + (res.entry_count || 0) + " 条原始记录）。"
      );
      await loadResultReviewMatrix();
    } finally {
      m.loading = false;
      render();
    }
  }

  async function openBatchDecisionPreview(action, params) {
    const bridge = api();
    if (!bridge) return;
    const visRows = getFilteredResultRows();
    const visibleIds = visRows.map((r) => r.student_id);
    const visSet = new Set(visibleIds);
    const selectedIds = Array.from(ui.results.checkedIds).filter((sid) => visSet.has(sid));
    if (selectedIds.length === 0) {
      setNotice("请先在当前筛选结果中勾选学生。", "error");
      render();
      return;
    }
    const res = await bridge.preview_batch_decision(selectedIds, visibleIds, action, params || {});
    if (!res || !res.ok) {
      setNotice((res && res.message) || "批量预览失败", "error");
      render();
      return;
    }
    ui.modal = {
      kind: "result_batch_preview",
      preview: res,
      error: "",
      loading: false,
    };
    render();
  }

  async function openNextRoundCreateModal() {
    const bridge = api();
    if (!bridge) return;
    const res = await bridge.preview_next_round_project(null);
    if (!res || !res.ok) {
      setNotice((res && res.message) || "当前暂不可预览下一轮", "error");
      render();
      return;
    }
    const plan = res.plan || {};
    const pCnt = (plan.counts && plan.counts.participate) || 0;
    const defaultGroups = pCnt <= 1 ? 1 : Math.max(1, Math.min(15, Math.ceil(pCnt / 20)));
    ui.modal = {
      kind: "next_round_create",
      previewId: res.preview_id,
      plan: plan,
      title: plan.default_title || "",
      groupCount: defaultGroups,
      maxSizeDiff: 1,
      includeTeacherRoster: false,
      linkParentHistory: true,
      note: "",
      created: null,
      loading: false,
      error: "",
    };
    render();
  }

  function renderResultsPage() {
    const frag = document.createDocumentFragment();
    const r7 = ui.state && ui.state.round7;
    const md = ui.results.matrixData;

    if (!md && !ui.results.loading && api()) {
      setTimeout(() => loadResultReviewMatrix(), 0);
    }

    const tools = el("div", "page-tools");
    const tg = el("div", "page-title-group");
    tg.appendChild(el("h1", "", "答辩结果"));
    const subParts = [];
    if (r7 && r7.grouping_rev) subParts.push("分组第 " + r7.grouping_rev + " 版");
    if (r7) subParts.push("结果批次第 " + (r7.batch_rev || 0) + " 批");
    if (r7 && r7.dirty) subParts.push("有未保存草稿");
    tg.appendChild(el("span", "page-subtitle", subParts.join(" · ")));
    tools.appendChild(tg);

    const actions = el("div", "toolbar-controls");
    if (r7 && r7.available) {
      const collectB = el("button", "btn-secondary", "收集结果");
      collectB.type = "button";
      collectB.setAttribute("data-action", "open-result-import");
      collectB.addEventListener("click", () => openResultImportModal(false));
      actions.appendChild(collectB);

      if (r7.sources && r7.sources.length >= 2) {
        const diffB = el("button", "btn-secondary", "来源差异");
        diffB.type = "button";
        diffB.setAttribute("data-action", "open-source-diff");
        diffB.addEventListener("click", () => {
          ui.modal = {
            kind: "result_source_diff",
            sources: r7.sources,
            pairwise: r7.pairwise_diffs || [],
          };
          render();
        });
        actions.appendChild(diffB);
      }

      if (r7.undo_count > 0) {
        const undoB = el("button", "btn-secondary", "撤销草稿");
        undoB.type = "button";
        undoB.addEventListener("click", async () => {
          const res = await api().undo_result_draft();
          if (applyStateResponse(res, "已撤销上一步结果草稿。")) await loadResultReviewMatrix();
        });
        actions.appendChild(undoB);
      }

      const saveB = el("button", r7.dirty ? "btn-primary" : "btn-secondary", "保存批次");
      saveB.type = "button";
      saveB.disabled = ui.busy;
      saveB.setAttribute("data-action", "save-result-flow");
      saveB.addEventListener("click", async () => {
        ui.busy = true;
        render();
        try {
          const res = await api().save_result_flow("保存答辩结果核对批次");
          if (applyStateResponse(res, "已保存答辩结果确认批次。")) await loadResultReviewMatrix();
        } finally {
          ui.busy = false;
          render();
        }
      });
      actions.appendChild(saveB);

      const nextB = el("button", "btn-secondary", "创建下一轮");
      nextB.type = "button";
      nextB.disabled = ui.busy || Boolean(r7.dirty);
      nextB.setAttribute("data-action", "open-next-round-create");
      nextB.title = r7.dirty ? "请先保存结果批次再创建下一轮" : "根据已确定的下轮名单创建独立项目";
      nextB.addEventListener("click", openNextRoundCreateModal);
      actions.appendChild(nextB);

      const expB = el("button", "btn-secondary", "导出结果");
      expB.type = "button";
      expB.addEventListener("click", () => {
        ui.nav = "export";
        render();
      });
      actions.appendChild(expB);
    }
    tools.appendChild(actions);
    frag.appendChild(tools);

    // 磁盘已被其他窗口或进程更新时显示温和的重载提示（绝不自动覆盖未保存草稿）
    if (md && md.disk_stale) {
      const sWarn = el("div", "conflict-panel");
      sWarn.setAttribute("data-testid", "disk-stale-banner");
      sWarn.appendChild(el("div", "conflict-panel-title", "磁盘数据已由其他窗口更新，当前视图已过期"));
      sWarn.appendChild(el("div", "popover-desc", md.disk_stale_message || "为防误导导出或创建过期子项目，请重新载入后再继续。"));
      const relB = el("button", "btn-secondary", "重新载入最新数据");
      relB.type = "button";
      relB.setAttribute("data-action", "reload-project-from-disk");
      relB.addEventListener("click", () => {
        guardDirty(async (forceFlag, discRes) => {
          const r = await api().reload_current_project(Boolean(forceFlag), Boolean(discRes));
          if (applyStateResponse(r, "已重新载入磁盘最新版本与结果批次，请核对后再操作。", { clearNotice: true })) {
            await loadResultReviewMatrix();
          }
        });
      });
      sWarn.appendChild(relB);
      frag.appendChild(sWarn);
    }

    // 若为子项目且父项目已有更新，仅展示单行简洁橙色提示（子项目保持独立不连带修改）
    if (r7 && r7.child_parent_diff && r7.child_parent_diff.has_parent_diff) {
      const pWarn = el("div", "conflict-panel");
      pWarn.appendChild(el("div", "conflict-panel-title", "父项目版本已有更新（当前子项目保持独立）"));
      pWarn.appendChild(el("div", "popover-desc", r7.child_parent_diff.message));
      frag.appendChild(pWarn);
    }

    if (!r7 || !r7.available) {
      const blk = el("div", "conflict-panel");
      blk.appendChild(el("div", "conflict-panel-title", "当前暂不可录入答辩结果"));
      blk.appendChild(el("div", "popover-desc", (r7 && r7.gate_reason) || "请先保存正式分组并通过独立检查。"));
      const goBtn = el("button", "btn-secondary", "返回分组检查");
      goBtn.type = "button";
      goBtn.addEventListener("click", () => {
        ui.nav = "groups";
        render();
      });
      blk.appendChild(goBtn);
      frag.appendChild(blk);
      return frag;
    }

    const matrix = md && md.matrix;
    const counts = (matrix && matrix.counts) || (r7 && r7.counts) || {};

    // 单行极简状态与分段筛选（默认优先看需核对异常）
    const sBar = el("div", "results-summary-bar");
    const seg = el("div", "segmented");
    [
      { id: "attention", label: "需核对 (" + (counts.attention_count || 0) + ")" },
      { id: "all", label: "全部 (" + (counts.total || 0) + ")" },
      { id: "unconfirmed", label: "未确认 (" + (counts.unconfirmed_count || 0) + ")" },
      { id: "authorized", label: "已授权公开 (" + (counts.publish_authorized_count || 0) + ")" },
      { id: "participate", label: "参加下一轮 (" + (counts.next_participate_count || 0) + ")" },
    ].forEach((tab) => {
      const b = el("button", ui.results.filter === tab.id ? "active" : "", tab.label);
      b.type = "button";
      b.setAttribute("data-results-filter", tab.id);
      b.addEventListener("click", () => {
        ui.results.filter = tab.id;
        // 切换筛选后立即清空不可见勾选，杜绝误改隐藏项
        ui.results.checkedIds = new Set();
        render();
      });
      seg.appendChild(b);
    });
    sBar.appendChild(seg);

    sBar.appendChild(
      el(
        "span",
        "",
        "来源 " +
          ((r7.sources || []).length) +
          " 份 · 已确认 " +
          (counts.confirmed_count || 0) +
          " / " +
          (counts.total || 0) +
          " · 下轮参加 " +
          (counts.next_participate_count || 0) +
          " / 待定 " +
          (counts.next_pending_count || 0)
      )
    );
    frag.appendChild(sBar);

    // 简洁来源条（仅当已导入来源时出现，列出各来源独立统计，不把差异当补答）
    if (matrix && matrix.sources && matrix.sources.length > 0) {
      const chipRow = el("div", "source-chip-row");
      matrix.sources.forEach((src) => {
        const dist = Object.entries(src.conclusion_counts || {})
          .map(([k, v]) => k + " " + v)
          .join(" · ");
        const chip = el(
          "div",
          "source-chip",
          src.source_label +
            " v" +
            src.source_version +
            "：" +
            (dist || "无结论") +
            (src.blank_count > 0 ? " · 空白 " + src.blank_count : "") +
            (src.missing_count > 0 ? " · 缺失 " + src.missing_count : "")
        );
        chipRow.appendChild(chip);
      });
      frag.appendChild(chipRow);
    }

    const visRows = getFilteredResultRows();
    const visSet = new Set(visRows.map((r) => r.student_id));
    const activeChecked = Array.from(ui.results.checkedIds).filter((sid) => visSet.has(sid));

    // 按需浮出的轻量批量操作栏（仅在有勾选时显示）
    if (activeChecked.length > 0) {
      const bBar = el("div", "results-batch-bar");
      bBar.setAttribute("data-testid", "results-batch-bar");
      bBar.appendChild(el("span", "", "已勾选当前可见 " + activeChecked.length + " 名学生（不触碰筛选外隐藏项）"));
      const bActs = el("div", "results-batch-actions");
      [
        { label: "批量确认结果", fn: () => openBatchDecisionPreview("confirm_results", {}) },
        { label: "批量授权公开", fn: () => openBatchDecisionPreview("authorize_publish", {}) },
        {
          label: "设为不参加下一轮",
          fn: () =>
            openBatchDecisionPreview("set_next_round", {
              next_round_decision: "not_participate",
              decision_basis: "教师批量核对确认不参加下一轮",
            }),
        },
        {
          label: "设为参加下一轮",
          fn: () =>
            openBatchDecisionPreview("set_next_round", {
              next_round_decision: "participate",
              decision_basis: "教师批量核对确认参加下一轮",
            }),
        },
      ].forEach((act) => {
        const btn = el("button", "btn-secondary", act.label);
        btn.type = "button";
        btn.addEventListener("click", act.fn);
        bActs.appendChild(btn);
      });
      const clrB = el("button", "btn-text", "取消勾选");
      clrB.type = "button";
      clrB.addEventListener("click", () => {
        ui.results.checkedIds = new Set();
        render();
      });
      bActs.appendChild(clrB);
      bBar.appendChild(bActs);
      frag.appendChild(bBar);
    }

    const selectedRow =
      matrix && ui.results.selectedStudentId
        ? (matrix.rows || []).find((r) => r.student_id === ui.results.selectedStudentId) || null
        : null;

    const layout = el("div", selectedRow ? "results-layout with-drawer" : "results-layout");

    // 左侧列表
    const listWrap = el("div", "table-list");
    const head = el("div", "result-row head");
    const allCb = el("input");
    allCb.type = "checkbox";
    allCb.checked = visRows.length > 0 && activeChecked.length === visRows.length;
    allCb.addEventListener("change", (e) => {
      if (e.target.checked) {
        ui.results.checkedIds = new Set(visRows.map((r) => r.student_id));
      } else {
        ui.results.checkedIds = new Set();
      }
      render();
    });
    head.appendChild(allCb);
    ["学号", "姓名", "组别", "最终结论", "结果确认", "公开授权", "下一轮", "核对提示"].forEach((t) =>
      head.appendChild(el("span", "", t))
    );
    listWrap.appendChild(head);

    if (visRows.length === 0) {
      listWrap.appendChild(
        el(
          "div",
          "filter-empty",
          ui.results.filter === "attention"
            ? "当前没有需要优先核对的异常或差异学生，可切换到“全部”查看完整名单。"
            : "当前筛选条件下没有匹配的学生记录。"
        )
      );
    } else {
      visRows.forEach((r) => {
        const d = r.decision || {};
        const fl = r.flags || {};
        const rowEl = el(
          "div",
          ui.results.selectedStudentId === r.student_id ? "result-row selected" : "result-row"
        );
        rowEl.setAttribute("data-result-sid", r.student_id);

        const cb = el("input");
        cb.type = "checkbox";
        cb.checked = ui.results.checkedIds.has(r.student_id);
        cb.addEventListener("click", (e) => e.stopPropagation());
        cb.addEventListener("change", (e) => {
          if (e.target.checked) ui.results.checkedIds.add(r.student_id);
          else ui.results.checkedIds.delete(r.student_id);
          render();
        });
        rowEl.appendChild(cb);
        rowEl.appendChild(el("span", "mono", r.student_id));
        rowEl.appendChild(el("span", "", r.name));
        rowEl.appendChild(el("span", "", r.group_id));
        rowEl.appendChild(el("span", "", d.final_conclusion || "—"));
        rowEl.appendChild(
          el("span", d.result_confirmed ? "result-flag-ok" : "result-flag-muted", d.result_confirmed ? "已确认" : "未确认")
        );
        rowEl.appendChild(
          el("span", d.publish_authorized ? "result-flag-ok" : "result-flag-muted", d.publish_authorized ? "允许公开" : "未授权")
        );
        rowEl.appendChild(
          el(
            "span",
            d.next_round_decision === "participate" ? "result-flag-warn" : "result-flag-muted",
            DECISION_LABELS[d.next_round_decision] || "待定"
          )
        );
        rowEl.appendChild(
          el(
            "span",
            fl.needs_attention ? "result-flag-warn" : "result-flag-muted",
            fl.needs_attention ? (fl.attention_reasons || []).join(" · ") : ""
          )
        );

        rowEl.addEventListener("click", () => {
          ui.results.selectedStudentId = r.student_id;
          syncDrawerDraftFromRow(r.student_id);
          render();
        });
        listWrap.appendChild(rowEl);
      });
    }
    layout.appendChild(listWrap);

    // 按需展开的右侧学生明细抽屉（平时收起保持界面安静）
    if (selectedRow && ui.results.drawerDraft) {
      const dr = ui.results.drawerDraft;
      const drawer = el("aside", "result-drawer");
      drawer.setAttribute("data-testid", "result-detail-drawer");

      const dHead = el("div", "result-drawer-head");
      const titleBox = el("div");
      titleBox.appendChild(el("div", "result-drawer-title", selectedRow.name + "（" + selectedRow.student_id + "）"));
      titleBox.appendChild(
        el(
          "div",
          "result-drawer-sub",
          selectedRow.group_id + " · 组长：" + (selectedRow.chair_name || "—") + " · 导师：" + (selectedRow.advisor_name || "—")
        )
      );
      dHead.appendChild(titleBox);
      const closeB = el("button", "icon-btn", "✕");
      closeB.type = "button";
      closeB.addEventListener("click", () => {
        ui.results.selectedStudentId = null;
        ui.results.drawerDraft = null;
        render();
      });
      dHead.appendChild(closeB);
      drawer.appendChild(dHead);

      // 原始来源对比区（支持一键采纳结论，绝不自动把原始意见写进公开备注）
      drawer.appendChild(el("div", "result-section-label", "各来源原始记录（原始意见不自动对外公开）"));
      if (!selectedRow.sources || selectedRow.sources.length === 0) {
        drawer.appendChild(el("div", "popover-desc", "尚未收集外部结果表，可直接手填最终结论与决定。"));
      } else {
        selectedRow.sources.forEach((src) => {
          const card = el("div", "result-source-card");
          const ch = el("div", "result-source-card-head");
          ch.appendChild(el("span", "", src.source_label + " v" + src.source_version + (src.location ? " · " + src.location : "")));
          if (!src.missing && src.raw_conclusion) {
            const adoptB = el("button", "btn-text", "采纳结论");
            adoptB.type = "button";
            adoptB.addEventListener("click", () => {
              dr.final_conclusion = src.raw_conclusion || "";
              dr.adopted_source_id = src.source_id;
              dr.decision_basis = "采纳来源：" + src.source_label;
              render();
            });
            ch.appendChild(adoptB);
          }
          card.appendChild(ch);
          if (src.missing) {
            card.appendChild(el("div", "result-flag-warn", "该来源缺少此学号记录"));
          } else {
            card.appendChild(
              el("div", "", "结论：" + (src.raw_conclusion === null ? "（空单元格）" : src.raw_conclusion === "" ? "（空字符串）" : src.raw_conclusion))
            );
            if (src.raw_opinion !== null && src.raw_opinion !== "") {
              card.appendChild(el("div", "", "原始意见：" + src.raw_opinion));
            }
            if (src.raw_score !== null && src.raw_score !== "") {
              card.appendChild(el("div", "", "原始成绩：" + src.raw_score));
            }
          }
          drawer.appendChild(card);
        });
      }

      // 教师确认与三项独立决定区
      drawer.appendChild(el("div", "result-section-label", "教师确认与三项独立决定"));

      const fConc = el("div", "result-decision-field");
      fConc.appendChild(el("label", "", "最终结论（保留原文，不自动改写）"));
      const inpConc = el("input");
      inpConc.type = "text";
      inpConc.value = dr.final_conclusion;
      inpConc.placeholder = "如：通过 / 修改后通过 / 暂缓通过";
      inpConc.addEventListener("input", (e) => {
        dr.final_conclusion = e.target.value;
      });
      fConc.appendChild(inpConc);
      drawer.appendChild(fConc);

      const fPub = el("div", "result-decision-field");
      fPub.appendChild(el("label", "", "可公开备注（仅在授权公开后写入学生/导师查询表）"));
      const taPub = el("textarea");
      taPub.value = dr.public_note;
      taPub.placeholder = "按需整理对外说明，默认留空";
      taPub.addEventListener("input", (e) => {
        dr.public_note = e.target.value;
      });
      fPub.appendChild(taPub);
      drawer.appendChild(fPub);

      const fInt = el("div", "result-decision-field");
      fInt.appendChild(el("label", "", "内部备注（仅本机留存，严禁出现在任何对外导出或子项目中）"));
      const taInt = el("textarea");
      taInt.value = dr.internal_note;
      taInt.placeholder = "仅供教务/老师内部备查";
      taInt.addEventListener("input", (e) => {
        dr.internal_note = e.target.value;
      });
      fInt.appendChild(taInt);
      drawer.appendChild(fInt);

      const fBasis = el("div", "result-decision-field");
      fBasis.appendChild(el("label", "", "决定依据 / 例外理由"));
      const inpBasis = el("input");
      inpBasis.type = "text";
      inpBasis.value = dr.decision_basis;
      inpBasis.placeholder = "例如：采纳整理版 / 缓答人工例外";
      inpBasis.addEventListener("input", (e) => {
        dr.decision_basis = e.target.value;
      });
      fBasis.appendChild(inpBasis);
      drawer.appendChild(fBasis);

      const fNext = el("div", "result-decision-field");
      fNext.appendChild(el("label", "", "独立决定 ③：是否参加下一轮答辩"));
      const selNext = el("select");
      [
        { v: "pending", t: "待定" },
        { v: "participate", t: "参加下一轮" },
        { v: "not_participate", t: "不参加下一轮" },
      ].forEach((o) => {
        const op = el("option", "", o.t);
        op.value = o.v;
        if (dr.next_round_decision === o.v) op.selected = true;
        selNext.appendChild(op);
      });
      selNext.addEventListener("change", (e) => {
        dr.next_round_decision = e.target.value;
      });
      fNext.appendChild(selNext);
      drawer.appendChild(fNext);

      const toggles = el("div", "result-toggles");
      const lConf = el("label");
      const cbConf = el("input");
      cbConf.type = "checkbox";
      cbConf.checked = Boolean(dr.result_confirmed);
      cbConf.addEventListener("change", (e) => {
        dr.result_confirmed = e.target.checked;
        if (!dr.result_confirmed) dr.publish_authorized = false;
        render();
      });
      lConf.appendChild(cbConf);
      lConf.appendChild(document.createTextNode("独立决定 ①：确认最终结果"));
      toggles.appendChild(lConf);

      const lPub = el("label");
      const cbPub = el("input");
      cbPub.type = "checkbox";
      cbPub.checked = Boolean(dr.publish_authorized);
      cbPub.addEventListener("change", (e) => {
        dr.publish_authorized = e.target.checked;
        render();
      });
      lPub.appendChild(cbPub);
      lPub.appendChild(document.createTextNode("独立决定 ②：授权对外公开（学生/导师结果表）"));
      toggles.appendChild(lPub);
      drawer.appendChild(toggles);

      if (dr.error) drawer.appendChild(el("div", "popover-error", dr.error));

      const revLogs = (selectedRow.decision && selectedRow.decision.revision_log) || [];
      if (revLogs.length > 0) {
        drawer.appendChild(
          el("div", "popover-desc", "已留痕更正 " + revLogs.length + " 次（最近：" + (revLogs[revLogs.length - 1].note || "") + "）")
        );
      }

      const dActs = el("div", "result-drawer-actions");
      const saveRowB = el("button", "btn-primary", "更新此学生决定");
      saveRowB.type = "button";
      saveRowB.setAttribute("data-action", "save-student-decision");
      saveRowB.addEventListener("click", async () => {
        dr.error = "";
        const res = await api().update_student_decision(dr.student_id, {
          final_conclusion: dr.final_conclusion,
          public_note: dr.public_note,
          internal_note: dr.internal_note,
          result_confirmed: dr.result_confirmed,
          publish_authorized: dr.publish_authorized,
          next_round_decision: dr.next_round_decision,
          decision_basis: dr.decision_basis,
          adopted_source_id: dr.adopted_source_id,
        });
        if (!res || !res.ok) {
          dr.error = (res && res.message) || "更新失败";
          render();
          return;
        }
        applyStateResponse(
          res,
          res.content_corrected
            ? "已更正并留痕，原公开授权已自动撤回等待重新核对。"
            : "已更新学生决定到草稿，请记得点击“保存批次”。"
        );
        await loadResultReviewMatrix();
      });
      dActs.appendChild(saveRowB);
      drawer.appendChild(dActs);
      layout.appendChild(drawer);
    }

    frag.appendChild(layout);
    return frag;
  }

  function renderRound7Modal(m, shade, sheet) {
    if (m.kind === "result_import") {
      sheet.setAttribute("data-testid", "result-import-modal");
      sheet.appendChild(el("h2", "", "收集答辩结果 / 意见来源"));
      const seg = el("div", "segmented");
      [
        { id: "file", label: "选择 Excel 文件" },
        { id: "paste", label: "粘贴表格" },
      ].forEach((t) => {
        const b = el("button", m.tab === t.id ? "active" : "", t.label);
        b.type = "button";
        b.addEventListener("click", () => {
          m.tab = t.id;
          m.previewId = "";
          m.preview = null;
          m.error = "";
          render();
        });
        seg.appendChild(b);
      });
      sheet.appendChild(seg);

      const card = el("div", "fields-card");
      const addField = (labelText, control) => {
        const r = el("div", "field-row");
        r.appendChild(el("label", "", labelText));
        r.appendChild(control);
        card.appendChild(r);
      };

      const purSel = el("select");
      [
        { v: "raw_opinion", t: "原始意见收集表（如 F21）" },
        { v: "organized_result", t: "整理版结果表（如 F12 / F17）" },
        { v: "score_sheet", t: "成绩登记表（仅读实有成绩列）" },
        { v: "other", t: "其他核对来源" },
      ].forEach((o) => {
        const op = el("option", "", o.t);
        op.value = o.v;
        if (m.sourcePurpose === o.v) op.selected = true;
        purSel.appendChild(op);
      });
      purSel.addEventListener("change", (e) => {
        m.sourcePurpose = e.target.value;
        m.previewId = "";
        m.preview = null;
      });
      addField("来源用途", purSel);

      const lblInp = el("input");
      lblInp.type = "text";
      lblInp.value = m.sourceLabel;
      lblInp.placeholder = "如：意见收集表 / 整理版（留空用文件名）";
      lblInp.addEventListener("input", (e) => {
        m.sourceLabel = e.target.value;
        m.previewId = "";
        m.preview = null;
      });
      addField("来源名称", lblInp);

      const metaRow = el("div", "toolbar-controls");
      const cohInp = el("input");
      cohInp.type = "number";
      cohInp.value = String(m.cohort);
      cohInp.style.width = "88px";
      cohInp.addEventListener("change", (e) => {
        m.cohort = Number(e.target.value);
        m.previewId = "";
      });
      const stSel = el("select");
      [
        { v: "proposal", t: "开题答辩" },
        { v: "defense", t: "毕业论文答辩" },
      ].forEach((o) => {
        const op = el("option", "", o.t);
        op.value = o.v;
        if (m.stage === o.v) op.selected = true;
        stSel.appendChild(op);
      });
      stSel.addEventListener("change", (e) => {
        m.stage = e.target.value;
        m.previewId = "";
      });
      const rdSel = el("select");
      [1, 2, 3].forEach((n) => {
        const op = el("option", "", "第" + n + "次");
        op.value = String(n);
        if (Number(m.roundNum) === n) op.selected = true;
        rdSel.appendChild(op);
      });
      rdSel.addEventListener("change", (e) => {
        m.roundNum = Number(e.target.value);
        m.previewId = "";
      });
      metaRow.appendChild(cohInp);
      metaRow.appendChild(stSel);
      metaRow.appendChild(rdSel);
      addField("届别/阶段/次数", metaRow);
      sheet.appendChild(card);

      if (m.tab === "file") {
        const pickRow = el("div", "toolbar-controls");
        const pickB = el("button", "btn-secondary", m.filename ? "更换文件（" + m.filename + "）" : "选择 .xlsx 文件");
        pickB.type = "button";
        pickB.addEventListener("click", async () => {
          const r = await api().pick_excel_file_dialog();
          if (r && r.ok && !r.cancelled && r.inspection) {
            m.filePath = r.inspection.path;
            m.filename = r.inspection.filename;
            m.sheets = (r.inspection.sheets || []).map((s) => s.sheet);
            m.sheetName = m.sheets[0] || "";
            await runResultImportPreview();
          }
        });
        pickRow.appendChild(pickB);
        if (m.filePath) {
          const pvB = el("button", "btn-secondary", "解析预览");
          pvB.type = "button";
          pvB.addEventListener("click", runResultImportPreview);
          pickRow.appendChild(pvB);
        }
        sheet.appendChild(pickRow);
      } else {
        const ta = el("textarea", "paste-textarea");
        ta.value = m.pasteText;
        ta.placeholder = "从 Excel / WPS 连同表头复制（至少包含“学号”及“答辩结果/修改意见/成绩”之一）";
        ta.addEventListener("input", (e) => {
          m.pasteText = e.target.value;
          m.previewId = "";
          m.preview = null;
          if (m.error) {
            m.error = "";
            const errEl = sheet.querySelector(".popover-error");
            if (errEl) errEl.remove();
          }
        });
        sheet.appendChild(ta);
        const pvB = el("button", "btn-secondary", "解析粘贴预览");
        pvB.type = "button";
        pvB.addEventListener("click", runResultImportPreview);
        sheet.appendChild(pvB);
      }

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

      if (m.preview) {
        const pv = m.preview;
        const box = el("div", "delta-grid");
        box.appendChild(
          el(
            "div",
            "delta-row",
            "识别结果：有效匹配 " +
              pv.valid_count +
              " 人 · 来源缺失 " +
              pv.missing_from_source_count +
              " 人 · 定位错误 " +
              (pv.errors || []).length +
              " 项" +
              (pv.idempotent_match_id ? " · 与已导入版本内容完全一致（幂等）" : "")
          )
        );
        sheet.appendChild(box);
        if (pv.errors && pv.errors.length > 0) {
          const elist = el("div", "import-scroll-list");
          pv.errors.slice(0, 15).forEach((er) => {
            elist.appendChild(el("div", "popover-error", "[" + er.sheet + " 第" + er.row + "行第" + er.col + "列] " + er.message));
          });
          sheet.appendChild(elist);
        }
      }

      const foot = el("div", "modal-footer");
      const cancelB = el("button", "btn-secondary", "取消");
      cancelB.type = "button";
      cancelB.addEventListener("click", async () => {
        if (m.previewId && api()) await api().cancel_result_import_preview(m.previewId);
        ui.modal = null;
        render();
      });
      foot.appendChild(cancelB);
      if (m.previewId && m.preview && m.preview.can_apply) {
        const okB = el("button", "btn-primary", "确认收集来源");
        okB.type = "button";
        okB.disabled = m.loading;
        okB.setAttribute("data-action", "confirm-result-import");
        okB.addEventListener("click", confirmResultImportApply);
        foot.appendChild(okB);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "result_batch_preview" && m.preview) {
      const pv = m.preview;
      sheet.setAttribute("data-testid", "result-batch-preview-modal");
      sheet.appendChild(el("h2", "", "批量操作确认"));
      const box = el("div", "delta-grid");
      box.appendChild(
        el(
          "div",
          "delta-row",
          "已勾选可见学生 " + pv.selected_count + " 人 · 将生效 " + pv.affected_count + " 人 · 自动排除 " + pv.excluded_count + " 人"
        )
      );
      if (pv.samples && pv.samples.length > 0) {
        box.appendChild(
          el(
            "div",
            "delta-row",
            "生效样例：" + pv.samples.map((s) => s.name + "（" + s.student_id + "）").join("、")
          )
        );
      }
      sheet.appendChild(box);
      if (pv.excluded && pv.excluded.length > 0) {
        const exList = el("div", "import-scroll-list");
        pv.excluded.slice(0, 12).forEach((ex) => {
          exList.appendChild(el("div", "popover-error", (ex.name || "") + "（" + ex.student_id + "）：" + ex.reason));
        });
        sheet.appendChild(exList);
      }
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      foot.appendChild(cB);
      if (pv.can_apply) {
        const okB = el("button", "btn-primary", "确认批量生效");
        okB.type = "button";
        okB.disabled = m.loading;
        okB.addEventListener("click", async () => {
          m.loading = true;
          render();
          try {
            const res = await api().apply_batch_decision(pv.preview_id);
            if (!res || !res.ok) {
              m.error = (res && res.message) || "批量提交失败";
              return;
            }
            ui.modal = null;
            ui.results.checkedIds = new Set();
            applyStateResponse(res, "批量操作已生效（" + (res.applied_count || 0) + " 人）。");
            await loadResultReviewMatrix();
          } finally {
            m.loading = false;
            render();
          }
        });
        foot.appendChild(okB);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "result_source_diff") {
      sheet.setAttribute("data-testid", "result-source-diff-modal");
      sheet.appendChild(el("h2", "", "多来源差异核对"));
      const pw = m.pairwise || [];
      if (pw.length === 0) {
        sheet.appendChild(el("p", "popover-desc", "至少需要 2 份来源才可进行两两对比。"));
      } else {
        const list = el("div", "import-scroll-list");
        pw.forEach((p) => {
          const box = el("div", "result-source-card");
          box.appendChild(el("div", "result-source-card-head", p.source_a_label + "  对比  " + p.source_b_label));
          box.appendChild(
            el(
              "div",
              "",
              "结论差异 " +
                (p.result_diff || []).length +
                " 人 · 备注/意见差异 " +
                (p.note_diff || []).length +
                " 人 · 空白（" +
                p.source_a_label +
                " " +
                (p.blank_a || []).length +
                " / " +
                p.source_b_label +
                " " +
                (p.blank_b || []).length +
                "）"
            )
          );
          if (p.result_diff && p.result_diff.length > 0) {
            box.appendChild(el("div", "result-flag-warn", "结论差异学号：" + p.result_diff.slice(0, 12).join("、")));
          }
          if (p.note_diff && p.note_diff.length > 0) {
            box.appendChild(el("div", "popover-desc", "备注差异学号：" + p.note_diff.slice(0, 12).join("、")));
          }
          list.appendChild(box);
        });
        sheet.appendChild(list);
      }
      const foot = el("div", "modal-footer");
      const closeB = el("button", "btn-secondary", "关闭");
      closeB.type = "button";
      closeB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      foot.appendChild(closeB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "next_round_create" && m.plan) {
      const pl = m.plan;
      const cnt = pl.counts || {};
      sheet.setAttribute("data-testid", "next-round-create-modal");
      sheet.appendChild(el("h2", "", "创建下一轮答辩项目"));

      const sum = el("div", "delta-grid");
      sum.appendChild(
        el(
          "div",
          "delta-row",
          "本轮总数 " +
            cnt.total +
            " 人 · 参加下一轮 " +
            cnt.participate +
            " 人 · 不参加 " +
            cnt.not_participate +
            " 人 · 待定 " +
            cnt.pending +
            " 人"
        )
      );
      sum.appendChild(
        el(
          "div",
          "delta-row",
          "目标场次：" +
            pl.target_cohort +
            "届 第" +
            pl.target_round +
            "次" +
            (pl.target_stage === "defense" ? "毕业论文答辩" : "开题答辩") +
            "（原项目只读不变，仅白名单复制学生基础资料与专业目录）"
        )
      );
      sheet.appendChild(sum);

      if (pl.blockers && pl.blockers.length > 0) {
        pl.blockers.forEach((bk) => sheet.appendChild(el("div", "popover-error", bk.message)));
      }

      if (pl.can_create && !m.created) {
        const card = el("div", "fields-card");
        const rT = el("div", "field-row");
        rT.appendChild(el("label", "", "新项目名称"));
        const tInp = el("input");
        tInp.type = "text";
        tInp.value = m.title;
        tInp.addEventListener("input", (e) => (m.title = e.target.value));
        rT.appendChild(tInp);
        card.appendChild(rT);

        const rG = el("div", "field-row");
        rG.appendChild(el("label", "", "答辩组数"));
        const gInp = el("input");
        gInp.type = "number";
        gInp.min = "1";
        gInp.value = String(m.groupCount);
        gInp.addEventListener("input", (e) => (m.groupCount = Math.max(1, Number(e.target.value) || 1)));
        rG.appendChild(gInp);
        card.appendChild(rG);

        const rD = el("div", "field-row");
        rD.appendChild(el("label", "", "各组最大人数差"));
        const dInp = el("input");
        dInp.type = "number";
        dInp.min = "0";
        dInp.value = String(m.maxSizeDiff);
        dInp.addEventListener("input", (e) => (m.maxSizeDiff = Math.max(0, Number(e.target.value) || 0)));
        rD.appendChild(dInp);
        card.appendChild(rD);
        sheet.appendChild(card);

        const optsBox = el("div", "result-toggles");
        const lHist = el("label");
        const cbH = el("input");
        cbH.type = "checkbox";
        cbH.checked = Boolean(m.linkParentHistory);
        cbH.addEventListener("change", (e) => (m.linkParentHistory = e.target.checked));
        lHist.appendChild(cbH);
        lHist.appendChild(document.createTextNode(" 自动提取本轮明确组长作为下一轮历史回避（仅针对入选学号）"));
        optsBox.appendChild(lHist);

        const lTr = el("label");
        const cbT = el("input");
        cbT.type = "checkbox";
        cbT.checked = Boolean(m.includeTeacherRoster);
        cbT.addEventListener("change", (e) => (m.includeTeacherRoster = e.target.checked));
        lTr.appendChild(cbT);
        lTr.appendChild(document.createTextNode(" 带入本校教师名录供重新勾选参评（不预选整套评委，秘书助理留空）"));
        optsBox.appendChild(lTr);
        sheet.appendChild(optsBox);

        if (pl.participants && pl.participants.length > 0) {
          const pList = el("div", "import-scroll-list");
          pl.participants.slice(0, 12).forEach((p) => {
            pList.appendChild(
              el(
                "div",
                "delta-row",
                p.student_id + " · " + p.name + " · 原组长：" + p.prior_chair_name + (p.decision_basis ? "（" + p.decision_basis + "）" : "")
              )
            );
          });
          if (pl.participants.length > 12) {
            pList.appendChild(el("div", "popover-desc", "…… 共 " + pl.participants.length + " 名入选学生"));
          }
          sheet.appendChild(pList);
        }
      }

      if (m.created) {
        const okBox = el("div", "delta-grid");
        okBox.appendChild(
          el(
            "div",
            "delta-row",
            "已创建独立下一轮项目：" +
              m.created.child_title +
              "（" +
              m.created.student_count +
              " 人 / " +
              m.created.group_count +
              " 组 / 已关联历史组长 " +
              m.created.history_linked_count +
              " 人）"
          )
        );
        sheet.appendChild(okBox);
      }

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

      const foot = el("div", "modal-footer");
      const cancelB = el("button", "btn-secondary", m.created ? "关闭" : "取消");
      cancelB.type = "button";
      cancelB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      foot.appendChild(cancelB);

      if (m.created) {
        const openChildB = el("button", "btn-primary", "打开新项目");
        openChildB.type = "button";
        openChildB.addEventListener("click", async () => {
          const r = await api().open_created_child_project(m.created.child_path, false);
          if (applyStateResponse(r, "已打开下一轮独立项目，请配置正式教师并执行自动分组。")) {
            ui.modal = null;
            ui.nav = "groups";
            render();
          }
        });
        foot.appendChild(openChildB);
      } else if (pl.can_create) {
        const okB = el("button", "btn-primary", "确认并保存新项目");
        okB.type = "button";
        okB.disabled = m.loading;
        okB.setAttribute("data-action", "confirm-create-next-round");
        okB.addEventListener("click", async () => {
          m.loading = true;
          m.error = "";
          render();
          try {
            const res = await api().create_next_round_project(m.previewId, {
              title: m.title,
              group_count: m.groupCount,
              max_size_diff: m.maxSizeDiff,
              include_teacher_roster: m.includeTeacherRoster,
              link_parent_history: m.linkParentHistory,
              note: m.note,
            });
            if (!res || res.cancelled) return;
            if (!res.ok) {
              m.error = res.message || "创建失败";
              return;
            }
            m.created = res;
            if (res.state) ui.state = res.state;
          } finally {
            m.loading = false;
            render();
          }
        });
        foot.appendChild(okB);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    return null;
  }

  // 供实机验收脚本操控界面与验证真实拖拽（不伪造任何业务数据）
  window.__desktopApp5Debug = {
    getStateSummary: function () {
      return ui.state
        ? {
            is_open: ui.state.is_open,
            group_count: ui.state.groups.length,
            student_count: ui.state.students.length,
            dirty: ui.state.status.dirty,
            can_undo: ui.state.manual.can_undo,
            can_redo: ui.state.manual.can_redo,
            has_manual_popover: Boolean(ui.manualPopover),
            manual_step: ui.manualPopover ? ui.manualPopover.step : null,
            manual_status: ui.manualPopover && ui.manualPopover.preview ? ui.manualPopover.preview.status : null,
          }
        : null;
    },
    setView: function (opts) {
      if (!opts) return;
      if (opts.nav) ui.nav = opts.nav;
      if (opts.teachersTab) ui.teachersTab = opts.teachersTab;
      if (opts.viewMode) ui.viewMode = opts.viewMode;
      if (opts.selectedGroupId !== undefined) ui.selectedGroupId = opts.selectedGroupId;
      if (opts.searchQuery !== undefined) ui.searchQuery = opts.searchQuery;
      if (opts.closePopover) {
        ui.popover = null;
        ui.manualPopover = null;
        ui.drag = null;
      }
      if (opts.closeModal) ui.modal = null;
      render();
    },
    openManualPopover: function (sid, mode) {
      return openManualPopover(sid, mode);
    },
    triggerMovePreview: function (sid, gid) {
      return triggerMovePreview(sid, gid, null);
    },
    triggerSwapPreview: function (sidA, sidB) {
      return triggerSwapPreview(sidA, sidB, null);
    },
    confirmManual: function () {
      return confirmManualAdjustment();
    },
    cancelManual: function () {
      return closeManualPopover();
    },
    undo: handleUndo,
    redo: handleRedo,
    refresh: refreshState,
    openExcelImport: openExcelImportWizard,
    openPrintPreview: openPrintPreviewForFile,
    loadImportPreviewDirect: async function (path, sheetName, mode) {
      openExcelImportWizard(mode || "replace_students", false);
      const res = await api().preview_excel_import(path, sheetName || null, null, null, null, null, null);
      if (ui.modal && ui.modal.kind === "excel_import") {
        if (res && res.ok) {
          ui.modal.inspection = { filename: res.parsed.filename, path: res.parsed.path, sheets: [{ sheet: res.parsed.sheet, detected_kind: res.parsed.kind, selectable: true }] };
          ui.modal.selectedSheet = res.parsed.sheet;
          applyPreviewEnvelopeToModal(ui.modal, res);
        } else {
          ui.modal.error = (res && res.message) || "加载失败";
        }
        render();
      }
      return res;
    },
    getImportModalState: function () {
      const m = ui.modal && ui.modal.kind === "excel_import" ? ui.modal : null;
      if (!m) return null;
      return {
        tab: m.tab,
        applyMode: m.applyMode,
        previewId: m.previewId,
        loading: Boolean(m.loading),
        hasConfirmBtn: Boolean(document.querySelector('[data-action="confirm-excel-import"]')),
        staleNotice: m.staleNotice,
        error: m.error,
        historySourceStage: m.historySourceStage,
        historySourceRound: m.historySourceRound,
      };
    },
  };
  window.__desktopApp6Debug = window.__desktopApp5Debug;
  window.__desktopApp7Debug = Object.assign({}, window.__desktopApp5Debug, {
    openResultsPage: async function (filterId) {
      ui.nav = "results";
      if (filterId) ui.results.filter = filterId;
      await loadResultReviewMatrix();
      render();
      return ui.results.matrixData;
    },
    selectResultStudent: function (sid) {
      ui.results.selectedStudentId = sid;
      syncDrawerDraftFromRow(sid);
      render();
    },
    openResultImportModal: openResultImportModal,
    openNextRoundCreateModal: openNextRoundCreateModal,
    openSourceDiffModal: function () {
      const r7 = ui.state && ui.state.round7;
      if (!r7) return false;
      ui.modal = {
        kind: "result_source_diff",
        sources: r7.sources || [],
        pairwise: r7.pairwise_diffs || [],
      };
      render();
      return true;
    },
    triggerDirtyGuardModal: function () {
      guardDirty((f, d) => handleOpenProject(f, d));
      return Boolean(ui.modal && ui.modal.kind === "dirty");
    },
  });

  // ------------------------------------------------------------------
  // 第八轮：历届项目管理、归档只读、完整交接、仅交规则、换机恢复与沿用上届
  // ------------------------------------------------------------------

  async function loadArchiveProjectsList() {
    const bridge = api();
    if (!bridge || !bridge.list_archive_projects) return null;
    ui.archive.loading = true;
    try {
      const res = await bridge.list_archive_projects(
        ui.archive.cohortFilter ? Number(ui.archive.cohortFilter) : null,
        ui.archive.stageFilter || null,
        ui.archive.roundFilter ? Number(ui.archive.roundFilter) : null,
        ui.archive.query || "",
        Boolean(ui.archive.includeArchived)
      );
      if (res && res.ok) {
        ui.archive.items = res.items || [];
        ui.archive.cohorts = res.cohorts || [];
        ui.archive.total = res.total || 0;
      }
      return res;
    } finally {
      ui.archive.loading = false;
      render();
    }
  }

  async function refreshCohortPlanPreview(m) {
    const bridge = api();
    if (!bridge || !bridge.preview_new_cohort_creation) return;
    if (!m.sourceEntryId && !m.sourcePath) {
      m.cohortPlan = null;
      render();
      return;
    }
    const res = await bridge.preview_new_cohort_creation({
      source_entry_id: m.sourceEntryId || null,
      source_path: m.sourcePath || null,
      source_rev: m.sourceRev || null,
      title: m.title,
      cohort: Number(m.cohort) || 2028,
      stage: m.stage || "proposal",
      round_num: Number(m.round) || 1,
      include_teachers: Boolean(m.includeTeachers),
      include_rooms: Boolean(m.includeRooms),
      group_count: Number(m.groupCount) || 15,
      default_capacity: Number(m.defaultCapacity) || 36,
    });
    if (res && res.ok) {
      m.cohortPlan = res.plan;
      m.error = "";
    } else {
      m.cohortPlan = null;
      m.error = (res && res.message) || "无法预览沿用方案";
    }
    render();
  }

  async function openHandoverExportModal(entryIds) {
    const bridge = api();
    if (!bridge) return;
    const ids = (entryIds && entryIds.length ? entryIds : Array.from(ui.archive.selectedEntryIds)).filter(Boolean);
    if (!ids.length) {
      setNotice("请先在历届项目列表中勾选至少 1 个项目后再执行完整交接。", "error");
      render();
      return;
    }
    const pv = await bridge.preview_handover_for_entries(ids);
    if (!pv || !pv.ok) {
      setNotice((pv && pv.message) || "无法生成交接预览", "error");
      render();
      return;
    }
    ui.modal = {
      kind: "handover_export",
      entryIds: ids,
      preview: pv,
      bundleName: "学院答辩完整交接包",
      confirmPrivacy: false,
      confirmSavedOnly: false,
      error: "",
      result: null,
    };
    render();
  }

  async function openRulesOnlyModal(entryId) {
    const bridge = api();
    if (!bridge) return;
    const pv = await bridge.preview_rules_only_for_entry(entryId || null, null);
    if (!pv || !pv.ok) {
      setNotice((pv && pv.message) || "无法预览学院分组规则", "error");
      render();
      return;
    }
    ui.modal = {
      kind: "rules_only_export",
      entryId: entryId || null,
      preview: pv,
      error: "",
      exportedPath: "",
    };
    render();
  }

  function renderArchivePage() {
    const wrap = el("div", "archive-page");
    wrap.setAttribute("data-testid", "archive-page");

    const tb = el("div", "archive-toolbar");
    const filters = el("div", "archive-filters");

    const cSel = el("select");
    cSel.setAttribute("aria-label", "筛选届别");
    const cAll = el("option", "", "全部届别");
    cAll.value = "";
    cSel.appendChild(cAll);
    (ui.archive.cohorts || []).forEach((co) => {
      const op = el("option", "", co + " 届");
      op.value = String(co);
      if (String(ui.archive.cohortFilter) === String(co)) op.selected = true;
      cSel.appendChild(op);
    });
    cSel.addEventListener("change", (e) => {
      ui.archive.cohortFilter = e.target.value;
      loadArchiveProjectsList();
    });
    filters.appendChild(cSel);

    const sSel = el("select");
    sSel.setAttribute("aria-label", "筛选阶段");
    [
      { v: "", t: "全部阶段" },
      { v: "proposal", t: "开题答辩" },
      { v: "defense", t: "毕业论文答辩" },
    ].forEach((opt) => {
      const op = el("option", "", opt.t);
      op.value = opt.v;
      if (ui.archive.stageFilter === opt.v) op.selected = true;
      sSel.appendChild(op);
    });
    sSel.addEventListener("change", (e) => {
      ui.archive.stageFilter = e.target.value;
      loadArchiveProjectsList();
    });
    filters.appendChild(sSel);

    const qInp = el("input");
    qInp.type = "text";
    qInp.placeholder = "搜索标题、届别或编号";
    qInp.value = ui.archive.query;
    qInp.addEventListener("input", (e) => {
      ui.archive.query = e.target.value;
      loadArchiveProjectsList();
    });
    filters.appendChild(qInp);

    const archLbl = el("label", "archive-filters");
    const archCb = el("input");
    archCb.type = "checkbox";
    archCb.checked = Boolean(ui.archive.includeArchived);
    archCb.addEventListener("change", (e) => {
      ui.archive.includeArchived = e.target.checked;
      loadArchiveProjectsList();
    });
    archLbl.appendChild(archCb);
    archLbl.appendChild(el("span", "", "显示已归档"));
    filters.appendChild(archLbl);
    tb.appendChild(filters);

    const acts = el("div", "archive-actions");
    if (ui.state && ui.state.is_open && !ui.state.status.is_draft) {
      const regCurBtn = el("button", "btn-secondary", "登记当前项目");
      regCurBtn.type = "button";
      regCurBtn.addEventListener("click", async () => {
        const res = await api().register_current_project();
        if (applyStateResponse(res, "已登记到本机历届项目列表。")) loadArchiveProjectsList();
      });
      acts.appendChild(regCurBtn);
    }

    const regFilesBtn = el("button", "btn-secondary", "登记文件");
    regFilesBtn.type = "button";
    regFilesBtn.addEventListener("click", async () => {
      const res = await api().register_project_files_dialog();
      if (res && res.ok) {
        setNotice("已登记 " + res.registered_count + " 个项目文件。");
        loadArchiveProjectsList();
      } else if (res && !res.cancelled) {
        setNotice(res.message || "登记失败", "error");
        render();
      }
    });
    acts.appendChild(regFilesBtn);

    const scanBtn = el("button", "btn-secondary", "扫描文件夹");
    scanBtn.type = "button";
    scanBtn.addEventListener("click", async () => {
      const res = await api().scan_folder_dialog(false);
      if (res && res.ok) {
        const picked = new Set((res.items || []).filter((x) => x.ok).map((x) => x.path));
        ui.modal = { kind: "archive_scan", scan: res, checkedPaths: picked, error: "" };
        render();
      } else if (res && !res.cancelled) {
        setNotice(res.message || "扫描文件夹失败", "error");
        render();
      }
    });
    acts.appendChild(scanBtn);

    const hoBtn = el("button", "btn-primary", "完整交接" + (ui.archive.selectedEntryIds.size ? " (" + ui.archive.selectedEntryIds.size + ")" : ""));
    hoBtn.type = "button";
    hoBtn.addEventListener("click", () => openHandoverExportModal(null));
    acts.appendChild(hoBtn);

    const rstBtn = el("button", "btn-secondary", "验包 / 换机恢复");
    rstBtn.type = "button";
    rstBtn.addEventListener("click", async () => {
      const ver = await api().pick_and_verify_handover_dir();
      if (ver && !ver.cancelled) {
        ui.modal = { kind: "handover_verify_restore", verify: ver, error: "", restoreResult: null };
        render();
      }
    });
    acts.appendChild(rstBtn);

    const rulesBtn = el("button", "btn-secondary", "仅交规则");
    rulesBtn.type = "button";
    rulesBtn.addEventListener("click", () => {
      const sel = Array.from(ui.archive.selectedEntryIds);
      openRulesOnlyModal(sel.length === 1 ? sel[0] : null);
    });
    acts.appendChild(rulesBtn);

    tb.appendChild(acts);
    wrap.appendChild(tb);

    const listBox = el("div", "archive-list");
    if (!ui.archive.items || ui.archive.items.length === 0) {
      const empty = el("div", "archive-row");
      empty.appendChild(el("span", "archive-row-meta", "本机历届列表暂无匹配项目。可点击右上角“登记文件”“扫描文件夹”或“验包 / 换机恢复”。"));
      listBox.appendChild(empty);
    } else {
      ui.archive.items.forEach((item) => {
        const needsAttn = item.status === "missing" || item.status === "forked" || item.status === "error";
        const cls = "archive-row" + (item.archived ? " archived" : "") + (needsAttn ? " attention" : "");
        const row = el("div", cls);
        row.setAttribute("data-entry-id", item.entry_id);

        const cb = el("input");
        cb.type = "checkbox";
        cb.disabled = item.status === "missing" || item.status === "error";
        cb.checked = ui.archive.selectedEntryIds.has(item.entry_id);
        cb.addEventListener("change", (e) => {
          if (e.target.checked) ui.archive.selectedEntryIds.add(item.entry_id);
          else ui.archive.selectedEntryIds.delete(item.entry_id);
          render();
        });
        row.appendChild(cb);

        const main = el("div", "archive-row-main");
        const head = el("div", "archive-row-head");
        head.appendChild(el("span", "archive-row-title", item.title || "未命名项目"));
        head.appendChild(el("span", "tag-pill blue", (item.cohort || "") + "届 · " + (item.stage_label || "") + " · 第" + (item.round || 1) + "次"));
        if (item.archived) head.appendChild(el("span", "tag-pill", "归档只读"));
        if (item.is_legacy) head.appendChild(el("span", "tag-pill", "旧版只读"));
        if (item.status === "missing") head.appendChild(el("span", "tag-pill danger", "文件失联"));
        if (item.status === "forked") head.appendChild(el("span", "tag-pill warn", "同号分叉"));
        else if (item.is_duplicate_copy) head.appendChild(el("span", "tag-pill warn", "同号多副本"));
        if (item.status === "error") head.appendChild(el("span", "tag-pill danger", "读取异常"));
        main.appendChild(head);

        const meta = el("div", "archive-row-meta");
        meta.appendChild(el("span", "", "最新第 " + (item.latest_rev || 0) + " 版（共 " + (item.rev_count || 0) + " 版）"));
        meta.appendChild(el("span", "", "学生 " + (item.student_count || 0) + " 人 · " + (item.group_count || 0) + " 组"));
        if (item.result_batch_count > 0) {
          meta.appendChild(el("span", "", "结果批次 " + item.result_batch_count + " 版"));
        }
        if (item.parent_project_id) {
          const pTxt =
            item.parent_status === "linked" && item.parent_entries && item.parent_entries.length
              ? "源自：" + item.parent_entries[0].title + "（第 " + (item.parent_grouping_rev || "?") + " 版）"
              : "父项目未在本机登记（" + item.parent_project_id.slice(0, 8) + "…）";
          meta.appendChild(el("span", "", pTxt));
        }
        if (item.child_entries && item.child_entries.length) {
          meta.appendChild(el("span", "", "衍生子项目 " + item.child_entries.length + " 个"));
        }
        main.appendChild(meta);

        if (item.status_message) {
          main.appendChild(el("div", "manual-option-reason", item.status_message));
        }
        main.appendChild(el("div", "archive-row-path", item.path || ""));
        row.appendChild(main);

        const ops = el("div", "archive-row-ops");
        if (item.status === "missing") {
          const relBtn = el("button", "btn-primary", "重新定位");
          relBtn.type = "button";
          relBtn.addEventListener("click", async () => {
            const res = await api().relocate_archive_project_dialog(item.entry_id);
            if (res && res.ok) {
              setNotice("已重新定位并核验项目编号一致。");
              loadArchiveProjectsList();
            } else if (res && !res.cancelled) {
              setNotice(res.message || "重新定位失败", "error");
              render();
            }
          });
          ops.appendChild(relBtn);
        } else {
          const openBtn = el("button", "btn-secondary", "打开");
          openBtn.type = "button";
          openBtn.addEventListener("click", () => {
            guardDirty(async (f, d) => {
              const res = await api().open_archive_project(item.entry_id, f, d);
              if (applyStateResponse(res, null, { clearNotice: true })) {
                ui.nav = "groups";
                render();
              }
            });
          });
          ops.appendChild(openBtn);

          const archToggle = el("button", "btn-secondary", item.archived ? "解除归档" : "归档");
          archToggle.type = "button";
          archToggle.addEventListener("click", async () => {
            const res = await api().set_archive_project_archived(item.entry_id, !item.archived);
            if (applyStateResponse(res, item.archived ? "已解除归档只读标记。" : "已标记为归档只读（原文件未移动）。")) {
              loadArchiveProjectsList();
            }
          });
          ops.appendChild(archToggle);

          if (!item.is_legacy) {
            const nextCBtn = el("button", "btn-secondary", "沿用新建");
            nextCBtn.type = "button";
            nextCBtn.addEventListener("click", () => {
              guardDirty((f, d) => {
                openNewProjectModal(f, d, "cohort");
                if (ui.modal && ui.modal.kind === "new") {
                  ui.modal.sourceEntryId = item.entry_id;
                  ui.modal.sourceLabel = item.title;
                  ui.modal.cohort = (Number(item.cohort) || 2027) + 1;
                  ui.modal.title = ui.modal.cohort + " 届第 1 次开题答辩";
                  refreshCohortPlanPreview(ui.modal);
                }
              });
            });
            ops.appendChild(nextCBtn);
          }
        }

        const rmBtn = el("button", "btn-secondary", "移出列表");
        rmBtn.type = "button";
        rmBtn.title = "仅从本机历届列表移出，不会删除磁盘 .defense 文件";
        rmBtn.addEventListener("click", async () => {
          const res = await api().remove_archive_project(item.entry_id);
          if (res && res.ok) {
            ui.archive.selectedEntryIds.delete(item.entry_id);
            setNotice("已从本机列表移出（磁盘文件完整保留）。");
            loadArchiveProjectsList();
          }
        });
        ops.appendChild(rmBtn);

        row.appendChild(ops);
        listBox.appendChild(row);
      });
    }
    wrap.appendChild(listBox);
    return wrap;
  }

  function renderRound8NewProjectModal(m, shade, sheet) {
    sheet.className = "modal-sheet xl";
    sheet.appendChild(el("h2", "", "新建答辩项目"));

    const seg = el("div", "segment-row");
    [
      { id: "blank", label: "空白新建" },
      { id: "cohort", label: "沿用上届" },
      { id: "rules", label: "从规则文件" },
    ].forEach((tab) => {
      const b = el("button", m.mode === tab.id ? "segment-btn active" : "segment-btn", tab.label);
      b.type = "button";
      b.setAttribute("data-new-mode", tab.id);
      b.addEventListener("click", () => {
        m.mode = tab.id;
        m.error = "";
        if (tab.id === "cohort") refreshCohortPlanPreview(m);
        else render();
      });
      seg.appendChild(b);
    });
    sheet.appendChild(seg);

    const c1 = el("div", "fields-card cohort-compact-fields");
    const rTitle = el("div", "field-row");
    rTitle.appendChild(el("label", "", "项目名称"));
    const tInp = el("input");
    tInp.type = "text";
    tInp.value = m.title;
    tInp.addEventListener("input", (e) => (m.title = e.target.value));
    rTitle.appendChild(tInp);
    c1.appendChild(rTitle);

    const metaGrid = el("div", "cohort-meta-grid");
    const addCompact = (labelText, node) => {
      const box = el("div", "cohort-meta-cell");
      box.appendChild(el("label", "", labelText));
      box.appendChild(node);
      metaGrid.appendChild(box);
    };

    const cInp = el("input");
    cInp.type = "number";
    cInp.value = String(m.cohort || 2028);
    cInp.addEventListener("input", (e) => (m.cohort = Number(e.target.value) || 2028));
    addCompact("届别", cInp);

    const stSel = el("select");
    [
      { v: "proposal", t: "开题答辩" },
      { v: "defense", t: "毕业论文答辩" },
    ].forEach((o) => {
      const op = el("option", "", o.t);
      op.value = o.v;
      if (m.stage === o.v) op.selected = true;
      stSel.appendChild(op);
    });
    stSel.addEventListener("change", (e) => (m.stage = e.target.value));
    addCompact("答辩阶段", stSel);

    const rInp = el("input");
    rInp.type = "number";
    rInp.min = "1";
    rInp.value = String(m.round || 1);
    rInp.addEventListener("input", (e) => (m.round = Math.max(1, Number(e.target.value) || 1)));
    addCompact("第几次", rInp);

    if (m.mode !== "cohort" || !m.includeRooms) {
      const gInp = el("input");
      gInp.type = "number";
      gInp.min = "1";
      gInp.value = String(m.groupCount || 15);
      gInp.addEventListener("input", (e) => (m.groupCount = Math.max(1, Number(e.target.value) || 1)));
      addCompact("初始组数", gInp);
    }
    c1.appendChild(metaGrid);
    sheet.appendChild(c1);

    if (m.mode === "cohort") {
      const c2 = el("div", "fields-card");
      const srcRow = el("div", "field-row");
      srcRow.appendChild(el("label", "", "上届源项目"));
      const srcWrap = el("div", "archive-filters");
      const srcSel = el("select");
      const defOp = el("option", "", "从历届列表选择已保存项目");
      defOp.value = "";
      srcSel.appendChild(defOp);
      (ui.archive.items || [])
        .filter((x) => !x.is_legacy && x.status !== "missing" && x.status !== "error")
        .forEach((x) => {
          const op = el("option", "", x.title + "（" + x.cohort + "届 · 第" + x.latest_rev + "版）");
          op.value = x.entry_id;
          if (m.sourceEntryId === x.entry_id) op.selected = true;
          srcSel.appendChild(op);
        });
      srcSel.addEventListener("change", (e) => {
        m.sourceEntryId = e.target.value;
        m.sourcePath = "";
        refreshCohortPlanPreview(m);
      });
      srcWrap.appendChild(srcSel);

      const pickSrcB = el("button", "btn-secondary", "选择文件...");
      pickSrcB.type = "button";
      pickSrcB.addEventListener("click", async () => {
        const res = await api().pick_cohort_source_dialog();
        if (res && res.ok && res.source) {
          m.sourceEntryId = "";
          m.sourcePath = res.source.path;
          m.sourceLabel = res.source.title;
          refreshCohortPlanPreview(m);
        } else if (res && !res.cancelled) {
          m.error = res.message || "选择源项目失败";
          render();
        }
      });
      srcWrap.appendChild(pickSrcB);
      srcRow.appendChild(srcWrap);
      c2.appendChild(srcRow);

      // 两个完全独立且默认关闭的复选框
      const tCheckRow = el("label", "export-check-row");
      const tCb = el("input");
      tCb.type = "checkbox";
      tCb.checked = Boolean(m.includeTeachers);
      tCb.setAttribute("data-testid", "cohort-include-teachers");
      tCb.addEventListener("change", (e) => {
        m.includeTeachers = e.target.checked;
        refreshCohortPlanPreview(m);
      });
      tCheckRow.appendChild(tCb);
      tCheckRow.appendChild(el("span", "", "同时带入教师名录（全部重置为“不参评/待确认”，须在新一届重审勾选后才能排组）"));
      c2.appendChild(tCheckRow);

      const rCheckRow = el("label", "export-check-row");
      const rCb = el("input");
      rCb.type = "checkbox";
      rCb.checked = Boolean(m.includeRooms);
      rCb.setAttribute("data-testid", "cohort-include-rooms");
      rCb.addEventListener("change", (e) => {
        m.includeRooms = e.target.checked;
        refreshCohortPlanPreview(m);
      });
      rCheckRow.appendChild(rCb);
      rCheckRow.appendChild(el("span", "", "同时带入教室与组容量框架（仅保留组号/教室/容量，彻底清除旧评委、秘书与助理）"));
      c2.appendChild(rCheckRow);
      sheet.appendChild(c2);

      if (m.cohortPlan) {
        const grid = el("div", "cohort-plan-grid");
        const incBox = el("div", "cohort-plan-box");
        incBox.appendChild(el("h4", "", "将带入新项目（默认仅专业与规则）"));
        const ul1 = el("ul");
        (m.cohortPlan.included_fields || []).forEach((txt) => ul1.appendChild(el("li", "", txt)));
        incBox.appendChild(ul1);
        grid.appendChild(incBox);

        const excBox = el("div", "cohort-plan-box");
        excBox.appendChild(el("h4", "", "将彻底清除（零跨届残留）"));
        const ul2 = el("ul");
        (m.cohortPlan.excluded_fields || []).forEach((txt) => ul2.appendChild(el("li", "", txt)));
        excBox.appendChild(ul2);
        grid.appendChild(excBox);
        sheet.appendChild(grid);
      }
    }

    if (m.mode === "rules") {
      const c3 = el("div", "fields-card");
      const rRow = el("div", "field-row");
      rRow.appendChild(el("label", "", "规则 JSON 文件"));
      const pickR = el("button", "btn-secondary", m.rulesPath ? "重新选择规则文件" : "选择仅规则 JSON 文件...");
      pickR.type = "button";
      pickR.addEventListener("click", async () => {
        const res = await api().pick_and_validate_rules_json();
        if (res && res.ok) {
          m.rulesPath = res.path;
          m.rulesInfo = res;
          m.error = "";
          render();
        } else if (res && !res.cancelled) {
          m.rulesPath = "";
          m.rulesInfo = null;
          m.error = res.message || "规则文件校验未通过";
          render();
        }
      });
      rRow.appendChild(pickR);
      c3.appendChild(rRow);
      if (m.rulesInfo) {
        c3.appendChild(
          el(
            "div",
            "archive-row-meta",
            "已通过严格白名单校验：包含 " +
              m.rulesInfo.major_count +
              " 个专业（启用 " +
              m.rulesInfo.enabled_major_count +
              " 个），仅新建全新空名单项目，不覆盖任何现有项目。"
          )
        );
      }
      sheet.appendChild(c3);
    }

    if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

    const foot = el("div", "modal-footer");
    const cancelB = el("button", "btn-secondary", "取消");
    cancelB.type = "button";
    cancelB.addEventListener("click", () => {
      ui.modal = null;
      render();
    });
    const createB = el("button", "btn-primary", m.mode === "blank" ? "创建" : "选择保存位置并创建");
    createB.type = "button";
    createB.addEventListener("click", async () => {
      if (m.mode === "blank") {
        const groups = [];
        for (let i = 0; i < (m.groupCount || 15); i++) {
          const idxStr = String(i + 1).padStart(2, "0");
          groups.push({ id: "G" + idxStr, room: "X3" + idxStr, capacity: m.defaultCapacity || 36, teachers: [] });
        }
        const res = await api().create_blank_project(
          m.title,
          m.cohort,
          m.stage,
          m.round,
          groups,
          m.maxSizeDiff,
          Boolean(m.forceFlag),
          Boolean(m.discardResultDraft)
        );
        if (res && res.ok && !res.cancelled) {
          ui.modal = null;
          ui.nav = "groups";
          applyStateResponse(res, "已新建学院规则项目。", { clearNotice: true });
        } else if (res && !res.cancelled) {
          m.error = (res && res.message) || "创建失败";
          render();
        }
        return;
      }
      if (m.mode === "cohort") {
        const res = await api().create_new_cohort_dialog({
          source_entry_id: m.sourceEntryId || null,
          source_path: m.sourcePath || null,
          source_rev: m.sourceRev || null,
          title: m.title,
          cohort: Number(m.cohort) || 2028,
          stage: m.stage || "proposal",
          round_num: Number(m.round) || 1,
          include_teachers: Boolean(m.includeTeachers),
          include_rooms: Boolean(m.includeRooms),
          group_count: Number(m.groupCount) || 15,
          default_capacity: Number(m.defaultCapacity) || 36,
          open_after_create: true,
          force: Boolean(m.forceFlag),
          discard_result_draft: Boolean(m.discardResultDraft),
        });
        if (res && res.ok && !res.cancelled) {
          ui.modal = null;
          ui.nav = "groups";
          applyStateResponse(res, "已沿用上届配置创建新一届独立项目。", { clearNotice: true });
          loadArchiveProjectsList();
        } else if (res && !res.cancelled) {
          m.error = res.message || "创建新一届项目失败";
          render();
        }
        return;
      }
      if (m.mode === "rules") {
        if (!m.rulesPath) {
          m.error = "请先选择并通过校验的仅规则 JSON 文件。";
          render();
          return;
        }
        const res = await api().create_project_from_rules_dialog(m.rulesPath, {
          title: m.title,
          cohort: Number(m.cohort) || 2028,
          stage: m.stage || "proposal",
          round_num: Number(m.round) || 1,
          group_count: Number(m.groupCount) || 15,
          default_capacity: Number(m.defaultCapacity) || 36,
          open_after_create: true,
          force: Boolean(m.forceFlag),
          discard_result_draft: Boolean(m.discardResultDraft),
        });
        if (res && res.ok && !res.cancelled) {
          ui.modal = null;
          ui.nav = "groups";
          applyStateResponse(res, "已从学院规则文件新建空名单项目。", { clearNotice: true });
          loadArchiveProjectsList();
        } else if (res && !res.cancelled) {
          m.error = res.message || "从规则新建失败";
          render();
        }
      }
    });
    foot.appendChild(cancelB);
    foot.appendChild(createB);
    sheet.appendChild(foot);
    shade.appendChild(sheet);
    return shade;
  }

  function renderRound8Modal(m, shade, sheet) {
    sheet.className = "modal-sheet xl";

    if (m.kind === "archive_scan") {
      sheet.appendChild(el("h2", "", "扫描文件夹预览"));
      sheet.appendChild(el("div", "archive-row-meta", "目录：" + (m.scan.folder || "") + "（发现 " + (m.scan.count || 0) + " 个 .defense 文件，已自动跳过交接包备份目录）"));
      const list = el("div", "manual-option-list");
      (m.scan.items || []).forEach((it) => {
        const row = el("label", "export-check-row");
        const cb = el("input");
        cb.type = "checkbox";
        cb.disabled = !it.ok;
        cb.checked = m.checkedPaths.has(it.path);
        cb.addEventListener("change", (e) => {
          if (e.target.checked) m.checkedPaths.add(it.path);
          else m.checkedPaths.delete(it.path);
          render();
        });
        row.appendChild(cb);
        row.appendChild(
          el(
            "span",
            "",
            (it.title || it.path) +
              (it.ok ? " · " + it.cohort + "届 · 第" + it.latest_rev + "版" : "（异常：" + it.error_message + "）")
          )
        );
        list.appendChild(row);
      });
      sheet.appendChild(list);
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "取消");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const okB = el("button", "btn-primary", "登记所选 (" + m.checkedPaths.size + ")");
      okB.type = "button";
      okB.disabled = m.checkedPaths.size === 0;
      okB.addEventListener("click", async () => {
        const res = await api().confirm_register_scanned_paths(Array.from(m.checkedPaths));
        if (res && res.ok) {
          ui.modal = null;
          setNotice("已批量登记 " + res.registered_count + " 个项目。");
          loadArchiveProjectsList();
        } else {
          m.error = (res && res.message) || "登记失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(okB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "handover_export") {
      const pv = m.preview || {};
      sheet.appendChild(el("h2", "", "多项目完整交接（含历届全部版本与成绩批次）"));
      const nameRow = el("div", "field-row");
      nameRow.appendChild(el("label", "", "交接目录名"));
      const nInp = el("input");
      nInp.type = "text";
      nInp.value = m.bundleName;
      nInp.addEventListener("input", (e) => (m.bundleName = e.target.value));
      nameRow.appendChild(nInp);
      sheet.appendChild(nameRow);

      const pList = el("div", "manual-option-list");
      (pv.projects || []).forEach((p) => {
        const item = el("div", "manual-option-item");
        item.appendChild(el("div", "manual-option-top", (p.title || "") + "（" + p.cohort + "届 · " + p.stage_label + " · 第" + p.round + "次）"));
        item.appendChild(el("div", "manual-option-sub", "已保存 " + p.rev_count + " 个版本 · 结果批次 " + (p.result_batch_count || 0) + " 版 · 编号 " + String(p.project_id || "").slice(0, 8) + "…"));
        pList.appendChild(item);
      });
      sheet.appendChild(pList);

      if (pv.has_open_unsaved) {
        const uBox = el("div", "soft-warn-box");
        uBox.setAttribute("data-testid", "handover-unsaved-warn");
        uBox.appendChild(el("div", "", pv.unsaved_notice || "当前打开项目存在未保存改动或待确认预览。"));
        const uLbl = el("label", "export-check-row");
        const uCb = el("input");
        uCb.type = "checkbox";
        uCb.checked = Boolean(m.confirmSavedOnly);
        uCb.addEventListener("change", (e) => {
          m.confirmSavedOnly = e.target.checked;
          render();
        });
        uLbl.appendChild(uCb);
        uLbl.appendChild(el("span", "", "我已知晓：仅备份磁盘已保存版本，继续保留当前未保存编辑与撤销栈"));
        uBox.appendChild(uLbl);
        sheet.appendChild(uBox);
      }

      const privBox = el("div", "soft-warn-box");
      privBox.setAttribute("data-testid", "handover-privacy-box");
      privBox.appendChild(el("div", "", "敏感资料声明：" + (pv.privacy_notice || "包含历届个人信息、成绩和内部意见，文件未加密")));
      const pLbl = el("label", "export-check-row");
      const pCb = el("input");
      pCb.type = "checkbox";
      pCb.checked = Boolean(m.confirmPrivacy);
      pCb.addEventListener("change", (e) => {
        m.confirmPrivacy = e.target.checked;
        render();
      });
      pLbl.appendChild(pCb);
      pLbl.appendChild(el("span", "", "我已确认：交接包包含未加密师生信息与内部意见，将通过安全离线介质交给接任老师"));
      privBox.appendChild(pLbl);
      sheet.appendChild(privBox);

      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));
      if (m.result && m.result.ok) {
        sheet.appendChild(el("div", "delta-grid", "完整交接成功！已写入并深度核验 " + m.result.project_count + " 个项目至：" + m.result.output_dir));
      }

      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "关闭");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const goB = el("button", "btn-primary", "选择存放位置并导出交接包");
      goB.type = "button";
      goB.disabled = !m.confirmPrivacy || (pv.has_open_unsaved && !m.confirmSavedOnly);
      goB.addEventListener("click", async () => {
        const res = await api().run_handover_for_entries_dialog(
          m.entryIds,
          m.bundleName,
          Boolean(m.confirmPrivacy),
          Boolean(m.confirmSavedOnly)
        );
        if (res && res.ok) {
          m.result = res;
          m.error = "";
          render();
        } else if (res && !res.cancelled) {
          m.error = res.message || "导出交接包失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(goB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "handover_verify_restore") {
      const v = m.verify || {};
      sheet.appendChild(el("h2", "", "交接包完整性验证与换机恢复"));
      sheet.appendChild(el("div", v.ok ? "delta-grid" : "popover-error", v.message || ""));
      if (v.projects && v.projects.length) {
        const list = el("div", "manual-option-list");
        v.projects.forEach((p) => {
          const item = el("div", "manual-option-item");
          const stageCn = p.stage_label || (p.stage === "defense" ? "毕业论文答辩" : "开题答辩");
          item.appendChild(el("div", "manual-option-top", "编号 " + String(p.project_id || "").slice(0, 8) + "… · " + p.cohort + "届 · " + stageCn + " · 第" + p.round + "次"));
          item.appendChild(
            el(
              "div",
              "manual-option-sub",
              "共 " +
                p.rev_count +
                " 版 · 结果批次 " +
                (p.result_batch_count || 0) +
                " 版" +
                (p.has_invalid_history ? " · 含历史遗留不合规版本（恢复后继续受原规则拦截）" : "")
            )
          );
          list.appendChild(item);
        });
        sheet.appendChild(list);
      }
      if (v.warnings && v.warnings.length) {
        const wb = el("div", "soft-warn-box");
        v.warnings.forEach((w) => wb.appendChild(el("div", "", w.message || "")));
        sheet.appendChild(wb);
      }
      if (v.issues && v.issues.length) {
        const ib = el("div", "soft-warn-box");
        v.issues.forEach((is) => ib.appendChild(el("div", "popover-error", "[" + is.code + "] " + is.message)));
        sheet.appendChild(ib);
      }
      if (m.restoreResult && m.restoreResult.ok) {
        sheet.appendChild(el("div", "delta-grid", "已成功恢复 " + m.restoreResult.restored_count + " 个项目到新电脑工作目录：" + m.restoreResult.work_dir));
      }
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "关闭");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      foot.appendChild(cB);
      if (v.ok && !m.restoreResult) {
        const rstGo = el("button", "btn-primary", "选择新工作目录并恢复");
        rstGo.type = "button";
        rstGo.addEventListener("click", async () => {
          const res = await api().execute_restore_handover_dialog(v.bundle_dir);
          if (res && res.ok) {
            m.restoreResult = res;
            m.error = "";
            loadArchiveProjectsList();
            render();
          } else if (res && !res.cancelled) {
            m.error = res.message || "换机恢复失败";
            render();
          }
        });
        foot.appendChild(rstGo);
      }
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    if (m.kind === "rules_only_export") {
      const pv = m.preview || {};
      sheet.appendChild(el("h2", "", "仅交学院分组规则（严格白名单预览）"));
      sheet.appendChild(el("div", "soft-warn-box", pv.notice || "仅包含专业目录与人数差规则，不包含任何师生名单、成绩、备注或路径。"));
      const pre = el("pre", "rules-json-preview", pv.preview_text || "");
      pre.setAttribute("data-testid", "rules-only-preview-text");
      sheet.appendChild(pre);
      if (m.exportedPath) {
        sheet.appendChild(el("div", "delta-grid", "已导出仅规则文件：" + m.exportedPath));
      }
      if (m.error) sheet.appendChild(el("p", "popover-error", m.error));

      const foot = el("div", "modal-footer");
      const cB = el("button", "btn-secondary", "关闭");
      cB.type = "button";
      cB.addEventListener("click", () => {
        ui.modal = null;
        render();
      });
      const expB = el("button", "btn-primary", "导出规则 JSON");
      expB.type = "button";
      expB.addEventListener("click", async () => {
        const res = await api().export_rules_only_dialog(m.entryId, null);
        if (res && res.ok) {
          m.exportedPath = res.output_path;
          m.error = "";
          render();
        } else if (res && !res.cancelled) {
          m.error = res.message || "导出规则失败";
          render();
        }
      });
      foot.appendChild(cB);
      foot.appendChild(expB);
      sheet.appendChild(foot);
      shade.appendChild(sheet);
      return shade;
    }

    shade.appendChild(sheet);
    return shade;
  }

  window.__desktopApp8Debug = Object.assign({}, window.__desktopApp7Debug, {
    openArchivePage: async function () {
      ui.nav = "archive";
      const res = await loadArchiveProjectsList();
      render();
      return res;
    },
    selectArchiveEntries: function (entryIds) {
      ui.archive.selectedEntryIds = new Set(entryIds || []);
      render();
    },
    openHandoverModal: function (entryIds) {
      return openHandoverExportModal(entryIds);
    },
    openRulesOnlyModal: function (entryId) {
      return openRulesOnlyModal(entryId);
    },
    openNewCohortModal: function (sourceEntryId, includeTeachers, includeRooms) {
      openNewProjectModal(false, false, "cohort");
      if (ui.modal && ui.modal.kind === "new") {
        ui.modal.sourceEntryId = sourceEntryId || "";
        ui.modal.includeTeachers = Boolean(includeTeachers);
        ui.modal.includeRooms = Boolean(includeRooms);
        return refreshCohortPlanPreview(ui.modal);
      }
      return null;
    },
    showVerifyRestoreModal: function (verifyObj) {
      ui.modal = { kind: "handover_verify_restore", verify: verifyObj, error: "", restoreResult: null };
      render();
      return true;
    },
  });

  window.addEventListener("pywebviewready", refreshState);
  if (window.pywebview && window.pywebview.api) {
    refreshState();
  } else {
    setTimeout(refreshState, 150);
  }
})();
