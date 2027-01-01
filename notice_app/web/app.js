(() => {
  "use strict";

  const POLL_MS = 3000;
  const WEEKDAYS_LONG = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
  const WEEKDAYS_SHORT = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  const PLATFORMS = { wechat: "微信", qq: "QQ", manual: "手动" };
  const TIME_LABELS = { all: "全部日期", today: "今天", week: "近 7 天" };
  const STATUS_LABELS = {
    all: "全部任务", open: "未完成", review: "待确认", overdue: "已逾期", done: "已完成",
  };
  const RUNTIME_LABELS = {
    starting: "正在启动",
    syncing: "正在同步",
    manual: "等待手动同步",
    waiting_for_sources: "等待选择监听的群",
    error: "同步异常",
    stopped: "同步已停止",
    no_worker: "仅页面模式（未启用同步线程）",
  };

  const state = {
    data: null,
    timeRange: "all",
    statusView: "all",
    connectionError: null,
    loading: true,
    fetching: false,
    signature: "",
    dayKey: "",
    openProofs: new Set(),
    deadlineTaskId: null,
    editTaskId: null,
    filters: { query: "", source: "" },
    selectedTasks: new Set(),
    archiveSelectionScope: null,
    snoozeTaskIds: [],
    snoozeBulk: false,
    bulkBusy: false,
    capacityDate: null,
    historyCache: new Map(),
    openHistories: new Set(),
    historyLoading: new Set(),
    etag: null,
    backups: null,
    backupsLoading: false,
    settingsRendered: "",
    settingsPane: null,
    settingsBusy: false,
    preferenceRevision: 0,
    llmModels: [],
    llmModelsFor: "",
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    syncPill: $("sync-pill"),
    syncText: $("sync-text"),
    syncNow: $("sync-now"),
    banner: $("banner"),
    habitPanel: $("habit-panel"),
    capacityPanel: $("capacity-panel"),
    capacityGrid: $("capacity-grid"),
    capacityAlert: $("capacity-alert"),
    tabs: $("tabs"),
    taskSearch: $("task-search"),
    filterSource: $("filter-source"),
    clearFilters: $("clear-filters"),
    filterSummary: $("filter-summary"),
    taskFilters: $("task-filters"),
    bulkBar: $("bulk-bar"),
    bulkCount: $("bulk-count"),
    bulkSelectAll: $("bulk-select-all"),
    bulkAllDone: $("bulk-select-done-all"),
    bulkClearDone: $("bulk-clear-done"),
    bulkRestoreDone: $("bulk-restore-done"),
    bulkDone: $("bulk-done"),
    bulkSnooze: $("bulk-snooze"),
    bulkDismiss: $("bulk-dismiss"),
    bulkClear: $("bulk-clear"),
    taskList: $("task-list"),
    settingsDialog: $("settings-dialog"),
    settingsContent: $("settings-content"),
    closeSettings: $("close-settings"),
    profileFile: $("profile-file"),
    deadlineDialog: $("deadline-dialog"),
    deadlineForm: $("deadline-form"),
    deadlineInput: $("deadline-input"),
    deadlineTaskId: $("deadline-task-id"),
    deadlineCancel: $("deadline-cancel"),
    openManual: $("open-manual"),
    manualDialog: $("manual-dialog"),
    manualForm: $("manual-form"),
    manualText: $("manual-text"),
    manualMessage: $("manual-message"),
    manualSubmit: $("manual-submit"),
    manualCancel: $("manual-cancel"),
    editDialog: $("edit-dialog"),
    editForm: $("edit-form"),
    editTaskId: $("edit-task-id"),
    editTitle: $("edit-title"),
    editAction: $("edit-action"),
    editSteps: $("edit-steps"),
    editCurrentTime: $("edit-current-time"),
    editNl: $("edit-nl"),
    editMessage: $("edit-message"),
    editSubmit: $("edit-submit"),
    editCancel: $("edit-cancel"),
    openSettings: $("open-settings"),
    toastRegion: $("toast-region"),
  };

  // ── tiny DOM helper: text is always inserted with textContent ─────────────
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") {
        node.className = value;
      } else if (key === "dataset") {
        Object.assign(node.dataset, value);
      } else if (key === "text") {
        node.textContent = String(value);
      } else if (value === true) {
        node.setAttribute(key, "");
      } else {
        node.setAttribute(key, String(value));
      }
    }
    appendChildren(node, children);
    return node;
  }

  function appendChildren(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  // ── dates and time ────────────────────────────────────────────────────────
  function pad2(value) {
    return String(value).padStart(2, "0");
  }

  function validDate(date) {
    return date instanceof Date && !Number.isNaN(date.getTime());
  }

  function startOfDay(date = new Date()) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate(), 0, 0, 0, 0);
  }

  function endOfDay(date = new Date()) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate(), 23, 59, 59, 999);
  }

  function addDays(date, count) {
    const result = new Date(date);
    result.setDate(result.getDate() + count);
    return result;
  }

  function sameDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  }

  function fmtClock(date) {
    return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  }

  function fmtDay(date) {
    return `${date.getMonth() + 1}月${date.getDate()}日`;
  }

  function fmtDayWithWeek(date) {
    return `${fmtDay(date)} ${WEEKDAYS_SHORT[date.getDay()]}`;
  }

  function fmtDateTime(iso) {
    const date = new Date(iso);
    if (!validDate(date)) return iso || "时间未知";
    return `${fmtDayWithWeek(date)} ${fmtClock(date)}`;
  }

  function relativePast(iso) {
    const date = new Date(iso);
    if (!validDate(date)) return "";
    const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
    if (seconds < 60) return "刚刚";
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} 分钟前`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} 小时前`;
    return `${Math.floor(hours / 24)} 天前`;
  }

  function formatDuration(ms) {
    const minutes = Math.max(1, Math.round(ms / 60000));
    if (minutes < 60) return `${minutes} 分钟`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) {
      const rest = minutes % 60;
      return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
    }
    const days = Math.floor(hours / 24);
    const restHours = hours % 24;
    return restHours ? `${days} 天 ${restHours} 小时` : `${days} 天`;
  }

  function countdownFor(timepoint) {
    if (!timepoint || !timepoint.at) return null;
    const due = new Date(timepoint.at);
    if (!validDate(due)) return null;
    const diff = due.getTime() - Date.now();
    if (diff <= 0) return { overdue: true, text: `已逾期 ${formatDuration(-diff)}` };
    if (diff < 60000) return { overdue: false, text: "不到 1 分钟后截止" };
    return { overdue: false, text: `还剩 ${formatDuration(diff)}` };
  }

  function timepointView(timepoint) {
    if (!timepoint) {
      return { dateText: "时间未明确", clockText: "", soft: true, at: null, raw: "" };
    }
    const at = timepoint.at ? new Date(timepoint.at) : null;
    const valid = validDate(at);
    const raw = String(timepoint.raw || "");
    if (!valid) {
      return {
        dateText: raw ? `原文：${raw}` : "时间未明确",
        clockText: "",
        soft: true,
        at: null,
        raw,
      };
    }
    if (timepoint.precision === "date") {
      return {
        dateText: fmtDayWithWeek(at),
        clockText: "当天结束前",
        soft: true,
        at,
        raw,
      };
    }
    return {
      dateText: fmtDayWithWeek(at),
      clockText: fmtClock(at),
      soft: false,
      at,
      raw,
    };
  }

  function primaryTimepoint(task) {
    if (task.prep_for) {
      const planAt = nextPlanAt(task);
      if (planAt) return { at: planAt, raw: "", precision: "datetime" };
      const anchor = recurrenceAnchorMs(task);
      if (anchor !== null && task.recurrence?.independent === true) {
        return { at: new Date(anchor + 86400000 - 1000).toISOString(), raw: "", precision: "date" };
      }
      return null;
    }
    if (task.display_status === "event") {
      return task.event_start && task.event_start.at ? task.event_start : task.deadline;
    }
    return task.deadline && task.deadline.at ? task.deadline : task.event_start;
  }

  function primaryTimestamp(task) {
    const point = primaryTimepoint(task);
    if (!point || !point.at) {
      return task.deadline && task.deadline.at
        ? new Date(task.deadline.at).getTime()
        : task.event_start && task.event_start.at
          ? new Date(task.event_start.at).getTime()
          : Number.POSITIVE_INFINITY;
    }
    const value = new Date(point.at).getTime();
    return Number.isNaN(value) ? Number.POSITIVE_INFINITY : value;
  }

  function handlesTime(task) {
    const iso = task.completed_at || task.dismissed_at || task.updated_at;
    const value = iso ? new Date(iso).getTime() : 0;
    return Number.isNaN(value) ? 0 : value;
  }

  function sortByPrimary(items) {
    return [...items].sort((a, b) => primaryTimestamp(a) - primaryTimestamp(b) || a.title.localeCompare(b.title, "zh-CN"));
  }

  function toLocalInput(iso) {
    const date = iso ? new Date(iso) : new Date(Date.now() + 3600000);
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  }

  function recurrenceAnchorMs(task) {
    const raw = task?.recurrence?.anchor_date;
    if (typeof raw !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(raw)) return null;
    const parsed = Date.parse(raw + "T00:00:00+08:00");
    return Number.isFinite(parsed) ? parsed : null;
  }

  // Series lifecycle is computed server-side (paused/ended, inclusive end
  // date, linked-event cap).  Hidden occurrences stay in state.data.tasks so
  // the series banner can offer "继续/恢复系列" without losing edits or plans.
  function seriesHidden(task) {
    return Boolean(task && task.user_status === "open" && task.series_hidden === true);
  }

  function prepVisibleToday(task, now) {
    if (!task.prep_for || task.display_status !== "must_do") return false;
    const anchor = recurrenceAnchorMs(task);
    if (anchor !== null) return anchor <= endOfDay(now).getTime();
    const rule = task.recurrence;
    if (!rule) return true;
    if (rule.freq === "daily") return true;
    if (rule.freq === "weekly") {
      return ((now.getDay() + 6) % 7 + 1) === Number(rule.weekday);
    }
    if (rule.freq === "monthly") return now.getDate() === Number(rule.day);
    return true;
  }

  // ── buckets ───────────────────────────────────────────────────────────────
  function computeBuckets(tasks) {
    const now = new Date();
    const todayStart = startOfDay(now);
    const todayEnd = endOfDay(now);
    const weekEnd = endOfDay(addDays(now, 6));
    const openVisible = tasks.filter((task) =>
      task.user_status === "open" && !task.snooze_active && !seriesHidden(task));

    const review = sortByPrimary(openVisible.filter((task) => task.display_status === "needs_review"));
    const dueToday = sortByPrimary(
      openVisible.filter((task) => {
        if (task.display_status !== "must_do") return false;
        if (!task.deadline || !task.deadline.at) return false;
        const due = new Date(task.deadline.at);
        return validDate(due) && due.getTime() <= todayEnd.getTime();
      })
    );
    // Preparation has no deadline but is still an open, actionable task.
    // Show it in Today while its recurrence anchor (if any) has arrived.
    const prepToday = openVisible.filter((task) =>
      prepVisibleToday(task, now) && !dueToday.includes(task));
    const mustToday = sortByPrimary([...dueToday, ...prepToday]);
    const todayEvents = sortByPrimary(
      openVisible.filter((task) => {
        if (task.display_status !== "event" || !task.event_start || !task.event_start.at) return false;
        const start = new Date(task.event_start.at);
        return validDate(start) && sameDay(start, now);
      })
    );
    const plannedToday = openVisible.filter(task => nextPlanAt(task) && !task.plan_info?.conflict &&
      ["must_do","event"].includes(task.display_status) && sameDay(new Date(nextPlanAt(task)),now)
      && !mustToday.includes(task) && !todayEvents.includes(task))
      .sort((a,b) => Date.parse(nextPlanAt(a)) - Date.parse(nextPlanAt(b)));
    const week = sortByPrimary(
      openVisible.filter((task) => {
        if (!["must_do", "event"].includes(task.display_status)) return false;
        if (nextPlanAt(task) && !task.plan_info?.conflict && Date.parse(nextPlanAt(task)) >= +todayStart && Date.parse(nextPlanAt(task)) <= +weekEnd) return true;
        if (task.prep_for) {
          const anchor = recurrenceAnchorMs(task);
          return anchor === null || anchor <= weekEnd.getTime();
        }
        if (primaryTimestamp(task) > weekEnd.getTime()) return false;
        // A past event from yesterday is history, not an upcoming schedule.
        // Past-due must_do items remain visible as overdue.
        if (task.display_status === "event" && task.event_start && task.event_start.at) {
          return new Date(task.event_start.at).getTime() >= todayStart.getTime();
        }
        return true;
      })
    );
    const events = sortByPrimary(
      openVisible.filter((task) => {
        if (task.display_status !== "event" || !task.event_start || !task.event_start.at) return false;
        const start = new Date(task.event_start.at);
        return validDate(start) && start.getTime() >= todayStart.getTime();
      })
    );
    const all = sortByPrimary(tasks.filter((task) =>
      task.user_status === "open" && !seriesHidden(task) &&
      !(task.display_status === "event" && primaryTimestamp(task) < todayStart.getTime())));
    const done = tasks
      .filter((task) => task.user_status === "done")
      .sort((a, b) => handlesTime(b) - handlesTime(a));
    const snoozed = tasks.filter((task) =>
      task.user_status === "open" && !seriesHidden(task) && task.snooze_active);
    return { now, review, mustToday, todayEvents, plannedToday, week, all, events, done, snoozed };
  }

  // ── state rendering ───────────────────────────────────────────────────────
  function sourceTotals(data) {
    const coverage = new Map((data.wechat?.coverage||[]).map(row=>[row.id,row]));
    const enabled = data.sources.filter(s=>s.enabled).map(s=>{
      const row=coverage.get(s.id);
      if (row && (row.lag || ["failed","unread"].includes(row.status))) {
        return {...s,status:"error",error_code:row.error_code||s.error_code,error_message:row.reason||"本轮尚未读取"};
      }
      return {...s,...(row?.error_code ? {error_code:row.error_code} : {})};
    });
    const failed = enabled.filter(s=>s.status==="error");
    const gaps = enabled.filter(s=>s.gap_count>0);
    const done = enabled.filter(s=>s.status==="ok");
    const breakdown = ["wechat","qq"].map(platform=>{
      const groups=enabled.filter(s=>s.platform===platform);
      if(!groups.length) return "";
      const complete=groups.filter(s=>s.status==="ok").length;
      const missing=groups.reduce((sum,s)=>sum+(s.gap_count||0),0);
      return (platform==="wechat"?"微信":"QQ")+" "+complete+"/"+groups.length+" 群完成"+
        (missing?"（"+missing+" 条待核对）":"");
    }).filter(Boolean).join("　·　");
    return {enabled,failed,gaps,done,breakdown};
  }

  function isLocationError(code) {
    return ["visual_search_unavailable","visual_title_mismatch","visual_anchor_missing",
      "visual_page_gap","visual_bottom","visual_group_not_found","visual_empty","visual_timeout"].includes(code||"");
  }

  function overallStatus(data) {
    if (state.connectionError) return { cls: "is-danger", text: "无法连接本地服务" };
    if (!data) return { cls: "is-loading", text: "正在连接本地服务…" };
    const runtime = data.runtime || {};
    const enabled = data.sources.filter((source) => source.enabled);
    if (!runtime.worker_running) {
      return runtime.phase === "no_worker"
        ? { cls: "is-muted", text: "仅页面模式 · 同步未启用" }
        : { cls: "is-muted", text: "后台同步未运行" };
    }
    if (runtime.syncing || runtime.phase === "syncing") {
      if (runtime.active_scope==="qq_review") return {cls:"is-working",text:"QQ 补读中…"};
      if (runtime.active_scope==="reanalyze") return {cls:"is-working",text:"等待 AI 分析…"};
      if (runtime.visual_progress?.startsWith("第二轮")) return {cls:"is-working",text:"正在补同步…"};
      if (runtime.visual_progress && /读取结束/.test(runtime.visual_progress)) {
        return { cls:"is-working", text:"微信读取成功 · 等待 AI 分析" };
      }
      return { cls: "is-working", text: runtime.visual_progress ? "正在读取微信…" : "正在同步…" };
    }
    if (!enabled.length) return { cls: "is-muted", text: "未选群" };
    if (runtime.exporter?.available === false && enabled.some(s=>s.platform==="qq")) return { cls: "is-warn", text: "QQ 导出器未就绪" };
    const {failed,gaps,done}=sourceTotals(data);
    if (failed.length) {
      const aiFailed = failed.filter(s => (s.error_code||"").startsWith("ai_"));
      if (aiFailed.length) {
        if (!done.length) return {cls:"is-danger",text:"AI 分析失败 · 查看模型设置"};
        return {cls:"is-warn",text:"AI 分析失败 · 其他 "+done.length+"/"+enabled.length+" 群完成"};
      }
      if (!done.length) return {cls:"is-danger",text:"同步失败"};
      return {cls:"is-warn",text:"部分成功 · "+done.length+"/"+enabled.length+" 群"};
    }
    if (runtime.last_error && !runtime.last_summaries?.some(r=>!r.ok)) {
      return { cls:"is-danger", text:"同步失败" };
    }
    if (gaps.length) return {cls:"is-warn",text:"QQ 有记录待核对"};
    if (enabled.some((source) => source.status === "new")) return { cls: "is-warn", text: "部分群等待同步" };
    if (data.wechat?.coverage?.some(s => ["unread","partial"].includes(s.status))) {
      return { cls:"is-warn", text:"微信有待核对内容" };
    }
    if (data.briefing?.last?.interrupted) return {cls:"is-warn",text:"上轮同步中断"};
    if (data.wechat?.coverage?.some(r => r.analysis_pending)) return {cls:"is-warn",text:"等待 AI 分析"};
    const finishedAt = runtime.last_cycle_finished_at || data.briefing?.last?.finished_at;
    if (finishedAt) {
      return { cls: "is-ok", text: "同步完成 · " + relativePast(finishedAt) };
    }
    return { cls: "is-warn", text: "等待首次同步" };
  }

  function renderSyncPill(data) {
    const info = overallStatus(data);
    els.syncPill.className = `sync-pill ${info.cls}`;
    els.syncText.textContent = info.text;
    els.syncPill.hidden = !data?.sources?.some(s => s.enabled) && info.cls === "is-muted";
    els.syncPill.title = data?.runtime?.visual_progress || info.text;
    if (data) {
      const runtime = data.runtime || {};
      els.syncNow.disabled = !runtime.worker_running;
      els.syncNow.title = runtime.worker_running
        ? "手动同步已启用的 QQ 群和微信群"
        : runtime.phase === "no_worker"
          ? "当前以 --no-worker 只开了页面，后台同步线程未启用。请双击 Start-Daybook.cmd 或运行 python -m notice_app daemon 重启。"
          : "后台同步线程未运行，无法请求同步。请用默认 daemon 模式启动。";
    }
  }

  function renderRunBanner(data) {
    const banner = $("run-banner");
    if (!banner) return;
    const runtime = data?.runtime || {};
    const syncing = Boolean(data && (runtime.syncing || runtime.phase === "syncing"));
    banner.hidden = !syncing;
    if (!syncing) return;
    const progress = (runtime.visual_progress || "").trim();
    const wechat = Boolean(data.wechat?.syncing) || /微信|轮|读取|OCR/.test(progress);
    let title = "正在同步消息…";
    if (/读取结束|模型整理/.test(progress)) title = "微信读取完成，正在整理…";
    else if (wechat) title = "正在读取微信群…";
    $("run-banner-title").textContent = title;
    $("run-banner-text").textContent = progress || "后台已开始本轮同步，正在准备下一步…";
    const started = runtime.last_cycle_started_at ? new Date(runtime.last_cycle_started_at) : null;
    const clock = started && !Number.isNaN(started.getTime())
      ? started.toLocaleTimeString("zh-CN", { hour12: false }) : "";
    $("run-banner-since").textContent = wechat
      ? `本轮开始于 ${clock || "刚刚"} · 读取时请暂时不要操作鼠标键盘`
      : `本轮开始于 ${clock || "刚刚"}`;
    const stop = $("run-banner-stop");
    stop.hidden = !wechat;
    stop.disabled = Boolean(runtime.visual_stop_requested);
    stop.textContent = runtime.visual_stop_requested ? "正在停止…" : "停止当前读取";
  }

  function makeSettingsActionButton(label) {
    const button = el("button", { class: "banner__action", type: "button" }, label);
    button.addEventListener("click", () => openSettings(label === "前往模型设置" ? "model" : "sync"));
    return button;
  }

  const wxDialog = $("wechat-dialog");
  const wxSearch = $("wechat-search");
  const wxAdd = $("wechat-add");
  const wxStop = $("wechat-stop");
  const wxMessage = $("wechat-message");
  const wxList = $("wechat-selected");
  let wxBusy = false;

  function visualSources(data = state.data) {
    return (data?.sources || []).filter((source) => source.visual);
  }

  function renderCoverage(w) {
    const panel = $("coverage");
    if (!panel) return;
    const rows = w.coverage || [];
    panel.hidden = !rows.length;
    const failed = rows.filter(r => ["failed", "unread"].includes(r.status) || r.lag).length;
    const partial = rows.filter(r => r.status === "partial" && !r.lag).length;
    const ok = rows.filter(r => r.status === "ok").length;
    const busy = w.syncing;
    $("coverage-summary").textContent = "微信同步完整度 · " +
      (busy ? "正在读取或分析…" : "正常 " + ok + " / " + rows.length +
       "　需核对 " + partial + "　待补读 " + failed + (rows.length - failed - partial - ok ? "　另有群暂无记录" : ""));
    for (const b of panel.querySelectorAll("button[data-scope]")) {
      b.disabled = busy || (b.dataset.scope === "failed" && !failed) || (b.dataset.scope === "suspect" && !partial);
    }
    const root = $("coverage-rows");
    root.replaceChildren();
    const labels = { ok: "正常", unread: busy ? "等待完成" : "本轮未读完", failed: "失败", partial: "部分识别", unknown: "暂无记录" };
    const anchorGrades = { full: "完整锚点", short_tail: "唯一前缀", suffix: "后缀候选", single: "单行候选", first: "首次读取", none: "未确认" };
    for (const r of rows) {
      const tips = [r.failures ? "连续失败 " + r.failures + " 次" : "", r.reason, r.analysis_pending ? "微信读取成功，已缓存，等待 AI 分析" : "", r.missing ? r.missing + " 行缺少时间" : "",
        r.clues.length ? r.clues.length + " 条线索" : "",
        r.rechecked_segments != null ? "复查匹配 " + r.rechecked_segments + " 段" : ""].filter(Boolean);
      if (r.receipt && r.status !== "failed") {
        const q = r.receipt;
        tips.push("读 " + q.pages + " 屏 · 抓 " + q.captured + " 条 · 锚点 " + (anchorGrades[q.anchor_grade] || q.anchor_grade) +
          (q.anchor_ambiguous ? "（重复命中）" : "") + (q.merge_pages ? " · 文本拼接 " + q.merge_pages + " 页" : "") +
          " · " + (q.confidence === "high" ? "结构通过" : "需核对"));
      }
      const item = el("div", { class: "coverage-row" },
        el("div", {}, el("strong", {}, r.name), el("div", {class:"muted"}, [r.attempt && "尝试 " + fmtDateTime(r.attempt), r.captured_at && "采集 " + fmtDateTime(r.captured_at), r.last_success_at && "分析 " + fmtDateTime(r.last_success_at), r.message_at && "最新识别 " + fmtDateTime(r.message_at)].filter(Boolean).join(" · "))),
        el("strong", {class: "coverage-" + r.status}, (r.error_code||"").startsWith("ai_") ? "AI 分析失败" : labels[r.status]),
        el("span", {}, tips.join(" · ") || (r.status === "ok" ? "未发现明显缺口" : "下一轮读取后更新")));
      const actions = el("div", {class:"coverage-group-actions"});
      if (!r.analysis_pending) {
        actions.append(el("button", {type:"button", class:"btn btn-outline btn-compact", disabled:busy,
          dataset:{currentGroup:r.id, groupName:r.name}}, "读取当前群"));
      }
      if (isLocationError(r.error_code)) actions.append(el("button", {type:"button",class:"btn btn-outline btn-compact", disabled:busy,dataset:{resetGroup:r.id}}, "重置定位"));
      if (actions.childElementCount) item.append(actions);
      if (r.gap_token) item.append(el("div", {class:"coverage-clue"},
        el("span", {}, "已回群检查缺失的时间或翻页范围？单条线索仍会保留。"),
        el("button", {type:"button",class:"btn btn-outline btn-compact",disabled:busy,
          dataset:{ackClue:r.gap_token, sourceId:r.id}}, "已核对范围")));
      for (const clue of r.clues) {
        item.append(el("div", {class:"coverage-clue"}, el("span", {}, clue.kind + (clue.matched ? " · 已匹配带时间的段落" : clue.matched === false ? " · 复查未匹配" : "") + " · " + clue.text),
          el("button", {type:"button", class:"btn btn-outline btn-compact", disabled:busy,
            dataset:{ackClue:clue.id, sourceId:r.id}}, "已核对")));
      }
      root.append(item);
    }
  }

  async function readCurrentGroup(id, name) {
    if (needsModel(state.data)) { setupModel(); return; }
    if (!window.confirm(`请先在微信主窗口打开「${name}」，关闭搜索框并核对群名和成员。读取可能改变已读状态，继续吗？`)) return;
    await postJson("/api/sync", {scope:"current", source_id:Number(id)});
    showToast("正在核验当前群，请暂勿操作键鼠");
    setTimeout(refreshState, 800);
  }

  $("coverage")?.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    button.disabled = true;
    try {
      if (button.dataset.currentGroup) {
        await readCurrentGroup(button.dataset.currentGroup, button.dataset.groupName);
      } else if (button.dataset.resetGroup) {
        if (!window.confirm("将隔离该群的旧定位和未提交检查点，保留已入库消息、任务和线索。下次同步从近期历史重新读取，可能无法覆盖更早记录。继续吗？")) return;
        await postJson("/api/wechat/group/reset",{id:Number(button.dataset.resetGroup)});
        showToast("已重置。可点击仅补读失败的群重新读取");
      } else if (button.dataset.scope) {
        await postJson("/api/sync", {scope:button.dataset.scope});
        showToast("已请求微信读取，请暂勿操作键鼠");
      } else {
        await postJson("/api/visual/ack", {source_id:Number(button.dataset.sourceId), clue_id:button.dataset.ackClue});
        showToast("已核对这条线索");
      }
      await refreshState();
      setTimeout(refreshState, 800);
    } catch (e) {
      showToast(e.message, {error:true});
    } finally {
      if (state.data?.wechat) renderCoverage(state.data.wechat);
    }
  });

  function renderWechat(data) {
    const bar = $("wechat-bar");
    bar.hidden = !data?.wechat;
    if (bar.hidden) return;
    const w = data.wechat;
    renderCoverage(w);
    let summary = "微信 · 尚未添加监听群";
    let detail = "在「群聊监听」里添加要监听的群名；读取时会打开微信并逐屏 OCR。";
    let ready = false;
    if (w.total) {
      summary = `微信 · 已启用 ${w.enabled} / ${w.total} 个群`;
      const gaps = (w.coverage || []).filter(r => r.status !== "ok").length;
      ready = w.enabled > 0 && !w.errors && !gaps;
      if (w.syncing) detail = data.runtime?.visual_progress || "正在读取微信，请暂勿操作鼠标键盘；可在「群聊监听」停止当前读取。";
      else if (w.errors) detail = `${w.errors} 个群需要处理，请展开「微信同步完整度」查看原因。`;
      else if (gaps) detail = gaps + " 个群有未读或待核对内容，请展开完整度查看。";
      else if (w.last_success_at) detail = `上次成功 ${fmtDateTime(w.last_success_at)} · 只读窗口 OCR`;
      else detail = w.enabled ? "尚未读取；点「立即同步」开始，或等下次登录自动一轮。" : "已全部暂停；恢复后才能读取。";
    }
    bar.classList.toggle("is-ready", ready);
    $("wechat-summary").textContent = summary;
    $("wechat-detail").textContent = detail;
    if (wxDialog.open && !wxBusy) drawWechat();
  }

  function setWechatBusy(busy) {
    wxBusy = busy;
    if (wxAdd) wxAdd.disabled = busy;
    if (wxSearch) wxSearch.disabled = busy;
    if (wxStop) {
      wxStop.disabled = busy || !state.data?.wechat?.syncing;
      wxStop.textContent = state.data?.wechat?.stop_requested ? "正在停止…" : "停止当前读取";
    }
    if (wxList) {
      for (const button of wxList.querySelectorAll("button")) {
        button.disabled = busy || (button.classList.contains("group-read") && Boolean(state.data?.runtime?.syncing));
      }
    }
  }

  let isQQ = false;
  function selectPlatform(qq) {
    if (wxBusy) return;
    isQQ = qq;
    for (const id of ["groups-wx","groups-qq"]) {
      const active = (id === "groups-qq") === qq;
      $(id).className = active ? "btn btn-primary" : "btn btn-outline";
      $(id).setAttribute("aria-pressed",String(active));
    }
    $("qq-fields").hidden = $("qq-note").hidden = !qq;
    $("group-health").hidden = qq;
    $("wx-note").hidden = wxStop.hidden = qq;
    $("group-label").textContent = qq ? "QQ 群名称" : "微信群全名（不含人数）";
    wxSearch.placeholder = qq ? "例如：课程交流群" : "例如：示例通知群";
    wxSearch.value = "";
    drawWechat();
  }
  $("groups-wx").onclick = () => selectPlatform(false);
  $("groups-qq").onclick = () => selectPlatform(true);
  function drawWechat() {
    const data = state.data;
    if (!data || !wxList) return;
    const w = data.wechat || {};
    const visual = isQQ ? data.sources.filter(s => s.platform === "qq" && s.conversation_type === "group") : visualSources(data);
    const enabled = visual.filter((source) => source.enabled).length;
    wxStop.hidden = isQQ || !w.syncing;
    wxMessage.textContent = !isQQ && w.syncing ? "微信读取中，请暂时不要操作键鼠。"
      : visual.length ? "已启用 " + enabled + " 个群" + (enabled < visual.length ? "，已暂停 " + (visual.length - enabled) + " 个" : "") : "";
    wxList.replaceChildren();
    for (const source of visual) {
      const main = el("div", { class: "wechat-row__main" });
      main.append(el("strong", {}, source.conversation_name));
      const meta = [
        source.enabled ? "已启用" : "已暂停",
        isQQ ? source.group_number : "", source.status_label,
        source.last_success_at ? `上次成功 ${fmtDateTime(source.last_success_at)}` : "",
      ].filter(Boolean).join(" · ");
      main.append(el("span", {}, meta));
      const entry = !isQQ && w.coverage?.find(row => String(row.id) === String(source.id));
      if (source.enabled && !isQQ && !entry?.analysis_pending &&
          ["visual_group_not_found", "visual_title_mismatch", "visual_interrupted"].includes(source.error_code)) {
        const retry = localButton("读取当前群", () => readCurrentGroup(source.id, source.conversation_name));
        retry.classList.add("group-read");
        main.append(el("span", {class:"wechat-row__error"},
          source.error_message?.includes("省略号") ? "微信只显示了部分群名，请手动打开此群。" :
          source.error_code === "visual_interrupted" ? "读取中断，可手动打开此群重试。" : "未能核实群名，请手动打开此群。"), retry);
      } else if (source.error_message) main.append(el("span", { class: "wechat-row__error" }, source.error_message));
      const toggle = el("button", { type: "button", class: "btn btn-quiet btn-compact" }, source.enabled ? "暂停" : "启用");
      toggle.disabled = wxBusy;
      toggle.addEventListener("click", () => changeWechatGroup({ action: "toggle", id: source.id, enabled: !source.enabled }));
      const rename = el("button", { type: "button", class: "btn btn-quiet btn-compact" }, "改名");
      rename.disabled = wxBusy;
      rename.addEventListener("click", () => {
        const value = window.prompt(isQQ ? "修改 QQ 群显示名称" : "修改微信群全名（不含人数）。只改名单，不会立即读取。", source.conversation_name);
        if (value === null || value.trim() === "" || value.trim() === source.conversation_name) return;
        changeWechatGroup({ action: "rename", id: source.id, name: value.trim() });
      });
      const del = el("button", {type:"button", class:"btn btn-quiet btn-compact"}, "删除");
      del.onclick = () => {
        if (window.confirm("从同步名单删除「" + source.conversation_name + "」？不会退出群聊，已有任务、日程和历史记录将保留。"))
          changeWechatGroup({action:"delete", id:source.id});
      };
      wxList.append(el("div", { class: "wechat-row" }, main, toggle, rename, del));
    }
    setWechatBusy(wxBusy);
  }

  async function changeWechatGroup(payload) {
    if (wxBusy) return;
    wxBusy = true;
    setWechatBusy(true);
    try {
      await postJson((isQQ ? "/api/qq/group/" : "/api/wechat/group/") + payload.action, payload);
      await refreshState();
      drawWechat();
      if (payload.action === "delete") showToast("已从同步名单删除");
      else if (payload.action === "toggle") {
        showToast(payload.enabled ? "已启用；下一次同步时读取" : "已暂停；不会在下一轮读取");
      } else if (payload.action === "rename") {
        showToast(isQQ ? "QQ 群显示名称已更新" : "群名已更新；OCR 进度会重新开始");
      }
    } catch (error) {
      wxMessage.textContent = error.message;
    } finally {
      wxBusy = false;
      setWechatBusy(false);
    }
  }

  async function addWechatGroup() {
    if (wxBusy) return;
    const name = wxSearch.value.trim();
    if (!name) {
      wxMessage.textContent = isQQ ? "请输入 QQ 群名称" : "请输入单行微信群全名，不含末尾人数。";
      wxSearch.focus();
      return;
    }
    wxBusy = true;
    setWechatBusy(true);
    try {
      if (isQQ) {
        await postJson("/api/qq/group/add", {name,account:$("qq-account").value.trim(),room:$("qq-room").value.trim()});
        $("qq-room").value = "";
      } else await postJson("/api/wechat/group/add", { name });
      wxSearch.value = "";
      await refreshState();
      drawWechat();
      showToast("已添加，点「完成」后可立即同步");
    } catch (error) {
      wxMessage.textContent = error.message;
    } finally {
      wxBusy = false;
      setWechatBusy(false);
    }
  }

  async function stopWechatRead() {
    if (wxBusy) return;
    wxBusy = true;
    setWechatBusy(true);
    try {
      const result = await postJson("/api/visual/stop", {});
      showToast(result.stopping ? "已请求停止微信读取；会在当前安全点停下" : "当前没有正在进行的微信读取");
      await refreshState();
      drawWechat();
    } catch (error) {
      wxMessage.textContent = error.message;
    } finally {
      wxBusy = false;
      setWechatBusy(false);
    }
  }

  function openWechatDialog() {
    wxSearch.value = "";
    $("group-setup").hidden = !needsModel(state.data);
    selectPlatform(false);
    wxDialog.showModal();
  }
  $("group-api").onclick = () => { wxDialog.close(); setupModel(); };
  $("group-done").onclick = () => wxDialog.close();
  $("open-wechat-top").addEventListener("click", openWechatDialog);
  $("close-wechat").addEventListener("click", () => wxDialog.close());
  wxAdd.addEventListener("click", addWechatGroup);
  wxSearch.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      addWechatGroup();
    }
  });
  wxStop.addEventListener("click", stopWechatRead);
  $("run-banner-stop").addEventListener("click", stopWechatRead);

  function needsModel(data) {
    const cfg = data?.settings;
    if (!cfg) return false;
    const active = cfg.provider_profiles?.find(p => p.active);
    return (active?.api_key_configured ?? cfg.api_key_configured) === false;
  }
  function setupModel() {
    openProviderEditor(state.data?.settings?.provider_profiles?.find(p => p.active)?.id);
  }
  let dismissedStep = 0;
  function renderGuide(data) {
    const guide = $("setup-guide");
    const sources = data?.sources?.filter(s => s.enabled) || [];
    const stage = !data || data.runtime?.syncing || state.connectionError ? 0
      : needsModel(data) ? 1 : !sources.length ? 2
      : sources.every(s => s.status === "new") && data.runtime?.worker_running ? 3 : 0;
    guide.dataset.step = stage;
    guide.hidden = !stage || stage === dismissedStep;
    if (guide.hidden) return;
    const [title, hint, action, next] = [
      null,
      ["让群消息变成待办", "先连接模型，再选择微信群或 QQ 群。", "配置模型 API", setupModel],
      ["选择要同步的群", "只读取你启用的群，添加后不会立即读取。", "设置群聊监听", openWechatDialog],
      ["开始第一次同步", "请先登录对应客户端。同步微信时请暂停操作键鼠。", "立即同步", () => els.syncNow.click()]
    ][stage];
    $("setup-title").textContent = stage + " / 3　" + title;
    $("setup-hint").textContent = hint;
    $("setup-next").textContent = action;
    $("setup-next").onclick = next;
    $("setup-later").onclick = () => { dismissedStep = stage; guide.hidden = true; };
  }

  function renderBanner(data) {
    renderGuide(data);
    els.banner.replaceChildren();
    els.banner.className = "banner";
    if (state.connectionError) {
      els.banner.hidden = false;
      els.banner.classList.add("banner--danger");
      appendChildren(els.banner, [
        el("strong", {}, "无法连接本地服务。"),
        " 请确认通知助手后台仍在运行，然后刷新页面。",
      ]);
      return;
    }
    if (!data) {
      els.banner.hidden = true;
      return;
    }
    const runtime = data.runtime || {};
    const enabled = data.sources.filter((source) => source.enabled);
    const messages = [];
    if (runtime.qq_logon_warning) messages.push({ level: "warn", text: runtime.qq_logon_warning });
    const {failed,gaps,done,breakdown}=sourceTotals(data);
    if (!runtime.syncing && gaps.length) {
      const count=gaps.reduce((n,s)=>n+s.gap_count,0);
      messages.push({level:"warn",text:"QQ「"+gaps[0].conversation_name+"」"+
        (gaps.length>1?"等 "+gaps.length+" 个群":"")+"有 "+count+" 条记录无法解码，正常消息可继续同步。请在设置中查看时间并到原群核对。"});
    }
    if (!runtime.worker_running) {
      messages.push({
        level: "warn",
        text: runtime.phase === "no_worker"
          ? "当前以 --no-worker 只开了页面，后台同步线程未启用。请关闭窗口，双击 Start-Daybook.cmd（或运行 python -m notice_app daemon）重新启动后再同步。"
          : "后台同步线程没有运行；当前页面只能查看已有事务，不会自动读取新消息。",
      });
    }
    if (runtime.exporter?.available === false && enabled.some(s=>s.platform==="qq")) {
      messages.push({ level: "warn", text: "QQ 导出器未就绪，暂时无法读取 QQ 消息。" });
    }
    if (!runtime.syncing && failed.length) {
      const first=failed[0];
      messages.push({level:done.length?"warn":"danger",text:breakdown+"。"+
        first.platform_label+"「"+first.conversation_name+"」"+(failed.length>1?"等 "+failed.length+" 个群":"")+
        "未完成，"+(first.error_message||first.error_code||"请查看同步错误日志")});
    } else if (runtime.last_error && !runtime.last_summaries?.some(r=>!r.ok)) {
      messages.push({level:"danger",text:runtime.last_error});
    }
    if (data.unresolved_media && data.unresolved_media.recent_7d > 0) {
      messages.push({
        level: "warn",
        text: `最近 7 天有 ${data.unresolved_media.recent_7d} 条图片/语音等媒体消息无法识别，其中可能包含通知，请回原群查看。`,
      });
    }
    if (!runtime.syncing && failed.some(s => (s.error_code||"").startsWith("ai_"))) {
      els.banner.append(" ", makeSettingsActionButton("前往模型设置"));
      els.banner.append(" ", localButton("重新分析", async()=>{
        await postJson("/api/sync",{scope:"reanalyze"});
        showToast("已请求重新分析已缓存的微信消息，不会重新读取微信");
        await refreshState();
      }));
    }
    if (!messages.length) {
      els.banner.hidden = true;
      return;
    }
    const strongest = messages.some((message) => message.level === "danger") ? "danger" : messages[0].level;
    els.banner.hidden = false;
    els.banner.classList.add(`banner--${strongest}`);
    const summary = messages.map(message => message.text).join(" ");
    els.banner.prepend(el("span",{class:"banner-text",title:summary},summary));
    if (!runtime.syncing && enabled.some(s=>s.platform==="qq" && (s.gap_count || s.status==="error"))) {
      els.banner.append(" ",localButton("仅补读异常 QQ 群",async()=>{
        await postJson("/api/sync",{scope:"qq_review"});
        showToast("已请求补读异常 QQ 群，不会操作微信");
        await refreshState();
      }));
    }
    els.banner.append(" ", makeSettingsActionButton("查看设置"));
  }

  function renderHabitSuggestions(suggestions) {
    const list = Array.isArray(suggestions) ? suggestions : [];
    els.habitPanel.replaceChildren();
    els.habitPanel.hidden = !list.length;
    if (!list.length) return;
    els.habitPanel.append(el("div", { class: "habit-head" },
      el("span", { class: "kicker" }, "习惯探测器"),
      el("span", { class: "muted" }, "从你两次手动记录里发现的重复规律，只在你同意后生效")));
    for (const suggestion of list) {
      const row = el("div", { class: "habit-suggestion" });
      row.append(el("p", { class: "habit-suggestion__text" }, suggestion.message));
      const actions = el("div", { class: "habit-suggestion__actions" });
      actions.append(el("button", {
        class: "btn btn-primary btn-compact", type: "button",
        dataset: { habitAction: "accept", taskId: suggestion.task_id },
      }, "设为重复"));
      actions.append(el("button", {
        class: "btn btn-quiet btn-compact", type: "button",
        dataset: { habitAction: "dismiss", habitKey: suggestion.key },
      }, "先不用"));
      row.append(actions);
      els.habitPanel.append(row);
    }
  }

  // Minute reading of a capacity day (coarse estimate from the API).  Missing
  // fields degrade to zero so an older cached state never breaks rendering.
  function capacityMinutes(day) {
    const n = (value) => {
      const number = Number(value);
      return Number.isFinite(number) ? Math.max(0, Math.round(number)) : 0;
    };
    const budget = n(day?.budget_minutes ?? 480);
    const fixed = n(day?.fixed_minutes);
    const scheduled = n(day?.scheduled_minutes);
    const pending = n(day?.pending_minutes);
    const used = day?.used_minutes !== undefined ? n(day.used_minutes) : fixed + scheduled + pending;
    const remaining = day?.remaining_minutes !== undefined
      ? n(day.remaining_minutes) : Math.max(0, budget - used);
    const over = day?.over_minutes !== undefined ? n(day.over_minutes) : Math.max(0, used - budget);
    const unknown = n(day?.unknown_duration_count);
    return {
      hasModel: day?.budget_minutes !== undefined,
      budget, fixed, scheduled, pending, used, remaining, over,
      fixedUnknown: n(day?.fixed_unknown_count),
      scheduledUnknown: n(day?.scheduled_unknown_count),
      pendingUnknown: n(day?.pending_unknown_count),
      deadlineUnknown: n(day?.deadline_unknown_count),
      unknown,
      upperBound: Boolean(day?.remaining_is_upper_bound) || unknown > 0,
    };
  }

  function capacityIsDailyPrep(item) {
    const rule = item?.recurrence || {};
    return rule.independent === true || rule.freq === "daily";
  }

  function capacityBits(day) {
    const bits = [];
    const dailyPrep = day.daily_prep_count !== undefined
      ? Number(day.daily_prep_count) || 0 : (Number(day.prep_count) || 0);
    const otherPrep = Math.max(0, (Number(day.prep_count) || 0) - dailyPrep);
    if (dailyPrep) bits.push(dailyPrep + " 项每日准备");
    if (otherPrep) bits.push(otherPrep + " 项提前准备");
    if (day.plan_count) bits.push(day.plan_count + " 项准备");
    if (day.official_count) bits.push(day.official_count + " 个截止");
    if (day.event_count) bits.push(`${day.event_count} 个日程`);
    const m = capacityMinutes(day);
    if (m.hasModel) {
      if (m.fixed) bits.push(`固定占用 ${m.fixed} 分钟`);
      if (m.scheduled) bits.push(`已安排工作 ${m.scheduled} 分钟`);
      if (m.pending) bits.push(`待安排估时 ${m.pending} 分钟`);
      if (m.unknown) bits.push(`时长未知 ${m.unknown} 项`);
      if (m.over) bits.push(`超出 ${m.over} 分钟`);
    }
    return bits.length ? bits.join(" · ") : "空闲";
  }

  function capacityHeadlineBits(day) {
    const bits = capacityBits(day);
    const m = capacityMinutes(day);
    if (!m.hasModel || bits === "空闲" || m.over) return bits;
    return `${bits} · 剩余可用 ${m.upperBound ? "最多 " : ""}${m.remaining} 分钟`;
  }

  function capacityKindLabel(kind, item) {
    if (kind === "deadline") return "截止";
    if (kind === "plan") return "个人计划";
    if (kind === "prep") return capacityIsDailyPrep(item) ? "每日准备" : "提前准备";
    return "日程";
  }

  function capacityMinuteSummary(day) {
    const m = capacityMinutes(day);
    if (!m.hasModel) return null;
    const wrap = el("div", {
      class: "capacity-minutes",
      role: "group",
      "aria-label": "当天容量（按分钟粗估）",
      dataset: { capacityMinuteSummary: "1" },
    });
    const cell = (key, label, value, note) => {
      const box = el("span", {
        class: "capacity-minutes__cell",
        dataset: { minuteKind: key },
      });
      box.append(el("span", { class: "capacity-minutes__label" }, label + "："));
      box.append(el("strong", { class: "capacity-minutes__value" }, value));
      if (note) box.append(el("span", { class: "capacity-minutes__note" }, "（" + note + "）"));
      wrap.append(box);
    };
    cell("fixed", "固定占用", `${m.fixed} 分钟`,
      m.fixedUnknown ? `${m.fixedUnknown} 项日程时长未知` : "");
    cell("scheduled", "已安排工作", `${m.scheduled} 分钟`,
      m.scheduledUnknown ? `${m.scheduledUnknown} 项时长未知` : "");
    cell("pending", "待安排估时", `${m.pending} 分钟`,
      m.pendingUnknown ? `${m.pendingUnknown} 项时长未知` : "");
    cell("remaining", "剩余可用",
      m.over ? `已超出 ${m.over} 分钟` : `${m.remaining} 分钟`,
      m.unknown ? `${m.unknown} 项时长未知，未扣` : (m.over ? "" : (m.upperBound ? "最多" : "")));
    const unknownParts = [];
    if (m.fixedUnknown) unknownParts.push(`固定日程 ${m.fixedUnknown} 项`);
    if (m.deadlineUnknown) unknownParts.push(`截止事项 ${m.deadlineUnknown} 项`);
    if (m.scheduledUnknown) unknownParts.push(`已安排计划 ${m.scheduledUnknown} 项`);
    if (m.pendingUnknown) unknownParts.push(`待安排准备 ${m.pendingUnknown} 项`);
    const notes = [
      `分钟为粗估：按每日 ${m.budget} 分钟参考预算（约 ${Number((m.budget / 60).toFixed(1))} 小时）计算，不是已确认的空闲时段。`,
      "没有时长的固定日程/截止事项只标“时长未知”，不编造分钟。",
    ];
    if (unknownParts.length) notes.push(`当天时长未知：${unknownParts.join("、")}。`);
    wrap.append(el("p", {
      class: "capacity-detail__hint capacity-minutes__foot",
      dataset: { capacityMinuteNote: "1" },
    }, notes.join("")));
    return wrap;
  }

  function renderCapacityDetail(day) {
    const detail = el("div", { class: "capacity-detail__inner" });
    const head = el("div", { class: "capacity-detail__head" });
    const heading = el("div", { class: "capacity-detail__heading" });
    heading.append(
      el("strong", { class: "capacity-detail__title" },
        `${day.weekday_label} ${day.date.slice(5).replace("-", "/")} · ${day.weather}`),
      el("span", { class: "capacity-detail__counts" }, capacityBits(day)),
    );
    const close = el("button", {
      type: "button", class: "btn btn-quiet btn-compact", dataset: { capacityClose: "1" },
      "aria-label": "收起当天详情",
    }, "收起详情");
    head.append(heading, close);
    detail.append(head);
    if (day.advice) detail.append(el("p", { class: "capacity-detail__advice" }, day.advice));
    const minutes = capacityMinuteSummary(day);
    if (minutes) detail.append(minutes);
    if (plannerEnabled()) detail.append(el("p", { class: "capacity-detail__hint" },
      "可直接给当天事项安排个人计划；设置后可到任务排程查看并按当天推进。"));
    if (!day.items.length) {
      detail.append(el("p", { class: "capacity-detail__empty" }, "这一天目前没有安排。"));
      return detail;
    }
    const list = el("div", { class: "capacity-detail__items" });
    for (const item of day.items) {
      const task = findTask(item.id);
      const row = el("div", { class: "capacity-detail__item" });
      const main = el("div", { class: "capacity-detail__main" });
      const kinds = [...new Set((item.kinds || []).map((kind) => capacityKindLabel(kind, item)))];
      main.append(el("strong", { class: "capacity-detail__name" }, item.title));
      const when = [];
      if ((item.kinds || []).includes("plan") && item.plan?.at) when.push(fmtDateTime(item.plan.at));
      if ((item.kinds || []).includes("deadline") && item.deadline?.at) when.push(fmtDateTime(item.deadline.at));
      if ((item.kinds || []).includes("event") && item.event_start?.at) when.push(fmtDateTime(item.event_start.at));
      const minuteBits = [];
      if (Number(item.minutes) > 0) {
        const minuteLabel = item.minutes_kind === "pending" ? "待安排估时"
          : item.minutes_kind === "fixed" ? "固定占用" : "已安排工作";
        minuteBits.push(`${minuteLabel} ${Number(item.minutes)} 分钟`);
      }
      if (item.duration_unknown) minuteBits.push("时长未知");
      main.append(el("span", { class: "capacity-detail__meta" },
        [kinds.join(" + "), ...minuteBits, ...when].filter(Boolean).join(" · ")));
      row.append(main);
      const actions = el("div", { class: "capacity-detail__actions" });
      if (task && task.user_status === "open" && (plannerEnabled() || task.plan?.at)) {
        const planLabel = task.plan?.at ? "调整个人计划" : "安排个人计划";
        actions.append(el("button", {
          type: "button", class: "btn btn-primary btn-compact",
          dataset: { capacityPlan: task.id },
          "aria-label": `${planLabel} · ${item.title}`,
        }, planLabel));
      }
      if (task) {
        actions.append(el("button", {
          type: "button", class: "btn btn-outline btn-compact",
          dataset: { capacityTask: task.id },
          "aria-label": `查看任务 · ${item.title}`,
        }, "查看任务"));
      }
      row.append(actions);
      list.append(row);
    }
    detail.append(list);
    return detail;
  }

  function opIcon(name) {
    const ns="http://www.w3.org/2000/svg";
    const svg=document.createElementNS(ns,"svg"), use=document.createElementNS(ns,"use");
    svg.setAttribute("class","op-icon");
    svg.setAttribute("aria-hidden","true");
    use.setAttribute("href","#i-"+name);
    svg.append(use);
    return svg;
  }

  function capacityWeather(day) {
    const label=el("span",{class:"load-weather"},opIcon(Math.min(3,Number(day.level)||0)),day.weather);
    label.title=capacityHeadlineBits(day);
    return label;
  }

  function capacityLoad(day) {
    const m=capacityMinutes(day);
    if(!m.hasModel)return capacityBits(day);
    const hours=Math.floor(m.used/60), mins=m.used%60;
    const used=(hours?hours+"h":"")+(mins?mins+"m":"");
    return [used || (m.unknown?"待估时":"空闲"),m.unknown&&used?"含待估":"",m.over?"超量":""].filter(Boolean).join(" · ");
  }

  // Read the same task buckets as the list. In particular, preparation does
  // not inherit the time of a later event, and date-only work has no hour.
  function homeAgenda(buckets,now) {
    const planned=new Set(buckets.plannedToday), events=new Set(buckets.todayEvents);
    return [...buckets.mustToday,...planned,...events].map(task=>{
      const plan=planned.has(task),event=events.has(task);
      const point=plan ? {at:nextPlanAt(task)} : event ? task.event_start : task.deadline;
      const when=point?.at && new Date(point.at);
      const timed=when && validDate(when) && point.precision!=="date" && String(point.at).includes(":");
      const overdue=when && validDate(when) && !event && !plan && when<(timed ? now : startOfDay(now));
      const time=overdue?"已逾期":timed && sameDay(when,now)?fmtClock(when)
        :plan?"计划":task.prep_for?"准备":event?"全天":"截止";
      return {id:task.id,title:task.title,time,category:categoryName(task.category),
        location:plannerLocation(task.id),starred:!!task.starred,
        rank:overdue?0:timed?+when:Infinity};
    }).sort((a,b)=>a.rank-b.rank);
  }

  function homeDays(data) {
    const days=data.capacity||[];
    if (!days.length) return [];
    const future=data.capacity_forecast?.length?data.capacity_forecast:days.slice(1);
    return [days[0],...future].slice(0,8).map(day=>({
      date:day.date,weekday:day.weekday_label,minutes:capacityMinutes(day).used,
      weather:day.weather,level:Number(day.level)||0,load:capacityLoad(day)
    }));
  }

  const noticeDialog = $("day-notices");
  let currentNotice = "briefing";
  function selectNotice(panel) {
    currentNotice = panel;
    for (const button of noticeDialog.querySelectorAll("[data-notice-panel]")) {
      const id = button.dataset.noticePanel;
      button.setAttribute("aria-pressed", String(panel === id));
      $(id).classList.toggle("is-inactive", panel !== id);
      const count = id === "notice-changes" ? state.data?.notice_changes?.length :
        id === "habit-panel" ? state.data?.habit_suggestions?.length : 0;
      button.textContent = ({briefing:"今日简报", "notice-changes":"通知变更", "habit-panel":"习惯建议"})[id]
        + (count ? " " + count : "");
    }
    $("notice-empty").hidden = !$(panel).hidden;
    $("notice-empty").textContent = ({briefing:"暂时没有新简报", "notice-changes":"没有待核对的变更",
      "habit-panel":"暂无习惯建议"})[panel];
  }
  noticeDialog.querySelector(".notice-switch").addEventListener("click", event => {
    const item = event.target.closest("[data-notice-panel]");
    if (item) selectNotice(item.dataset.noticePanel);
  });
  function openHomeDetails() {
    selectNotice("briefing");
    noticeDialog.showModal();
    noticeDialog.scrollTop = 0;
  }
  function openHomeCapacity(date) {
    state.capacityDate = date || null;
    renderCapacity(state.data);
    $("load-empty").hidden = !els.capacityPanel.hidden;
    $("day-load").showModal();
    $("day-load").scrollTop = 0;
  }

  let homeKey="";
  const homeOptions={};
  function renderOverview(buckets) {
    const api=window.NoticeTheme, data=state.data, root=$("db-home");
    if(activePage!=="overview" || !data || !api?.renderHome) return;
    buckets ||= computeBuckets(data.tasks);
    const now=new Date();
    const counts={};
    for(const key of ["today","week","all","review"]) counts[key]=tabTaskCount(buckets,key);
    const unread=(data.briefing?.items||[]).filter(item=>!item.read);
    counts.unread=unread.length;
    const brief=unread.slice(0,2).map(item=>{
      const task=findTask(item.task_id);
      return {title:task?.title||"查看简报",kind:item.overdue?"逾期":briefKinds[item.category]||"提醒"};
    });
    const stars=priorityItems(data.tasks).map(({task,point,kind})=>{
      const [clock,date]=priorityClock(point,kind,now);
      const at=point?.at && new Date(point.at);
      const days=at && validDate(at)?Math.round((startOfDay(at)-startOfDay(now))/86400000):null;
      return {id:task.id,title:task.title,date,days,clock,soon:!!at && at>now && at-now<86400000};
    });
    const today=homeAgenda(buckets,now), days=homeDays(data);
    // Keep the artwork and any keyboard focus intact on background polling.
    const key=JSON.stringify([api.current(),plannerEnabled(),now.toDateString(),counts,stars.slice(0,3),stars.length,today,days,brief]);
    if(key===homeKey)return;
    const fragment=document.createDocumentFragment();
    try {
      api.renderHome(fragment,{el,now,counts,today,days,stars,brief,options:homeOptions,
        openTask:id=>revealMonthTask(id,null),openTab:jumpToTab,
        openCalendar(){selectCalendarDay(new Date());returnToCalendar()},
        openPlanner:plannerEnabled()?()=>$("open-planner").click():null,openBrief:openHomeDetails,openCapacity:openHomeCapacity,
        openStars(){drawPinned(calendarPriorities(state.data.tasks));$("db-pinned").showModal()},
      });
      const focused=root.contains(document.activeElement)?document.activeElement:null;
      const pos=focused?[...root.querySelectorAll("button")].indexOf(focused):-1;
      root.replaceChildren(fragment);
      root.hidden=false;
      if(pos>=0){
        const next=root.querySelectorAll("button")[pos];
        if(next?.textContent===focused.textContent)next.focus({preventScroll:true});
      }
      homeKey=key;
    } catch(error) {
      console.error("概览首屏绘制失败",error);
      root.hidden=true;
      homeKey="";
    }
  }

  // Play once, only for an explicit action. No timers or per-frame layout work.
  const quietMotion=window.matchMedia?.("(prefers-reduced-motion: reduce)") || {matches:true};
  function arrive(node,delta=0){
    if(!node?.animate || quietMotion.matches || document.hidden)return;
    for(const anim of node.getAnimations()) if(anim.id==="desk-in")anim.cancel();
    node.animate([{opacity:.58,transform:delta?"translateX("+delta+"px)":"translateY(5px)"},{opacity:1,transform:"none"}],
      {id:"desk-in",duration:165,easing:"cubic-bezier(.2,.7,.25,1)"});
  }

  function renderGardenIndex() {
    window.GardenList?.index(state.data?.tasks || [], task => {
      if (state.filters.kind === "events") return Date.parse(task.event_start?.at);
      if (task.user_status === "done") return handlesTime(task) || NaN;
      return primaryTimestamp(task);
    });
  }

  function drawList(buckets=computeBuckets(state.data?.tasks||[])) {
    renderCategories();
    renderTabs();
    renderTaskList(buckets,state.data);
    renderGardenIndex();
    renderSeriesBanners(state.data);
    const matches = state.statusView === "done" ? matchingDoneTasks() : [];
    if (acrossArchivePages() && matches.length <= ARCHIVE_BULK_LIMIT) {
      // Refresh may remove IDs. Never include new arrivals without another explicit selection.
      pruneSelectionToVisible(state.selectedTasks, matches.map(task => task.id));
    } else {
      state.archiveSelectionScope = null;
      pruneSelectionToVisible(state.selectedTasks, renderedSelectableIds());
    }
    renderBulkBar(matches);
    monthView.listDirty=false;
  }

  function switchToList() {
    const changed=activePage!=="tasks";
    setDesk(false);
    if(monthView.listDirty)drawList();
    else if(changed)updateCountdowns();
    if(changed)arrive($("desk-tasks"));
    $("main").scrollTo({top:0,behavior:"instant"});
  }

  function jumpToTab(key) {
    setDesk(false);
    if (TIME_LABELS[key]) {
      state.timeRange = key;
      state.statusView = key === "all" ? "open" : "all";
    } else if (STATUS_LABELS[key]) {
      state.statusView = key;
      state.timeRange = "all";
    }
    state.archivePage=0;
    monthView.target=null;
    state.filters = {query:"",source:""};
    syncFilterInputs();
    renderAll();
    const nav=$("tabs");
    if(nav.getBoundingClientRect().top < (document.querySelector(".topbar")?.offsetHeight||0) || nav.getBoundingClientRect().bottom>innerHeight*.55)
      nav.scrollIntoView({block:"start",behavior:"instant"});
    arrive(els.taskList);
  }

  function renderCapacity(data) {
    const days = Array.isArray(data?.capacity) ? data.capacity : [];
    const today = days[0] || null;
    const forecast = Array.isArray(data?.capacity_forecast) && data.capacity_forecast.length
      ? data.capacity_forecast : days.slice(1);
    els.capacityGrid.replaceChildren();
    els.capacityAlert.replaceChildren();
    els.capacityAlert.hidden = true;
    els.capacityPanel.hidden = !today || !forecast.length;
    if (!today || !forecast.length) return;

    const validDates = new Set([today.date, ...forecast.map((day) => day.date)]);
    if (state.capacityDate && !validDates.has(state.capacityDate)) state.capacityDate = null;

    const todayButton = $("capacity-today-button");
    if (todayButton) {
      const selected = state.capacityDate === today.date;
      todayButton.dataset.capacityDate = today.date;
      todayButton.setAttribute("aria-pressed", selected ? "true" : "false");
      todayButton.setAttribute("aria-label",
        `查看今日详情：今日天气${today.weather}，${capacityHeadlineBits(today)}`);
      $("capacity-kicker").textContent = `今日 · ${today.weekday_label} ${today.date.slice(5).replace("-", "/")}`;
      $("capacity-title").replaceChildren(capacityWeather(today));
      $("capacity-today-meta").textContent = selected ? "收起详情 ↑" : "今日 " + capacityLoad(today)+" ↗";
      todayButton.title = capacityHeadlineBits(today);
    }

    for (const day of forecast) {
      const selected = state.capacityDate === day.date;
      const tile = el("button", {
        type: "button",
        class: "capacity-day",
        role: "listitem",
        dataset: { level: String(day.level), capacityDate: day.date },
        "aria-pressed": selected ? "true" : "false",
        "aria-label": `${day.weekday_label} ${day.date.slice(5).replace("-", "/")}，${day.weather}，${capacityBits(day)}，点击查看详情`,
      });
      tile.append(el("div", { class: "capacity-day__date" },
        el("span", { class: "capacity-day__label" }, day.weekday_label),
        el("span", { class: "capacity-day__md" }, day.date.slice(5).replace("-", "/"))));
      tile.append(el("div", { class: "capacity-day__weather" }, capacityWeather(day)));
      tile.title=capacityBits(day);
      tile.append(el("div", { class: "capacity-day__counts" }, capacityLoad(day)));

      els.capacityGrid.append(tile);
    }

    const selectedDay = [today, ...forecast].find((day) => day.date === state.capacityDate);
    if (!selectedDay) return;
    els.capacityAlert.hidden = false;
    els.capacityAlert.append(renderCapacityDetail(selectedDay));
  }

  const briefState = { expanded: false, showRead: false };
  const briefKinds = {urgent:"紧急", change:"变更", review:"待核对", new:"新增", plan:"计划"};
  const briefScopes = {qq_review:"QQ 补读",all:"全部群聊", wechat:"仅微信", failed:"微信补读", suspect:"微信复查"};

  function briefTime(point) {
    if (!point?.at) return "";
    const date = new Date(point.at);
    if (!validDate(date)) return "";
    const now = new Date();
    const day = sameDay(now,date) ? "今天" : sameDay(addDays(now,1),date) ? "明天" : fmtDayWithWeek(date);
    return day + (point.precision === "date" ? "" : " " + fmtClock(date));
  }

  function briefRow(item, task, change) {
    const category = item.category;
    const label = item.overdue ? "已逾期" : briefKinds[category];
    const button = el("button",{type:"button",class:"brief-row",dataset:{briefTask:item.task_id, noticeTarget:item.notice_id || ""}});
    const parts = [];
    const timing = change && !change.choices && ["deadline","event_start"].find(k => change.changes?.[k]);
    if (change) {
      if (timing) {
        const pair = change.changes[timing];
        parts.push((timing === "deadline" ? "截止时间 " : "开始时间 ") + (briefTime(pair[0]) || "未定") + " → " + briefTime(pair[1]));
      } else parts.push(clipText(change.source?.quote || change.label, 54));
      parts.push(change.auto ? "已更新" : "待你确认，原任务未变");
    } else {
      if (item.planned || item.conflict) parts.push("计划 " + briefTime(task.plan));
      if (item.point) {
        const what = item.point === "deadline" ? "截止" : "开始";
        parts.push(briefTime(task[item.point]) + " " + what);
      }
      if (task.display_status === "needs_review") parts.push("时间或相关性待核对");
      else if (task.action && task.action !== task.title && !parts.length) parts.push(clipText(task.action, 38));
    }
    if (item.conflict) parts.push("计划与正式时间冲突");
    const source = change?.source || task.evidence?.find(e => e.verified);
    if (source?.conversation_name && source.platform !== "manual") parts.push(source.conversation_name);
    if (item.previous && !item.read) parts.push("此前未读");
    button.append(el("span",{class:"brief-label kind-" + (item.urgent ? "urgent" : category)},label),
      el("span",{class:"brief-body"}, el("strong",{}, change?.choices ? "同群有多件相似事项，请核对" : task.title),
        change ? el("span",{class:"brief-type"},change.label) : null,
        item.urgent && category !== "urgent" && !item.overdue ? el("span",{class:"brief-alert"},"24 小时内") : null,
        el("small",{},parts.join("  ·  "))),
      el("span",{class:"brief-arrow","aria-hidden":"true"},"›"));
    return button;
  }

  function renderBriefing(data) {
    const root = $("briefing");
    if (!root) return;
    const brief = data?.briefing;
    root.hidden = !brief;
    if (root.hidden) return;
    const last = brief.last;
    const busy = data.runtime?.syncing;
    const unread = brief.items.filter(i => !i.read);
    const read = brief.items.filter(i => i.read);
    const visible = briefState.expanded ? unread : unread.slice(0,5);
    const now = new Date();
    const heading = unread.length ? "今天有 " + unread.length + " 件事值得你关注"
      : read.length ? "今天的简报已读" : "暂时没有新的重点事项";
    const title = el("div", {class:"brief-top"},
      el("div", {class:"brief-kicker"}, el("span",{class:"brief-sun","aria-hidden":"true"},"☀"),
      "今日简报", el("span",{},fmtDay(now) + " " + WEEKDAYS_LONG[now.getDay()])),
      el("span", {class:"brief-meta"}, busy ? "正在同步，完成后更新" :
        unread.length ? "预计阅读 " + unread.length * 5 + " 秒" : "本地整理"));
    root.replaceChildren(title,el("h1",{},heading));
    function addItem(item) {
      const change = data.notice_changes?.find(c => c.id === item.notice_id);
      const task = data.tasks.find(t => t.id === item.task_id);
      if (task) root.append(briefRow(item, task, change));
    }
    visible.forEach(addItem);
    const controls = el("div",{class:"brief-controls"});
    if (unread.length > 5) controls.append(el("button",{type:"button",class:"btn btn-quiet btn-compact",dataset:{brief:"expand"}},
      briefState.expanded ? "收起列表" : "展开其余 " + (unread.length - 5) + " 件"));
    if (read.length) {
      controls.append(el("button",{type:"button",class:"btn btn-quiet btn-compact",dataset:{brief:"read"}},
        briefState.showRead ? "收起已读" : "回看已读 " + read.length + " 件"));
      if (briefState.showRead) {
        root.append(el("div",{class:"brief-read-label"},"已读事项"));
        read.forEach(addItem);
      }
    }
    let summary = "下一次同步后，这里会显示整理结果。";
    if (last) {
      const pieces = [(briefScopes[last.scope] || "同步") + " · " + briefTime({at:last.finished_at})];
      pieces.push(last.failed ? "完成 " + last.ok + "/" + last.total + " 个群" : "完成 " + last.ok + " 个群");
      if (last.retried) pieces.push("第二轮补同步 " + last.retried + " 个群，成功 " + last.recovered + " 个");
      if (last.restored) pieces.push("其中 " + last.restored + " 群仅恢复旧记录，尚需补读");
      if (last.qq_gaps) pieces.push("QQ "+last.qq_gaps+" 条记录待核对");
      if (last.qq) pieces.push("QQ " + last.qq + " 条消息");
      if (last.wechat) pieces.push("微信 " + last.wechat + " 段文字");
      if (!last.messages) pieces.push("本轮未分析新消息");
      pieces.push("新增 " + last.new + " 件，更新 " + last.change + " 件" + (last.review ? "，待核对变更 " + last.review + " 件" : ""));
      if (!busy && sourceTotals(data).breakdown) pieces.push("当前状态　"+sourceTotals(data).breakdown);
      summary = pieces.join("　");
    }
    const foot = el("div",{class:"brief-foot"});
    const stats = el("details",{class:"brief-stats"},el("summary",{},"同步摘要"),el("div",{},summary));
    stats.open=Boolean(briefState.stats);
    stats.ontoggle=()=>{if(stats.isConnected)briefState.stats=stats.open};
    foot.append(stats);
    if (visible.length) {
      const ack = el("button",{type:"button",class:"btn btn-primary btn-compact",id:"brief-ack",disabled:busy,
        title:"只标记当前展示的简报，不完成任务或确认变更"},visible.length < unread.length ? "已读这 " + visible.length + " 件" : "我知道了");
      ack.addEventListener("click", async () => {
        ack.disabled = true;
        try {
          let count = 0;
          for (let n=0; n<visible.length; n+=500) {
            const res = await postJson("/api/briefing/read", { tokens:visible.slice(n,n+500).map(i => i.token) });
            count += res.read;
          }
          briefState.showRead = false;
          briefState.expanded = false;
          showToast(count ? "简报已读，待办和待确认变更已保留" : "内容已更新，请查看最新简报");
          await refreshState();
        } catch(e) { showToast(e.message,{error:true}); }
        finally { ack.disabled = false; }
      });
      foot.append(ack);
    }
    if (controls.childElementCount) root.append(controls);
    const hasGaps = data.wechat?.coverage?.some(s => s.status === "partial");
    if (last && !busy && (last.interrupted || last.failed || (last.partial && hasGaps))) {
      const reasons = [last.interrupted ? "上轮中断" : "", last.failed ? last.failed + " 个群未完成" : "",
        last.partial && hasGaps ? "微信有识别疑点" : ""].filter(Boolean);
      root.append(el("button",{type:"button",class:"brief-gap",dataset:{brief:"gap"}},reasons.join("，") + " · 查看详情 ›"));
    }
    root.append(foot);
  }

  function focusBriefTarget(target) {
    if (!target) return;
    target.tabIndex = -1;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:"center",behavior:"instant"});
  }

  $("briefing")?.addEventListener("click", event => {
    const b = event.target.closest("button");
    if (!b) return;
    const op = b.dataset.brief;
    if (op === "expand" || op === "read") {
      if (op === "expand") briefState.expanded = !briefState.expanded;
      else briefState.showRead = !briefState.showRead;
      renderBriefing(state.data);
    } else if (op === "gap") {
      noticeDialog.close();
      if (state.data.briefing?.last?.scope!=="qq_review" && state.data.wechat?.coverage?.some(s => ["failed","unread","partial"].includes(s.status))) {
        openWechatDialog();
        $("coverage").open = true;
        focusBriefTarget($("coverage"));
      } else openSettings("sync");
    } else if (b.dataset.noticeTarget) {
      const notice = $("notice-changes").querySelector('[data-notice="' + b.dataset.noticeTarget + '"]')?.closest(".notice-row");
      if (notice) {
        selectNotice("notice-changes");
        const proof = notice.querySelector("details");
        if (proof) proof.open = true;
        focusBriefTarget(notice);
      }
    } else if (b.dataset.briefTask) {
      const task = findTask(b.dataset.briefTask);
      if (!task) return;
      setDesk(false);
      state.timeRange = "all";
      state.statusView = task.display_status === "needs_review" ? "review" : "all";
      clearFilters();
      const card = [...els.taskList.querySelectorAll("[data-task-id]")].find(c => c.dataset.taskId === task.id);
      const proof = card?.querySelector("details.proof:not(.plan-box):not(.history)");
      if (proof) proof.open = true;
      focusBriefTarget(card);
    }
  });

  function taskMatchesView(task, timeRange = state.timeRange, statusView = state.statusView,
      now = new Date(), includeSearch = true) {
    if (seriesHidden(task)) return false;
    const base = includeSearch ? state.filters : { query: "", source: "", category: "" };
    return taskMatchesFilters(task, {
      ...base, status: statusView, time: timeRange === "all" ? "" : timeRange,
    }, now);
  }

  function viewCount(timeRange, statusView, includeFilters=false, now=new Date()) {
    return (state.data?.tasks || []).filter(
      task => taskMatchesView(task, timeRange, statusView, now, includeFilters)).length;
  }

  function renderTabs() {
    const now = new Date();
    for (const tab of els.tabs.querySelectorAll("button[data-status]")) {
      const key = tab.dataset.status;
      tab.setAttribute("aria-pressed", String(key === state.statusView));
      tab.querySelector(".tab-count").textContent = viewCount(state.timeRange, key, true, now);
    }
    const {category, source, kind} = state.filters;
    $("task-more-count").textContent = [category, source, kind].filter(Boolean).length || "";
    els.clearFilters.hidden = !hasActiveFilters();
  }

  // ── task card ─────────────────────────────────────────────────────────────
  function normalizeText(value) {
    return String(value || "").toLowerCase().replace(/\s+/g, "").replace(/[。；;，,、]/g, "");
  }

  function statusTag(status, task) {
    if (status === "must_do") return el("span", { class: "task-tag task-tag--must_do" }, "必须处理");
    if (status === "needs_review") return el("span", { class: "task-tag task-tag--needs_review" }, "待确认");
    if (status === "event") return el("span", { class: "task-tag task-tag--event" }, "日程");
    if (status === "done") return el("span", { class: "task-tag task-tag--done" }, "已完成");
    return el("span", { class: "task-tag" }, "事项");
  }

  function evidenceBlock(evidence) {
    const verified = Boolean(evidence.verified);
    const metaParts = [
      PLATFORMS[evidence.platform] || evidence.platform || "",
      evidence.conversation_name || "",
      evidence.sender_name || "",
      evidence.timestamp ? fmtDateTime(evidence.timestamp) : "",
    ].filter(Boolean);
    const block = el("blockquote", { class: `evidence${verified ? "" : " evidence--unverified"}` });
    if (!verified) block.append(el("span", { class: "evidence-flag" }, "未通过原文校验"), " ");
    block.append(document.createTextNode(evidence.quote || "（空引文）"));
    if (metaParts.length) block.append(el("span", { class: "evidence-meta" }, metaParts.join(" · ")));
    return block;
  }

  function buildProof(task) {
    const details = el("details", { class: "proof" });
    const count = task.evidence.length;
    const verifiedCount = task.evidence.filter((entry) => entry.verified).length;
    const summaryText = count
      ? (count === verifiedCount ? "查看原文" : "查看原文 · 有内容待核对")
      : "暂无原文";
    details.append(el("summary", {}, summaryText));
    if (count || task.uncertainties.length) {
      const body = el("div", { class: "proof__body" });
      const ordered = [...task.evidence].sort((a, b) => Number(b.verified) - Number(a.verified));
      if (ordered.length) {
        ordered.forEach((entry) => body.append(evidenceBlock(entry)));
      } else {
        body.append(el("p", { class: "proof-foot" }, "当前没有可供核对的原文证据；请以原聊天记录为准。"));
      }
      if (task.uncertainties.length) {
        body.append(el("p", { class: "proof-foot" }, `补充说明：${task.uncertainties.join("；")}`));
      }
      body.append(el("p", { class: "proof-foot" }, "引文由模型摘录；只有“已校验”的引文通过了本地原文子串校验。"));
      details.append(body);
    }
    if (state.openProofs.has(task.id)) details.open = true;
    return details;
  }

  function buildWhen(task) {
    const point = primaryTimepoint(task);
    if (task.recurrence?.independent === true && recurrenceAnchorMs(task) !== null && !nextPlanAt(task)) {
      const when = el("div", { class: "when" });
      when.append(el("span", { class: "when__date" }, fmtDayWithWeek(new Date(recurrenceAnchorMs(task)))));
      when.append(el("span", { class: "when__clock is-soft" }, "每日任务"));
      return when;
    }
    if (task.prep_for && !point) {
      const minutes = prepEstimatedMinutes(task);
      const when = el("div", { class: "when" });
      when.append(el("span", { class: "when__date" }, "提前准备"));
      if (minutes) when.append(el("span", { class: "when__clock is-soft" }, `建议 ${minutes} 分钟`));
      return when;
    }
    const view = timepointView(point);
    const when = el("div", { class: "when" });
    when.append(el("span", { class: "when__date" }, view.dateText));
    if (view.clockText) {
      when.append(el("span", { class: `when__clock${view.soft ? " is-soft" : ""}` }, view.clockText));
    }
    return when;
  }

  function prepEstimatedMinutes(task) {
    const direct = Number(task?.prep_for?.estimated_minutes);
    if (Number.isFinite(direct) && direct > 0) return direct;
    const templates = state.data?.event_prep_templates || [];
    const template = templates.find((item) => item.id === task?.prep_for?.template_id);
    const value = Number(template?.estimated_minutes);
    return Number.isFinite(value) && value > 0 ? value : 0;
  }

  function prepBoundText(task) {
    const limit = Date.parse(task?.plan_info?.limit);
    if (!Number.isFinite(limit)) return "";
    const rule = task.recurrence || {};
    const anchored = rule.independent === true &&
      /^\d{4}-\d{2}-\d{2}$/.test(rule.anchor_date || "");
    const event = findTask(task.prep_for?.event_id);
    const eventAt = Date.parse(event?.event_start?.at || "");
    const dateOnly = Boolean(task.prep_limit_date_only);
    if (anchored && (!Number.isFinite(eventAt) || limit < eventAt)) {
      return `这份每日准备属于 ${fmtDayWithWeek(new Date(limit - 86400000))}，需在当天完成`;
    }
    if (dateOnly) {
      return `原日程只写了日期（${fmtDayWithWeek(new Date(Number.isFinite(eventAt) ? eventAt : limit))}），` +
        "暂按当天零点前完成，请核对开始时刻";
    }
    if (Number.isFinite(eventAt)) {
      return `原日程 ${fmtDateTime(new Date(eventAt).toISOString())} 开始前完成`;
    }
    return "";
  }

  const RECURRENCE_WEEK = ["一", "二", "三", "四", "五", "六", "日"];
  const HISTORY_FIELD_LABELS = {
    title: "标题", action: "动作", steps: "步骤", deadline: "截止时间",
    event_start: "开始时间", recurrence: "重复规则", uncertainties: "说明",
  };

  function recurrenceText(rule) {
    if (!rule) return "不重复";
    let text = "";
    if (rule.freq === "daily") text = "每天";
    else if (rule.freq === "weekly") text = `每周${RECURRENCE_WEEK[Number(rule.weekday) - 1] || ""}`;
    else if (rule.freq === "monthly") text = `每月${rule.day}日`;
    else text = "重复";
    if (rule.time) text += ` ${rule.time}`;
    if (rule.until_date) text += `（到 ${rule.until_date} 止）`;
    return text;
  }

  function clipText(value, limit = 72) {
    const text = String(value || "").replace(/\s+/g, " ").trim();
    return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
  }

  function historyValue(field, value) {
    if (value === null || value === undefined) return "（空）";
    if (field === "deadline" || field === "event_start") {
      return value.at ? fmtDateTime(value.at) : clipText(value.raw || "（无时间）");
    }
    if (field === "recurrence") return recurrenceText(value);
    if (field === "steps" || field === "uncertainties") {
      return Array.isArray(value) ? clipText(value.join("；")) || "（空）" : clipText(value);
    }
    return clipText(value);
  }

  function noticeComparison(item) {
    const wrap = el("div", {class:"notice-comparison"});
    const origin = item.source || {};
    wrap.append(el("small", {class:"muted"}, [origin.conversation_name, origin.timestamp ? fmtDateTime(origin.timestamp) : ""].filter(Boolean).join(" · ")));
    for (const [field, [before, after]] of Object.entries(item.changes || {})) {
      wrap.append(el("div", {}, (HISTORY_FIELD_LABELS[field] || field) + "　",
        el("del", {}, historyValue(field, before)), " → ", el("strong", {}, historyValue(field, after))));
    }
    wrap.append(el("p", {}, origin.quote));
    wrap.append(el("details", {class:"proof"}, el("summary", {}, "查看新旧通知对比"),
      el("div", {class:"proof__body"},
        el("p", {}, "原通知 · " + (item.previous?.quote || "暂无原文")),
        el("p", {}, "新通知 · " + origin.quote))));
    return wrap;
  }

  const decisions = {undo:"已撤销自动改期", superseded:"已被后续改期替代", apply:"已采纳", keep:"已保留原任务", dismiss:"已归档", seen:"已读", auto:"时间已更新", pending:"等待确认"};
  function renderNoticeChanges(items) {
    const root = $("notice-changes");
    if (!root) return;
    root.hidden = !items?.length;
    if (root.hidden) {
      root.replaceChildren();
      return;
    }
    root.replaceChildren(el("strong", {}, "通知变更 · " + items.length));
    for (const item of items) {
      const line = el("div", {class:"notice-row"}, el("strong", {}, item.title),
        el("span", {class:"task-tag"}, item.label + " · " + (item.auto ? "时间已更新" : "请核对，原任务未变")),
        noticeComparison(item));
      const actions = el("div", {class:"review-actions"});
      function add(decision, title) {
        actions.append(el("button", {type:"button", class:"btn btn-outline btn-compact",
          dataset:{notice:item.id, decision}}, title));
      }
      if (item.auto) {
        add("seen", "知道了");
        add("undo", "撤销自动改期");
      }
      else {
        add("apply", item.label === "取消" ? "确认取消并归档" : "采纳变更");
        if (["参与范围","免重复提交"].includes(item.label)) add("dismiss","我无需处理，归档");
        add("keep", "保留原任务");
        if (!item.changes?.deadline && !item.changes?.event_start && ["提前", "延期", "通知更正"].includes(item.label)) {
          actions.prepend(el("span", {class:"muted"}, "未核实新时间，采纳仅更新文字。请另行编辑时间。"));
        }
      }
      if (item.choices) {
        const picker = el("select", {"aria-label":"选择变更对应的事项"},el("option",{value:""},"请选择对应事项"));
        const proof = line.querySelector(".notice-comparison");
        const holder = el("div",{},el("p",{},item.source.quote));
        proof.replaceWith(holder);
        line.firstChild.textContent = "同群有多件相似事项";
        for (const [id, choice] of Object.entries(item.choices)) {
          const t = choice.baseline;
          picker.append(el("option",{value:id},t.title + " · " + (briefTime(t.deadline) || briefTime(t.event_start) || "时间待确认")));
        }
        const gated = actions.querySelectorAll("button:not([data-decision=keep])");
        gated.forEach(b => b.disabled = true);
        picker.addEventListener("change", () => {
          const chosen = item.choices[picker.value];
          gated.forEach(b => b.disabled = !chosen);
          holder.replaceChildren(chosen ? noticeComparison({...item,...chosen}) : el("p",{},item.source.quote));
        });
        actions.prepend(picker);
      }
      line.append(actions);
      root.append(line);
    }
  }

  $("notice-changes")?.addEventListener("click", async e => {
    const button = e.target.closest("button[data-notice]");
    if (!button) return;
    button.disabled = true;
    const decision = button.dataset.decision;
    try {
      const target_id = button.closest(".notice-row").querySelector("select")?.value;
      const body = {id:Number(button.dataset.notice),decision,target_id};
      try {
        await postJson("/api/notice-changes/resolve", body);
      } catch (err) {
        if (err.payload?.code !== "prep_disposition_required") throw err;
        const disposition = await askPrepDisposition(err.payload.prep);
        if (!disposition) return;
        body.prep_disposition = disposition;
        await postJson("/api/notice-changes/resolve", body);
      }
      state.historyCache.clear();
      showToast(decisions[decision]);
    } catch (err) {
      showToast(err.message,{error:true});
    } finally {
      button.disabled = false;
      await refreshState();
    }
  });

  function buildHistoryItem(event) {
    const item = el("li", { class: "history-item" });
    item.append(el("span", { class: "history-time" }, fmtDateTime(event.at)));
    const text = el("div", { class: "history-text" });
    const detail = event.detail || {};
    if (event.kind === "user_plan") {
      text.append(detail.plan?.at ? "个人计划 · " + fmtDateTime(detail.plan.at) : "清除个人计划");
    } else if (event.kind.startsWith("notice_")) {
      text.append(el("strong", {}, detail.label + " · " + decisions[event.kind.slice(7)]), noticeComparison(detail));
    } else if (event.kind === "user_notice") {
      text.append(detail.label + " · " + decisions[detail.decision]);
    } else if (event.kind === "user_edit") {
      const changes = detail.changes || {};
      const keys = Object.keys(changes);
      text.append(document.createTextNode(keys.length
        ? `编辑：${keys.map((key) => HISTORY_FIELD_LABELS[key] || key).join("、")}`
        : "编辑了事项"));
      keys.forEach((key) => {
        const pair = changes[key];
        if (!Array.isArray(pair) || pair.length !== 2) return;
        text.append(el("div", { class: "history-change" },
          `${HISTORY_FIELD_LABELS[key] || key}：${historyValue(key, pair[0])} → ${historyValue(key, pair[1])}`));
      });
    } else if (event.kind === "user_deadline") {
      text.append(document.createTextNode(`修改截止时间${detail.at ? ` → ${fmtDateTime(detail.at)}` : ""}`));
    } else if (event.kind === "user_done") {
      text.append(document.createTextNode("标记为完成"));
    } else if (event.kind === "user_clear") {
      text.append(document.createTextNode("清理已完成任务"));
    } else if (event.kind === "user_unclear") {
      text.append(document.createTextNode("撤销清理"));
    } else if (event.kind === "user_restore_undone") {
      text.append(document.createTextNode("撤销还原"));
    } else if (event.kind === "user_open") {
      text.append(document.createTextNode("恢复为待办"));
    } else if (event.kind === "user_dismissed") {
      text.append(document.createTextNode(detail.skipped ? "跳过本次（系列继续）" : "忽略"));
    } else if (event.kind === "user_series_paused") {
      text.append(document.createTextNode("暂停重复系列"));
    } else if (event.kind === "user_series_resumed") {
      text.append(document.createTextNode("继续重复系列"));
    } else if (event.kind === "user_series_ended") {
      text.append(document.createTextNode("结束重复系列"));
    } else if (event.kind === "user_series_restored") {
      text.append(document.createTextNode("恢复重复系列"));
    } else if (event.kind === "user_series_end_date") {
      text.append(document.createTextNode(detail.until_date
        ? `重复系列结束日期 → ${detail.until_date}（含当天）`
        : "清除重复系列结束日期"));
    } else if (event.kind === "user_snooze") {
      text.append(document.createTextNode(detail.until ? `稍后到 ${fmtDateTime(detail.until)}` : "取消稍后"));
    } else if (event.kind === "user_confirm") {
      text.append(document.createTextNode("确认需要处理"));
    } else if (event.kind === "user_unconfirm") {
      text.append(document.createTextNode("取消确认"));
    } else if (event.kind === "recurrence_next") {
      text.append(document.createTextNode("已生成下一次待办"));
    } else if (event.kind === "recurrence_created") {
      text.append(document.createTextNode("由重复事项自动生成"));
    } else if (event.kind === "recurrence_undone") {
      text.append(document.createTextNode("撤销完成，收回了下一次待办"));
    } else {
      text.append(document.createTextNode("修改了事项"));
    }
    item.append(text);
    return item;
  }

  function buildHistory(task) {
    const cached = state.historyCache.get(task.id);
    const history = cached && cached.updatedAt === task.updated_at
      ? cached.history
      : (Array.isArray(task.history) ? task.history : null);
    const count = history ? history.length : (Number(task.history_count) || 0);
    if (!count) return null;
    const details = el("details", { class: "proof history" });
    details.dataset.historyTask = task.id;
    details.open = state.openHistories.has(task.id);
    details.append(el("summary", {}, `修改记录 · ${count} 条`));
    if (history) {
      const body = el("div", { class: "proof__body" });
      const list = el("ul", { class: "history-list" });
      history.slice(0, 20).forEach((event) => list.append(buildHistoryItem(event)));
      body.append(list);
      details.append(body);
    } else {
      details.append(el("div", { class: "proof__body history-placeholder" }, "正在加载修改记录…"));
    }
    return details;
  }

  function studyCreditPanel(task) {
    const credit = task.study_credit;
    if (!credit || !Array.isArray(credit.sources) || !credit.sources.length) return null;
    const wrap = el("div", { class: "study-credit" });
    wrap.append(el("div", { class: "study-credit__head" },
      el("strong", {}, `总复习目标 ${credit.total} 分钟`),
      el("span", {},
        `已准备 ${credit.done} / ${credit.total} 分钟` +
        (credit.credited ? `（其中每日准备计入 ${credit.credited} 分钟）` : "") +
        ` · 还需 ${Math.max(0, credit.left)} 分钟`)));
    for (const source of credit.sources) {
      const row = el("div", { class: "study-credit__row" });
      const label = source.title || "每日准备";
      const estimate = `每次约 ${source.estimate_minutes} 分钟 · 共 ${source.occurrence_count} 次`;
      let text;
      if (source.mode === "counted") {
        text = `「${label}」已计入总目标（${estimate}），已计入 ${source.credited} 分钟`;
      } else if (source.mode === "separate") {
        text = `「${label}」作为独立准备，不计入总目标（${estimate}）`;
      } else {
        text = `「${label}」与总复习目标同时存在（${estimate}）。请明确选择是否计入总目标：`;
      }
      row.append(el("span", { class: "study-credit__text" }, text));
      if (source.mode !== "counted") {
        row.append(el("button", {
          type: "button", class: "btn btn-outline btn-compact",
          dataset: { studyCreditEvent: task.id, studyCreditSource: source.key, studyCreditMode: "counted" },
          "aria-label": "把每日准备计入总复习目标",
        }, "计入总目标"));
      }
      if (source.mode !== "separate") {
        row.append(el("button", {
          type: "button", class: "btn btn-subtle btn-compact",
          dataset: { studyCreditEvent: task.id, studyCreditSource: source.key, studyCreditMode: "separate" },
          "aria-label": "把每日准备保持为独立准备，不计入总复习目标",
        }, source.mode === "counted" ? "改为独立（不计入）" : "作为独立准备（不计入）"));
      }
      wrap.append(row);
      if (source.mode === "counted") {
        const occurrence = (source.occurrences || []).find((item) => item.user_status === "open");
        if (occurrence) {
          const actions = el("div", { class: "study-credit__partial" });
          const input = el("input", {
            type: "number", min: "0", max: String(Math.max(0, occurrence.estimate_minutes - 1)),
            step: "1", placeholder: "分钟", "aria-label": "这次每日准备实际完成的分钟数",
          });
          if (occurrence.partial_minutes) input.value = String(occurrence.partial_minutes);
          actions.append(
            el("span", {}, `部分完成：${occurrence.anchor ? occurrence.anchor.slice(5) + " " : ""}这次实际完成`),
            input, el("span", {}, "分钟"),
            el("button", {
              type: "button", class: "btn btn-quiet btn-compact",
              dataset: { studyCreditEvent: task.id, studyCreditOccurrence: occurrence.id },
              "aria-label": "把这次每日准备的实际分钟计入总复习进度",
            }, "记入复习进度"));
          wrap.append(actions);
        }
      }
    }
    wrap.append(el("p", { class: "study-credit__hint" },
      "计入后，完成该次每日准备会把实际分钟记入总复习进度，每次只计一次；可恢复为待办来撤销，也可只记部分分钟。" +
      "未明确选择时两套进度各自独立，已完成的历史记录不会自动合并。"));
    return wrap;
  }

  function buildEventPrepPanel(task) {
    if (task.user_status !== "open" || task.display_status !== "event") return null;
    const start = Date.parse(task.event_start?.at || "");
    if (!Number.isFinite(start) || start <= Date.now()) return null;
    const legacyHint = task.plan?.study
      ? " 原「分钟计划」仍保留，可在本卡点「调整分钟计划」清除。" : "";

    if (task.prep_link) {
      const link = task.prep_link;
      const prep = findTask(link.task_id);
      if (!prep || prep.user_status === "dismissed") return null;
      const box = el("div", { class: "event-prep event-prep--linked" });
      const copy = el("div", { class: "event-prep__copy" });
      const linkHidden = link.series_hidden === true || prep.series_hidden === true;
      const stateText = linkHidden ? "准备系列已暂停或结束（恢复后继续）"
        : prep.user_status === "open" ? "待完成"
          : "已完成 · 原日程仍保留";
      copy.append(
        el("span", { class: "event-prep__eyebrow" }, "提前准备 · " + link.event_label),
        el("strong", { class: "event-prep__title" }, link.task_title),
        el("span", { class: "event-prep__hint" },
          "独立准备任务 · " + stateText +
          (prep.user_status === "open" && !linkHidden ? " · 完成它不会结束本日程" : "") + legacyHint)
      );
      box.append(copy);
      if (!linkHidden) {
        box.append(el("button", {
          type: "button", class: "btn btn-outline btn-compact",
          dataset: { prepView: link.task_id }, "aria-label": "查看准备任务：" + link.task_title,
        }, "查看准备任务"));
      }
      const creditPanel = studyCreditPanel(task);
      if (creditPanel) box.append(creditPanel);
      return box;
    }

    const suggestion = task.prep_suggestion;
    const templates = state.data?.event_prep_templates || [];
    if (!suggestion || !templates.length) return null;
    const box = el("div", { class: "event-prep" });
    const copy = el("div", { class: "event-prep__copy" });
    const eyebrow = el("span", { class: "event-prep__eyebrow" });
    const title = el("strong", { class: "event-prep__title" });
    const hint = el("span", { class: "event-prep__hint" });
    copy.append(eyebrow, title, hint);
    const controls = el("div", { class: "event-prep__controls" });
    const select = el("select", {
      class: "event-prep__select", "aria-label": "提前准备类型",
    });
    for (const template of templates) {
      select.append(el("option", { value: template.id }, template.event_label + " · " + template.label));
    }
    select.value = suggestion.id;
    const refreshPreview = () => {
      const current = templates.find((item) => item.id === select.value) || suggestion;
      eyebrow.textContent = "提前准备 · " + current.event_label;
      title.textContent = "生成独立的「" + current.label + "」任务";
      hint.textContent = current.description + " 建议 " + current.estimated_minutes +
        " 分钟 · " + current.steps.length + " 个步骤；完成它不会结束本日程。" + legacyHint;
    };
    select.addEventListener("change", refreshPreview);
    refreshPreview();
    controls.append(select, el("button", {
      type: "button", class: "btn btn-primary btn-compact",
      dataset: { prepCreate: task.id }, "aria-label": "提前准备：" + task.title,
    }, "提前准备"));
    box.append(copy, controls);
    return box;
  }

  // Category describes the activity, independently of its scheduling status.
  function categoryRules() { return state.data?.category_rules || []; }
  function categoryName(id) { return categoryRules().find(([key])=>key===id)?.[1] || "其他"; }
  function categorySelect(task) {
    const auto=task?.category_auto || "other";
    const select=el("select", {class:"category-select", "aria-label":task ? "修改分类 · "+task.title : "手动录入分类"});
    select.add(new Option(task?"自动 · "+categoryName(auto):"自动识别",""));
    for(const [id,name] of categoryRules())select.add(new Option(name,id));
    select.value=task?.category_override || "";
    if(task){
      select.dataset.category=task.category || auto;
      select.title="分类 · "+categoryName(task.category)+"，点击调整";
      select.onchange=()=>saveMark(task,{category:select.value},select);
    }
    return select;
  }

  function manualHint(){
    const select=$("manual-category");
    if(!select)return;
    const text=els.manualText.value.trim();
    const predicted=categoryRules().find(([, ,pattern])=>pattern && new RegExp(pattern,"i").test(text))?.[0] || "other";
    const many=/[；;\n].+/.test(text);
    select.dataset.category=select.value || (many?"other":predicted);
    select.options[0].textContent=!text?"自动识别":many?"逐条自动识别":"自动 · "+categoryName(predicted);
    $("manual-category-note").textContent=select.value?"本次录入统一使用此分类。":"";
  }

  async function saveMark(task,patch,control){
    control.disabled=true;
    try{
      await postJson("/api/tasks/"+encodeURIComponent(task.id)+"/preference",patch);
      state.signature="";
      await refreshState();
      if("starred" in patch)showToast(patch.starred ?
        (task.user_status==="open"?"已加入重大事项":"已标星，恢复待办后显示倒计时"):"已取消星标");
    }catch(error){
      if("category" in patch)control.value=task.category_override || "";
      showToast(error.message || "保存失败",{error:true});
    }finally{control.disabled=false}
  }

  function priorityIcon(){
    const ns="http://www.w3.org/2000/svg";
    const svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 24 24");
    svg.setAttribute("aria-hidden","true");
    svg.classList.add("priority-icon");
    const shape=document.createElementNS(ns,"use");
    shape.setAttribute("href","#priority-shape");
    svg.append(shape);
    return svg;
  }

  function starButton(task){
    const text=task.starred?"取消星标":"标为重大事项";
    const btn=el("button",{type:"button",class:"priority-star",title:text,"aria-label":text+" · "+task.title,
      "aria-pressed":String(Boolean(task.starred))},priorityIcon());
    btn.onclick=()=>saveMark(task,{starred:!task.starred},btn);
    return btn;
  }

  function renderCategories() {
    const area = $("category-filters");
    const selected = state.filters.category || "";
    const used = new Set((state.data?.tasks || []).filter(t => !seriesHidden(t)).map(t => t.category));
    const choices = [["", "全部分类"], ...categoryRules().filter(([id]) => used.has(id) || selected === id)];
    const signature = JSON.stringify(choices);
    if (area.dataset.choices !== signature) {
      area.replaceChildren(...choices.map(([id, name]) => new Option(name, id)));
      area.dataset.choices = signature;
    }
    area.value = selected;
  }

  function priorityPoint(task,byId) {
    if(task.deadline?.at)return {point:task.deadline,kind:"截止"};
    if(task.event_start?.at)return {point:task.event_start,kind:"开始"};
    if(task.prep_for){
      const event=byId.get(task.prep_for.event_id)?.event_start;
      const anchor=recurrenceAnchorMs(task);
      if(anchor!==null && task.recurrence?.independent && (!event?.at || anchor+86400000<=Date.parse(event.at)))
        return {point:{at:new Date(anchor).toISOString(),precision:"date"},kind:"当日完成"};
      if(event?.at)return {point:event,kind:"原日程开始"};
    }
    return {point:null,kind:""};
  }

  function priorityClock(point,kind,now){
    if(!point?.at || !Number.isFinite(Date.parse(point.at)))return ["时间待补","点击查看并补充时间"];
    const date=new Date(point.at),diff=date-now;
    const label=(date.getFullYear()!==now.getFullYear()?date.getFullYear()+"年":"")+fmtDay(date);
    if(point.precision==="date"){
      const days=Math.round((startOfDay(date)-startOfDay(now))/86400000);
      return [days>0?"还有 "+days+" 天":days===0?"今天":"已过 "+(-days)+" 天",label+" · "+kind];
    }
    const prefix=diff>0?"距"+kind+" ":kind==="截止"?"已逾期 ":"已开始 ";
    return [prefix+(Math.abs(diff)<60000?"不到 1 分钟":formatDuration(Math.abs(diff))),label+" "+fmtClock(date)];
  }

  // Preserve the exact time label for selection and assistive technology.
  // Split only the visual weight of the numbers, never the deadline calculation.
  function priorityItems(tasks) {
    const byId=new Map(tasks.map(t=>[t.id,t]));
    const items=tasks.filter(t=>t.starred && t.user_status==="open" && !seriesHidden(t))
      .map(task=>({task,...priorityPoint(task,byId)}));
    const time=p=>p.point?.at?Date.parse(p.point.at):Infinity;
    return items.sort((a,b)=>time(a)-time(b));
  }

  function buildTaskCard(task) {
    const status = task.user_status !== "open" ? task.user_status : task.display_status;
    const article = el("article", {
      class: "task-card",
      "data-status": status,
      "data-task-id": task.id,
      "aria-label": `${task.title}（${status}）`,
    });
    if (monthView.target === task.id) {
      const back = el("button", {type:"button", class:"month-back"}, monthView.fromOverview ? "‹  返回概览" : "‹  返回 " + (monthView.date.getMonth()+1) + " 月日历");
      back.onclick = monthView.fromOverview ? showWork : openMonth;
      article.append(back);
      article.classList.add("month-target");
    }
    const top = el("div", { class: "task-card__top" });
    const tags = el("div", { class: "task-tags" });
    if (task.user_status === selectionStatus()) {
      const pick = el("input", {
        type: "checkbox",
        class: "task-select",
        "aria-label": `选择：${task.title}`,
        dataset: { selectTask: task.id },
      });
      pick.checked = state.selectedTasks.has(task.id);
      tags.append(pick);
    }
    const pastEvent = status === "event" && primaryTimestamp(task) < startOfDay().getTime();
    tags.append(starButton(task), categorySelect(task));
    if(status!=="event" || pastEvent) tags.append(pastEvent ? el("span", { class: "task-tag task-tag--done" }, "过往日程") : statusTag(status, task));
    if (task.deadline?.manual && !task.prep_for) tags.append(el("span", { class: "task-tag task-tag--confirmed" }, "手动截止时间"));
    if (task.recurrence_label) {
      const independentDaily = task.recurrence?.independent === true;
      const seriesHint = independentDaily
        ? "每天一份独立待办：完成或跳过只影响当天，系列不会因一次操作而停止"
        : "完成或跳过本次会生成下一次；可暂停、设置结束日期或结束系列";
      tags.append(el("span", {
        class: "task-tag task-tag--recurring",
        title: `${seriesHint}（${task.recurrence_label}）`,
      }, `↻ ${task.recurrence_label}`));
    }
    if (task.snooze_active) tags.append(el("span", { class: "task-tag" }, "稍后至 " + fmtDateTime(task.snoozed_until)));
    if (task.prep_for) {
      tags.append(el("span", {
        class: "task-tag task-tag--prep",
        title: "由日程「" + task.prep_for.title + "」的提前准备模板生成",
      }, "提前准备 · " + task.prep_for.event_label));
    }
    if (task.study_credit_task?.mode === "counted") {
      tags.append(el("span", {
        class: "task-tag task-tag--prep",
        title: "完成这次准备会把实际分钟计入「" + task.study_credit_task.event_title + "」的总复习进度，每次只计一次",
      }, "计入总复习" + (task.study_credit_task.credited_minutes
        ? " · 已记 " + task.study_credit_task.credited_minutes + " 分钟" : "")));
    }
    if (task.user_status === "open" && task.ai_status === "needs_review" && task.review_confirmed && ["must_do", "event"].includes(task.display_status)) {
      tags.append(el("span", { class: "task-tag task-tag--confirmed" }, "已人工确认"));
    }
    if (task.user_status === "open" && task.display_status === "must_do" && !task.prep_for && task.deadline && task.deadline.at && task.deadline.precision !== "date") {
      const counter = countdownFor(task.deadline);
      if (counter) {
        tags.append(
          el("span", {
            class: `countdown${counter.overdue ? " is-overdue" : ""}`,
            dataset: { due: task.deadline.at, precision: "datetime" },
          }, counter.text)
        );
      }
    }
    top.append(tags, buildWhen(task));
    article.append(top);

    article.append(el("h3", { class: "task-title" }, task.title));
    if (task.user_status === "open" && !pastEvent && plannerEnabled() && window.PlannerLocations) {
      const control = window.PlannerLocations.select(task.id,task.title,null,showToast);
      article.append(el("div",{class:"task-place"},el("span",{},"地点"),control));
    }
    const quote = buildCoreQuote(task);
    if (quote) article.append(quote);
    if (task.action) article.append(el("p", { class: "task-action" }, task.action));
    const steps = Array.isArray(task.steps) ? task.steps.filter(Boolean) : [];
    if (steps.length) {
      const isSameAsAction = steps.length === 1 && normalizeText(steps[0]) === normalizeText(task.action);
      if (!isSameAsAction) {
        const list = el("ol", { class: "task-steps" });
        steps.forEach((step) => list.append(el("li", {}, step)));
        article.append(list);
      }
    }
    if (task.relevance_reason) {
      const why = el("p", { class: "task-why" });
      why.append(el("strong", {}, "为什么给你看"), document.createTextNode(task.relevance_reason));
      article.append(why);
    }
    if (task.user_status === "open" && task.display_status === "needs_review") {
      const reasons = task.review_reasons.length
        ? task.review_reasons.join("；")
        : "模型判断相关性或时间还不够确定。";
      const box = el("div", { class: "review-reasons" });
      box.append(el("strong", {}, "需核对："), document.createTextNode(reasons));
      article.append(box);
    }
    if (task.uncertainties.length && task.display_status !== "needs_review") {
      article.append(el("p", { class: "task-note" }, `说明：${task.uncertainties.join("；")}`));
    }
    if (task.user_status === "open" && !pastEvent && (task.prep_for || task.plan?.at || task.deadline?.at || task.event_start?.at)) {
      const plan = task.plan || {};
      const info = task.plan_info || {};
      const pendingPlan = plan.at || Boolean(task.prep_for) || Date.parse(info.limit) > Date.now();
      const row = el("div",{class:"plan-line"});
      if (task.prep_for) {
        const estimate = prepEstimatedMinutes(task);
        row.append(el("span",{class:"plan-official"}, estimate
          ? `提前准备 · 按估时 ${estimate} 分钟 · 无需截止时间`
          : "提前准备 · 按估时安排 · 无需截止时间"));
        const bound = prepBoundText(task);
        if (bound) row.append(el("span", { class: "plan-official" }, bound));
      }
      const times = [];
      if (task.deadline?.at && !task.prep_for) times.push("官方截止 " + briefTime(task.deadline));
      if (task.event_start?.at) times.push("日程开始 " + briefTime(task.event_start));
      if (plan.at || times.length > 1) row.append(el("span",{class:"plan-official"},times.join("  ·  ")));
      if (plan.work) row.append(el("strong",{},"已完成 "+plan.work.done+" / "+plan.work.total+" 分钟 · 实际投入 "+plan.work.spent+" 分钟"));
      if (plan.at) {
        if (plan.study) {
          const upcoming = plan.study.parts.find(p => Date.parse(p.at)+p.minutes*60000>Date.now());
          row.append(el("strong", {}, "已准备 " + plan.study.done + " / " + plan.minutes + " 分钟" +
            (upcoming ? " · 下次 " + fmtDateTime(upcoming.at) : "")));
        } else row.append(el("strong", {}, "我的计划 " + briefTime(plan) + (plan.minutes ? " · 预计 " + plan.minutes + " 分钟" : "")));
        if (!plan.study && task.study_credit?.credited) {
          row.append(el("strong", {}, `总复习已准备 ${task.study_credit.done} / ${task.study_credit.total} 分钟 · 每日准备已计入 ${task.study_credit.credited} 分钟`));
        }
        if (plan.segments?.length > 1) {
          const details = el("details", {class:"planner-task-parts"},
            el("summary", {}, "查看全部 " + plan.segments.length + " 段 · 共 " +
              plan.segments.reduce((n,p)=>n+p.minutes,0) + " 分钟"));
          for (const p of plan.segments) details.append(el("div",{},fmtDateTime(p.at)+" · "+p.minutes+" 分钟"+(p.result?" · "+({complete:"完成",partial:"部分完成",skip:"跳过",delay:"延后"})[p.result]:"")+(p.location?" · "+p.location:"")));
          row.append(details);
        }
        if (!plan.segments && !plan.study && info.latest) row.append(el("span", {}, "最晚建议开始 " + fmtDateTime(info.latest)));
        if (info.conflict) row.append(el("strong",{class:"plan-error"},"正式时间已变，请调整计划"));
      }
      if (pendingPlan && (plannerEnabled() || plan.at)) {
        const eventPlan = task.display_status === "event";
        const prepTask = Boolean(task.prep_for);
        const edit = el("button",{type:"button",class:"btn btn-outline btn-compact",dataset:{planTask:task.id}},
          eventPlan ? (plan.at ? "调整分钟计划" : "设置分钟计划")
            : (plan.at ? "调整计划" : (task.deadline?.at || prepTask) ? "安排个人计划" : "安排提前准备"));
        if (eventPlan) edit.title = "按分钟设置准备开始时间和总时长；独立的准备清单请用下方「提前准备」。";
        edit.onclick = () => openPlan(task);
        row.append(edit);
      }
      if (row.childElementCount) article.append(row);
    }
    const eventPrepPanel = buildEventPrepPanel(task);
    if (eventPrepPanel) article.append(eventPrepPanel);
    for (const link of task.related || []) {
      const text=link.conflict ? "时间不一致，请核对 · " + link.name + " " + fmtDateTime(link.at) : "相同通知原文 · " + link.name;
      const info=el("details",{class:"proof"},el("summary",{},text));
      const other=state.data.tasks.find(t=>t.id===link.id);
      if (other) info.append(el("div",{class:"proof__body"},other.title,buildProof(other)));
      article.append(info);
    }
    article.append(buildProof(task));
    const history = buildHistory(task);
    if (history) article.append(history);

    if (pastEvent && task.recurrence) {
      article.append(el("p", { class: "task-note" },
        "这条重复日程的日期已过，尚未记完成。补完成或跳过本次都会顺延到下一个未来日期。"));
      const missedActions = el("div", { class: "task-actions" });
      missedActions.append(el("button", {
        class: "btn btn-primary",
        type: "button",
        dataset: { action: "done" },
        "aria-label": `补完成并顺延：${task.title}`,
      }, "补完成并顺延"));
      missedActions.append(el("button", {
        class: "btn btn-outline",
        type: "button",
        dataset: { action: "dismiss" },
        "aria-label": `跳过本次并顺延：${task.title}`,
      }, "跳过本次"));
      missedActions.append(el("button", {
        class: "btn btn-subtle",
        type: "button",
        dataset: { action: "edit-task" },
        "aria-label": `编辑：${task.title}`,
      }, "编辑"));
      appendSeriesButtons(missedActions, task);
      article.append(missedActions);
      compactTaskCard(article);
      return article;
    }
    if (task.user_status !== "open") {
      const handledAt = task.completed_at || task.updated_at;
      const meta = el("div", { class: "completed-meta" }, `完成于 ${fmtDateTime(handledAt)}`);
      const actions = el("div", { class: "task-actions" });
      actions.append(el("button", {
        class: "btn btn-outline",
        type: "button",
        dataset: { action: "reopen" },
        "aria-label": `恢复为待办：${task.title}`,
      }, "恢复为待办"));
      article.append(meta, actions);
      compactTaskCard(article);
      return article;
    }

    const actions = el("div", { class: "task-actions" });
    const hasTime = Boolean((task.deadline && task.deadline.at) || (task.event_start && task.event_start.at));
    const needsConfirmation = task.display_status === "needs_review" && !task.review_confirmed;
    if (needsConfirmation) {
      actions.append(el("button", {
        class: "btn btn-confirm",
        type: "button",
        dataset: { action: hasTime ? "confirm" : "edit-task" },
        "aria-label": (hasTime ? "确认需要处理" : "补充时间") + "：" + task.title,
      }, hasTime ? "确认" : "补充时间"));
    }
    actions.append(el("button", {
      class: "btn btn-primary",
      type: "button",
      dataset: { action: "done" },
      "aria-label": `${task.display_status === "event" ? "完成日程" : "完成"}：${task.title}`,
    }, task.display_status === "event" ? "完成日程" : "完成"));
    actions.append(el("button", {
      class: "btn btn-outline",
      type: "button",
      dataset: { action: task.snooze_active ? "unsnooze" : "snooze" },
      title: task.snooze_active ? "立即恢复" : "可选短时或自定义稍后；不会跳过下一段计划或正式时间前的提醒",
      "aria-label": task.snooze_active ? "取消稍后" : `稍后：${task.title}`,
    }, task.snooze_active ? "取消稍后" : "稍后"));
    if (!needsConfirmation || hasTime) actions.append(el("button", {
      class: "btn btn-subtle",
      type: "button",
      dataset: { action: "edit-task" },
      "aria-label": `编辑：${task.title}`,
    }, "编辑"));
    actions.append(el("button", {
      class: "btn btn-subtle push-right",
      type: "button",
      dataset: { action: "dismiss" },
      "aria-label": (task.recurrence ? "跳过本次" : "忽略") + " " + task.title,
    }, task.recurrence ? "跳过本次" : "忽略"));
    appendSeriesButtons(actions, task);
    article.append(actions);
    compactTaskCard(article);
    return article;
  }

  function buildCoreQuote(task) {
    const quote = (task.evidence || []).map((entry) => entry.quote || "").find(Boolean) || "";
    if (!quote || quote.trim() === task.title.trim()) return null;
    return el("p", { class: "task-core-quote", title: quote }, quote);
  }

  function compactTaskCard(article) {
    const front = ".month-back, .task-card__top, .task-title, .task-place, .task-core-quote, .completed-meta, .task-actions";
    const extras = [...article.children].filter(child => !child.matches(front));
    const series = article.querySelector(".task-actions > .series-actions");
    if (series) extras.unshift(series);
    if (!extras.length) return;
    const more = el("details", { class: "task-more" });
    more.append(el("summary", {}, "详情 / 更多"));
    for (const node of extras) more.append(node);
    more.addEventListener("toggle", () => article.classList.toggle("is-expanded", more.open));
    article.append(more);
  }

  function appendSeriesButtons(actions, task) {
    if (!task.recurrence) return;
    const row = el("div", { class: "series-actions" });
    row.append(el("button", {
      class: "btn btn-subtle btn-compact",
      type: "button",
      dataset: { action: "pause-series" },
      title: "暂停后不再自动生成新的事项；现有未办会隐藏，可继续系列或恢复",
      "aria-label": `暂停系列：${task.title}`,
    }, "暂停系列"));
    row.append(el("button", {
      class: "btn btn-subtle btn-compact",
      type: "button",
      dataset: { action: "end-date" },
      title: "设置含当天的结束日期（例如 2027-01-05）或清除",
      "aria-label": `结束日期：${task.title}`,
    }, "结束日期"));
    row.append(el("button", {
      class: "btn btn-subtle btn-compact",
      type: "button",
      dataset: { action: "end-series" },
      title: "结束系列后不再生成；未完成项隐藏，可撤销或恢复系列",
      "aria-label": `结束系列：${task.title}`,
    }, "结束系列"));
    actions.append(row);
  }

  function emptyState(mark, title, text, variant = "") {
    const box = el("div", { class: `empty${variant ? ` empty--${variant}` : ""}` });
    box.append(el("div", { class: "empty__mark", "aria-hidden": "true" }, mark));
    box.append(el("h2", {}, title), el("p", {}, text));
    return box;
  }

  function groupHeading(text) {
    return el("div", { class: "group-heading" }, text);
  }

  function hasActiveFilters() {
    const f = state.filters;
    return Boolean(f.query.trim() || f.source || f.category || f.kind || state.timeRange !== "all");
  }

  function taskMatchesFilters(task, filters, now = new Date()) {
    if (task.user_status === "dismissed") return false;
    const f = filters;
    if (f.kind === "events") {
      // Completion replaces display_status; the original event and its date remain.
      if (!Number.isFinite(Date.parse(task.event_start?.at))) return false;
      if (task.display_status !== "event" && task.ai_status !== "event" && task.deadline?.at) return false;
    }
    if (f.kind === "recurring" && !task.recurrence) return false;
    if(f.category && task.category!==f.category)return false;
    const query = f.query.trim().toLowerCase();
    if (query) {
      const evidenceText = Array.isArray(task.evidence)
        ? task.evidence.map((entry) => `${entry.quote || ""} ${entry.conversation_name || ""} ${entry.sender_name || ""}`).join(" ")
        : "";
      const haystack = [
        task.title, task.action, ...(Array.isArray(task.steps) ? task.steps : []),
        task.relevance_reason, ...(Array.isArray(task.uncertainties) ? task.uncertainties : []),
        task.recurrence_label || "", evidenceText,
      ].join(" ").toLowerCase();
      if (!query.split(/\s+/).every((part) => haystack.includes(part))) return false;
    }
    if (f.source && !(Array.isArray(task.evidence) && task.evidence.some((entry) => entry.platform === f.source))) return false;
    const ts = primaryTimestamp(task);
    const finite = Number.isFinite(ts);
    if (f.status === "open" && task.user_status !== "open") return false;
    if (f.status === "review" && !(task.user_status === "open" && task.display_status === "needs_review")) return false;
    if (f.status === "overdue" && !(task.user_status === "open" && task.display_status === "must_do" && finite && ts < now.getTime())) return false;
    if (f.status === "done" && task.user_status !== "done") return false;
    if (f.time) {
      const prepToday = !finite && prepVisibleToday(task, now);
      if (!finite && !prepToday) return false;
      const when = new Date(ts);
      const todayStart = startOfDay(now).getTime();
      const times = [ts, Date.parse(task.event_start?.at), Date.parse(task.deadline?.at)];
      if (!task.plan_info?.conflict) times.push(Date.parse(nextPlanAt(task)));
      if (prepToday) times.push(now.getTime());
      if (f.time === "today" && !times.some(t => sameDay(new Date(t), now))) return false;
      if (f.time === "week" && !times.some(t => t >= todayStart && t <= endOfDay(addDays(now, 6)).getTime())) return false;
      if (f.time === "past" && ts >= todayStart) return false;
    }
    return true;
  }

  function filteredTasks(tasks, now = new Date()) {
    const result = tasks.filter(task => taskMatchesView(task, state.timeRange, state.statusView, now));
    const rank = (task) => task.user_status === "open" ? 0 : task.user_status === "done" ? 1 : 2;
    return result.sort((a, b) => rank(a) - rank(b)
      || (rank(a) === 0 ? primaryTimestamp(a) - primaryTimestamp(b) : handlesTime(b) - handlesTime(a))
      || a.title.localeCompare(b.title, "zh-CN"));
  }

  function syncFilterInputs() {
    els.taskSearch.value = state.filters.query;
    els.filterSource.value = state.filters.source;
    $("task-range").value = state.timeRange;
    $("category-filters").value = state.filters.category || "";
    $("task-kind").value = state.filters.kind || "";
    els.clearFilters.hidden = !hasActiveFilters();
  }

  function clearFilters() {
    state.timeRange = "all";
    state.archivePage = 0;
    state.filters = { query: "", source: "" };
    syncFilterInputs();
    state.signature = "";
    renderAll();
  }

  function tabTaskCount(buckets, tab) {
    if (tab === "today") return buckets.mustToday.length + buckets.plannedToday.length + buckets.todayEvents.length;
    if (tab === "done") return buckets.done.length;
    return (buckets[tab] || []).length;
  }

  function renderTaskList(buckets, data) {
    const list = els.taskList;
    collectOpenProofs();
    list.replaceChildren();
    if (!data) {
      list.append(el("div", { class: "loading" }, state.connectionError ? "无法读取本地事务，正在等待后台恢复…" : "正在读取事务…"));
      return;
    }
    const addCards = (items) => items.forEach((task) => list.append(buildTaskCard(task)));
    const now = buckets.now || new Date();
    const shown = filteredTasks(data.tasks, now);
    $("task-mast-title").textContent = STATUS_LABELS[state.statusView];
    $("task-mast-total").textContent = String(shown.length).padStart(2, "0") + " 项";
    els.filterSummary.hidden = !hasActiveFilters();
    if (hasActiveFilters()) {
      const labels = ["category-filters", "filter-source", "task-kind"]
        .filter(id => $(id).value).map(id => $(id).selectedOptions[0].text);
      els.filterSummary.textContent = [...labels, shown.length + " 项"].join(" · ");
    }
    if (!shown.length) {
      const empty = {all:"暂无任务", open:"暂无未完成任务", review:"没有需要确认的任务",
        overdue:"没有逾期任务", done:"还没有已完成的任务"};
      const title = hasActiveFilters() ? "没有符合筛选条件的任务" : empty[state.statusView];
      list.append(emptyState("○", title, hasActiveFilters() ? "试试更换日期或清除筛选。" : ""));
      return;
    }
    const groupEvents = state.filters.kind === "events";
    if (groupEvents) shown.sort((a,b) => Date.parse(a.event_start.at) - Date.parse(b.event_start.at));
    const pageSize = state.statusView === "done" ? 50 : shown.length;
    const pageCount = Math.ceil(shown.length / pageSize);
    const page = Math.max(0, Math.min(state.archivePage || 0, pageCount - 1));
    const items = shown.slice(page * pageSize, (page + 1) * pageSize);
    if (groupEvents) {
      const groups = new Map();
      for (const task of items) {
        const start = new Date(task.event_start.at);
        const key = `${start.getFullYear()}-${start.getMonth()}-${start.getDate()}`;
        if (!groups.has(key)) groups.set(key, { date: start, items: [] });
        groups.get(key).items.push(task);
      }
      for (const group of groups.values()) {
        const isToday = sameDay(group.date, now);
        const label = `${isToday ? "今天 · " : ""}${fmtDayWithWeek(group.date)}`;
        list.append(groupHeading(label));
        addCards(group.items);
      }
    } else {
      addCards(items);
    }
    if (pageCount > 1) {
      const nav = el("div", { class: "brief-foot" });
      for (const step of [-1, 1]) {
        const btn = el("button", { type: "button", class: "btn btn-outline",
          disabled: page + step < 0 || page + step >= pageCount }, step < 0 ? "上一页" : "下一页");
        btn.onclick = () => { state.archivePage = page + step; renderAll(); els.taskList.scrollIntoView(); };
        nav.append(btn);
        if (step < 0) nav.append(el("span", {}, `第 ${page + 1} / ${pageCount} 页`));
      }
      list.append(nav);
    }
  }

  function collectOpenProofs() {
    const open = new Set();
    els.taskList.querySelectorAll(".proof[open]:not(.history):not(.plan-box)").forEach((details) => {
      const card = details.closest("[data-task-id]");
      if (card) open.add(card.dataset.taskId);
    });
    state.openProofs = open;
  }

  async function loadHistory(taskId) {
    if (state.historyCache.has(taskId) || state.historyLoading.has(taskId)) return;
    state.historyLoading.add(taskId);
    try {
      const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/history`, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      const task = state.data?.tasks.find((entry) => entry.id === taskId);
      if (task) state.historyCache.set(taskId, {
        updatedAt: task.updated_at,
        history: Array.isArray(payload.history) ? payload.history : [],
      });
      renderAll();
    } catch (error) {
      showToast("加载修改记录失败：" + (error.message || "请稍后重试"), { error: true });
    } finally {
      state.historyLoading.delete(taskId);
    }
  }

  function ensureOpenHistoriesLoaded() {
    for (const taskId of state.openHistories) {
      if (!state.historyCache.has(taskId)) loadHistory(taskId);
    }
  }

  // <bulk-selection-logic>
  // Ordinary selection stays on the rendered page. An explicit archive
  // selection uses a fixed set of IDs limited to the current filter.
  function pruneSelectionToVisible(selected, visibleIds) {
    const visible = new Set(visibleIds);
    for (const id of [...selected]) {
      if (!visible.has(id)) selected.delete(id);
    }
    return selected;
  }

  function selectAllVisible(selected, visibleIds) {
    pruneSelectionToVisible(selected, visibleIds);
    for (const id of new Set(visibleIds)) selected.add(id);
    return selected;
  }

  function visibleSelectedIds(selected, visibleIds) {
    const visible = new Set(visibleIds);
    return [...selected].filter((id) => visible.has(id));
  }
  // </bulk-selection-logic>

  function renderedSelectableIds() {
    return [...els.taskList.querySelectorAll("input[data-select-task]")]
      .map((box) => box.dataset.selectTask)
      .filter(Boolean);
  }

  function selectionStatus() {
    return state.statusView === "done" ? "done" : "open";
  }

  const ARCHIVE_BULK_LIMIT = 500;

  function archiveScope() {
    return JSON.stringify([state.timeRange, state.filters]);
  }

  function acrossArchivePages() {
    return state.statusView === "done" && state.archiveSelectionScope === archiveScope();
  }

  function matchingDoneTasks() {
    const now = new Date();
    return (state.data?.tasks || []).filter(task => taskMatchesView(task, state.timeRange, "done", now));
  }

  function selectedBulkTasks(matches) {
    if (!state.data) return [];
    if (acrossArchivePages()) {
      return (matches || matchingDoneTasks()).filter(task => state.selectedTasks.has(task.id));
    }
    const visibleSelected = new Set(
      visibleSelectedIds(state.selectedTasks, renderedSelectableIds())
    );
    return state.data.tasks.filter((task) =>
      task.user_status === selectionStatus() && !seriesHidden(task) && visibleSelected.has(task.id)
    );
  }

  function renderBulkBar(archiveMatches) {
    const completed = selectionStatus() === "done";
    const matches = archiveMatches ?? (completed ? matchingDoneTasks() : []);
    const selected = selectedBulkTasks(matches);
    const selectable = renderedSelectableIds();
    const cancel = completed && selectable.length > 0 && selectable.every(id => state.selectedTasks.has(id));
    const all = els.bulkAllDone;
    const overLimit = matches.length > ARCHIVE_BULK_LIMIT;
    if (!selected.length) state.archiveSelectionScope = null;
    els.bulkBar.hidden = selected.length === 0;
    els.bulkSelectAll.hidden = !selectable.length;
    const paged = completed && matches.length > selectable.length;
    const offerAll = paged && !selected.length && !overLimit;
    const holder = offerAll ? els.taskFilters.querySelector(".task-filter-note") : els.bulkBar;
    const label = all.parentElement;
    if (label.parentElement !== holder) holder.prepend(label);
    label.querySelector("span").textContent = offerAll ? `全选，共 ${matches.length} 项（含其他页）` : "全选";
    label.hidden = !completed;
    all.checked = !!selected.length && selected.length === matches.length;
    all.indeterminate = completed && selected.length > 0 && !all.checked;
    all.disabled = state.bulkBusy || overLimit;
    all.setAttribute("aria-describedby", overLimit ? "bulk-count bulk-limit" : "bulk-count");
    all.parentElement.title = all.checked ? "取消全部选择" : "选择筛选范围内的全部已完成任务（含其他页）";
    $("bulk-limit").hidden = !overLimit;
    const scope = acrossArchivePages() ? "跨页已选" : "已选";
    els.bulkCount.textContent = completed ? `${scope} ${selected.length} / ${matches.length} 项` : `已选 ${selected.length} 项`;
    els.bulkSelectAll.disabled = state.bulkBusy;
    els.bulkSelectAll.classList.toggle("archive-picker", completed);
    els.bulkSelectAll.textContent = cancel ? (paged ? "取消本页" : "取消全选")
      : completed ? (paged ? "全选本页" : "全选") : "全选当前";
    els.bulkSelectAll.title = cancel ? "取消本页选择" : completed ? "选择本页已完成任务" : "选择当前列表中的未完成任务";
    if (completed) els.bulkSelectAll.setAttribute("aria-pressed", String(cancel));
    else els.bulkSelectAll.removeAttribute("aria-pressed");
    for (const button of els.bulkBar.querySelectorAll("button")) {
      const isArchiveAction = button === els.bulkClearDone || button === els.bulkRestoreDone;
      button.hidden = completed !== isArchiveAction;
      button.disabled = state.bulkBusy || button.hidden || !selected.length;
    }
  }

  async function runBulkAction(action) {
    if (state.bulkBusy) return;
    const completedAction = ["clear_done", "restore_done"].includes(action);
    if (completedAction !== (selectionStatus() === "done")) return;
    const ids = selectedBulkTasks().map((task) => task.id);
    if (!ids.length) return;
    state.bulkBusy = true;
    renderBulkBar();
    try {
      const body = { ids, action };
      let result;
      try {
        result = await postJson("/api/tasks/bulk", body);
      } catch (err) {
        if (err.payload?.code !== "prep_disposition_required") throw err;
        const disposition = await askPrepDisposition(err.payload.prep);
        if (!disposition) return;
        body.prep_disposition = disposition;
        result = await postJson("/api/tasks/bulk", body);
      }
      state.selectedTasks.clear();
      state.signature = "";
      await refreshState();
      const verb = { done:"完成", dismissed:"忽略", clear_done:"清理", restore_done:"还原" }[action];
      showToast(`已${verb} ${ids.length} 项任务`, result.undo ? {
        undo: async () => {
          await postJson("/api/tasks/bulk", { ids, action: "undo", undo: result.undo });
          for (const prepId of result.prep_task_ids || []) {
            await postJson(`/api/tasks/${encodeURIComponent(prepId)}/status`, { status: "open" });
          }
          showToast("已撤销批量操作");
          state.signature = "";
          await refreshState();
        },
      } : {});
    } finally {
      state.bulkBusy = false;
      renderBulkBar();
    }
  }

  // ── settings dialog ───────────────────────────────────────────────────────
  function reliabilityRows(r) {
    if (!r) return [];
    const sum=k=>Object.values(r.months).reduce((a,m)=>a+(m[k]||0),0);
    const ratio=(a,b)=>sum(b) ? (100*sum(a)/sum(b)).toFixed(1)+"%（"+sum(a)+"/"+sum(b)+"）" : "暂无样本";
    return [["近12个月群处理成功率",ratio("ok","attempts")],
      ["仅恢复旧记录",sum("restored")+" 群次"],
      ["等待分析",r.pending+" 条"],["本地补提 / 人工改期",r.risks+" 条 / "+r.manual_dates+" 次"],
      ["跨群关联",r.linked+" 件未完成事项"],
      ["提醒命令成功率",ratio("delivered","notifications")],
      ["自动备份验证通过率",ratio("verified","backups")]];
  }

  function kvList(pairs) {
    const dl = el("dl", { class: "kv" });
    for (const [label, value] of pairs) {
      if (value === null || value === undefined || value === "") continue;
      dl.append(el("dt", {}, label), el("dd", {}, value instanceof Node ? value : String(value)));
    }
    return dl;
  }

  function settingsSection(title, ...children) {
    const section = el("section", { class: "settings-section" });
    section.append(el("h3", {}, title));
    appendChildren(section, children);
    return section;
  }

  function formatNumber(value) {
    return Number(value || 0).toLocaleString("zh-CN");
  }

  function formatBytes(value) {
    const bytes = Number(value || 0);
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  async function loadBackups() {
    if (state.backupsLoading) return;
    state.backupsLoading = true;
    try {
      const response = await fetch("/api/backups", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      state.rotationAlert=payload.alert;
      state.backups = Array.isArray(payload.backups) ? payload.backups : [];
    } catch (error) {
      state.backups = [];
      showToast("读取备份列表失败：" + (error.message || "请稍后重试"), { error: true });
    } finally {
      state.backupsLoading = false;
      if (els.settingsDialog.open && !settingsIsEditing()) renderSettings();
    }
  }

  async function createBackupFromUI(button) {
    button.disabled = true;
    try {
      const result = await postJson("/api/backups/create", {});
      showToast(`已创建备份：${result.backup}`);
      state.backups = null;
      await loadBackups();
    } catch (error) {
      showToast(error.message || "备份失败", { error: true });
      button.disabled = false;
    }
  }

  async function restoreBackupFromUI(button, name) {
    if (!window.confirm(`恢复备份「${name}」？\n当前数据会先自动备份一份，然后再替换为这个备份里的内容。`)) return;
    button.disabled = true;
    try {
      const result = await postJson("/api/backups/restore", { name });
      showToast(`已恢复备份；恢复前的数据保存在 ${result.safety_backup}`);
      state.signature = "";
      state.etag = null;
      state.historyCache.clear();
      state.openHistories.clear();
      state.selectedTasks.clear();
      await refreshState();
      await loadBackups();
    } catch (error) {
      showToast(error.message || "恢复备份失败", { error: true });
      button.disabled = false;
    }
  }

  async function copyDiagnostics(button) {
    button.disabled = true;
    try {
      const response = await fetch("/api/diagnostics", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      const text = JSON.stringify(payload, null, 2);
      try {
        await navigator.clipboard.writeText(text);
        showToast("诊断信息已复制（不含 API 密钥和原文内容）");
      } catch (clipboardError) {
        window.prompt("复制下面的诊断信息：", text);
      }
      button.disabled = false;
    } catch (error) {
      showToast("读取诊断信息失败：" + (error.message || "请稍后重试"), { error: true });
      button.disabled = false;
    }
  }

  async function importProfileFromFile() {
    const input = els.profileFile;
    const file = input && input.files && input.files[0];
    if (!file) return;
    const message = $("profile-import-message");
    const setMessage = (text) => { if (message) message.textContent = text; };
    if (file.size > 512 * 1024) {
      setMessage("档案文件过大（最多 512KB）");
      input.value = "";
      return;
    }
    let profile;
    try {
      profile = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
    } catch (error) {
      setMessage("这个文件不是合法 JSON：" + (error.message || "解析失败"));
      input.value = "";
      return;
    }
    setMessage("正在导入用户档案…");
    try {
      const result = await postJson("/api/profile/import", profile);
      showToast(`已导入用户档案：${result.profile_name}`);
      state.etag = null;
      state.signature = "";
      await refreshState();
      if (els.settingsDialog.open && !settingsIsEditing()) renderSettings();
    } catch (error) {
      setMessage(error.message || "用户档案导入失败");
      showToast(error.message || "用户档案导入失败", { error: true });
    } finally {
      input.value = "";
    }
  }

  async function saveModelSettings(event) {
    event.preventDefault();
    const provider = $("llm-provider")?.value || "deepseek";
    const base = $("llm-base-url")?.value.trim() || "";
    const keyInput = $("llm-api-key");
    const modelInput = $("llm-model");
    const message = $("llm-settings-message");
    const button = $("llm-settings-save");
    if (!keyInput || !modelInput) return;
    const key = keyInput.value.trim();
    const model = modelInput.value.trim();
    if (!model) {
      if (message) message.textContent = "请先获取并选择模型，或手动填写模型名";
      return;
    }
    if (provider === "custom" && !base) {
      if (message) message.textContent = "请先填写自定义供应商的 Base URL";
      return;
    }
    state.settingsBusy = true;
    if (button) button.disabled = true;
    if (message) message.textContent = "正在保存模型设置…";
    try {
      const body = { provider, model, base_url: base };
      if (key) body.api_key = key;
      const result = await postJson("/api/settings/model", body);
      keyInput.value = "";
      showToast(`已应用 ${result.model}（${result.provider}）`);
      state.etag = null;
      state.signature = "";
      await refreshState();
      if (els.settingsDialog.open) {
        renderSettings();
        els.settingsDialog.scrollTop = 0;
      }
    } catch (error) {
      if (message) message.textContent = error.message || "模型设置保存失败";
      showToast(error.message || "模型设置保存失败", { error: true });
    } finally {
      state.settingsBusy = false;
      if (button) button.disabled = false;
    }
  }

  function reminderSettings(reminders) {
    const wrap = el("section",{class:"settings-section reminder-editor"});
    const toggle = el("input",{type:"checkbox",id:"reminder-master"});
    toggle.checked = reminders.enabled !== false;
    const status = el("span",{role:"status",class:"reminder-status"});
    toggle.onchange = async () => {
      const enabled = toggle.checked;
      toggle.disabled = true;
      state.settingsBusy = true;
      try {
        await postJson("/api/reminders/toggle",{enabled});
        state.data.reminders.enabled = enabled;
        state.preferenceRevision++;
        state.etag = null;
        status.textContent = enabled ? "已开启" : "已关闭";
      } catch (error) {
        toggle.checked = !enabled;
        status.textContent = error.message;
      } finally {
        toggle.disabled = false;
        state.settingsBusy = false;
      }
    };
    wrap.append(el("div",{class:"pref-row"},el("label",{class:"help-field"},toggle,"开启到期提醒"),status));
    if (!reminders.schedule) return wrap;
    const form = el("form",{id:"reminder-form"});
    const rule = reminders.schedule;
    const controls = {};
    function control(key,type,value,attrs={}) {
      const node = el("input",{type,id:"reminder-"+key,name:key,...attrs});
      if (type === "checkbox") node.checked = value;
      else node.value = value;
      controls[key] = node;
      return node;
    }
    function number(key,value,label,min,max) {
      return control(key,"number",value,{required:true,min,max,step:1,"aria-label":label});
    }
    function lead(key,value,label,min=1) {
      const factor = value && value % 60 === 0 ? 60 : 1;
      const n = number(key,value/factor,label,min,10080);
      const unit = el("select",{"aria-label":label+"单位",name:key+"-unit"},
        el("option",{value:1},"分钟"),el("option",{value:60},"小时"));
      unit.value = String(factor);
      controls[key+"-unit"] = unit;
      const limits = () => { n.max = 10080/Number(unit.value); };
      limits();
      unit.onchange = limits;
      return el("div",{class:"time-pair"},n,unit);
    }
    function clock(key,label) {
      return control(key,"time",rule[key],{required:true,"aria-label":label});
    }
    function row(label,children,hint) {
      return el("div",{class:"pref-row","data-hint-row":true},
        el("div",{class:"help-field"},label,hint?helpButton(typeof label==="string"?label:"提醒",hint):null),
        el("div",{class:"pref-fields"},children));
    }
    function pair(key,title) {
      return row(title, [lead(key+"-first",rule[key][0],title+"首次"),el("span",{},"和"),lead(key+"-second",rule[key][1],title+"再次")],
        "提前提醒两次。第一次要更早，最多可提前 7 天。");
    }
    function switchRow(key,label,fields,hint) {
      const box = control(key,"checkbox",rule[key]);
      const result = row(el("label",{class:"help-field"},box,label),fields,hint);
      const refresh = () => {
        for (const input of result.querySelectorAll(".pref-fields input")) input.disabled = !box.checked;
      };
      box.onchange = refresh;
      refresh();
      return result;
    }
    const advanced = el("details",{class:"offline-options"},el("summary",{},"离线补发"),
      row("离线超过",[number("offline_minutes",rule.offline_minutes,"离线分钟数",1,60),"分钟"]),
      row("最多回看",[number("lookback_hours",rule.lookback_hours,"回看小时数",1,72),"小时"]));
    const save = el("button",{type:"submit",class:"btn btn-primary btn-compact",disabled:true},"保存时间");
    const reset = el("button",{type:"button",class:"btn btn-quiet btn-compact"},"恢复默认");
    const feedback = el("span",{role:"status",class:"reminder-status"});
    form.append(el("h3",{},"提前提醒"),
      pair("deadline_minutes","待办截止前"),pair("event_minutes","日程开始前"),
      row("个人计划开始前",lead("plan_minutes",rule.plan_minutes,"个人计划提前时间",0),"填 0 表示到点提醒。"),
      el("h3",{},"每日安排"),
      switchRow("digest_enabled","每日汇总",[clock("digest_time","汇总发送时间"),"汇总至次日",clock("digest_until","次日汇总截止时间")],
        "汇总发出后半小时内，有新增或变更会补发。请选择免打扰时段以外的时间。"),
      switchRow("quiet_enabled","免打扰",[clock("quiet_start","免打扰开始"),"至",clock("quiet_end","免打扰结束")],
        "可跨过午夜。免打扰结束后，错过的提醒会合并补发。"),
      advanced,el("div",{class:"reminder-save"},feedback,reset,save));
    function changed() {
      form.dataset.dirty = "true";
      save.disabled = false;
      feedback.textContent = "";
    }
    form.oninput = form.onchange = changed;
    reset.onclick = () => {
      const original = reminders.defaults;
      for (const [key,value] of Object.entries(original)) {
        const assignLead = (id,minutes) => {
          const unit=controls[id+"-unit"];
          unit.value=minutes && minutes%60===0?"60":"1";
          controls[id].value=minutes/Number(unit.value);
          unit.onchange();
        };
        if (Array.isArray(value)) {
          assignLead(key+"-first",value[0]);
          assignLead(key+"-second",value[1]);
        } else if (key==="plan_minutes") assignLead(key,value);
        else if (typeof value==="boolean") {
          controls[key].checked=value;
          controls[key].onchange();
        } else controls[key].value=value;
      }
      changed();
      feedback.textContent = "保存后生效";
    };
    form.onsubmit = async event => {
      event.preventDefault();
      const minutes = key => Number(controls[key].value)*Number(controls[key+"-unit"].value);
      const schedule = {};
      for (const [key,value] of Object.entries(rule)) {
        if (Array.isArray(value)) schedule[key]=[minutes(key+"-first"),minutes(key+"-second")];
        else if (key==="plan_minutes") schedule[key]=minutes(key);
        else if (typeof value==="boolean") schedule[key]=controls[key].checked;
        else if (typeof value==="number") schedule[key]=Number(controls[key].value);
        else schedule[key]=controls[key].value;
      }
      save.disabled = reset.disabled = true;
      form.inert = true;
      state.settingsBusy = true;
      try {
        const result = await postJson("/api/reminders/schedule",{schedule});
        state.data.reminders.schedule = result.schedule;
        state.preferenceRevision++;
        state.etag = null;
        delete form.dataset.dirty;
        feedback.textContent = "已保存";
      } catch (error) {
        feedback.textContent = error.message;
        save.disabled = false;
      } finally {
        reset.disabled = false;
        state.settingsBusy = form.inert = false;
      }
    };
    wrap.append(form);
    if (reminders.last_digest) wrap.append(el("details",{},el("summary",{},"上次合并提醒"),
      el("p",{style:"white-space:pre-wrap"},reminders.last_digest)));
    return wrap;
  }

  async function toggleAutostart(checkbox) {
    const enable = checkbox.checked;
    checkbox.disabled = true;
    const status = $("autostart-message");
    if (status) status.textContent = enable ? "正在开启开机自启…" : "正在关闭开机自启…";
    try {
      await postJson("/api/autostart", { action: enable ? "enable" : "disable" });
      state.etag = null;
      state.signature = "";
      await refreshState();
      showToast(enable ? "已开启开机自启" : "已关闭开机自启");
    } catch (error) {
      checkbox.checked = !enable;
      checkbox.disabled = false;
      const message = $("autostart-message");
      if (message) message.textContent = error.message || "开机自启设置失败";
      showToast(error.message || "开机自启设置失败", { error: true });
    }
  }

  function plannerEnabled() {
    return state.data?.desktop_preferences?.planner_enabled === true;
  }

  function plannerLocation(id) {
    return plannerEnabled() ? window.PlannerLocations?.location?.(id) || "" : "";
  }

  function applyPlannerVisibility() {
    const enabled = plannerEnabled();
    const button = $("open-planner");
    if (!enabled && activePage === "planner") showWork();
    if (button.hidden === !enabled) return;
    button.hidden = !enabled;
    window.dispatchEvent(new Event("notice-planner-visibility"));
  }

  async function saveDesktopPreference(patch, toggle) {
    const status = toggle ? null : $("desktop-prefs-message");
    if (toggle) toggle.disabled = true;
    try {
      const result = await postJson("/api/desktop/preferences", patch);
      state.preferenceRevision++;
      if (state.data) state.data.desktop_preferences = result.preferences;
      state.etag = null;
      state.signature = state.data ? buildSignature(state.data) : "";
      if (toggle) {
        renderAll();
        showToast(plannerEnabled() ? "已开启任务排程" : "已关闭任务排程，已有计划保留");
      } else {
        if (status) status.textContent = "已保存窗口与托盘设置。";
        showToast("已保存窗口与托盘设置");
      }
    } catch (error) {
      if (status) status.textContent = error.message || "保存窗口与托盘设置失败";
      showToast(error.message || "保存设置失败", { error: true });
      await refreshState();
    } finally {
      if (toggle) {
        toggle.checked = plannerEnabled();
        toggle.disabled = false;
      }
    }
  }

  function sourceStatusClass(status) {
    return status === "ok" ? "status-chip--ok" : status === "error" ? "status-chip--error" : "";
  }

  const localDialog=$("local-dialog"), localBody=$("local-body");
  $("local-close").onclick=()=>localDialog.close();
  function localButton(label,fn) {
    const b=el("button",{class:"btn btn-outline btn-compact",type:"button"},label);
    b.onclick=async e=>{
      e.stopPropagation(); b.disabled=true;
      try {await fn();} catch(error){window.alert(error.message);}
      finally {b.disabled=false;}
    };
    return b;
  }
  function feedbackOptions(id,text) {
    return ["与我无关","重复任务","时间错误","漏掉通知","需要转发","重要通知"].map(tag=>localButton(tag,async()=>{
      await postJson("/api/feedback",{id,text,tag});
      if (localDialog.open) window.alert("反馈已保存在本机，可在反馈样本中查看。");
      else showToast("反馈已保存到本机，不会更改任务");
    }));
  }
  function openLocal(title) {
    $("local-title").textContent=title;
    localBody.replaceChildren();
    if(!localDialog.open) localDialog.showModal();
    localBody.scrollTop=0;
  }
  async function showSyncLog(){
    openLocal("同步错误日志");
    const box=el("div",{},"正在读取…");
    localBody.append(box);
    try {
      const response=await fetch("/api/sync-errors",{cache:"no-store"});
      if(!response.ok) throw Error();
      const {events}=await response.json();
      box.textContent=events.length?"最近 100 条失败或未读取记录，按时间倒序排列。":"暂无失败记录。";
      for(const row of events){
        const trace=row.trace||{};
        const detail=[row.attempt ? "第 "+row.attempt+" 轮" : "",trace.stage,trace.stop,trace.read_ms ? (trace.read_ms/1000).toFixed(1)+" 秒" : "",trace.page?"第 "+trace.page+" 屏":"",trace.retries?.length?"补读 "+trace.retries.length+" 次":"",row.count?row.count+" 条":"",row.code,row.run].filter(Boolean);
        box.append(el("section",{class:"settings-section"},
          el("strong",{},row.name+" · "+fmtDateTime(row.at)),
          el("p",{},row.reason+(row.recovered?"（第二轮已恢复）":"")),
          el("small",{class:"muted"},detail.join(" · "))));
      }
    } catch { box.textContent="读取日志失败，请检查本地服务。"; }
  }
  function showInbox(){
    openLocal("提醒收件箱");
    const entries=state.data?.reminders?.inbox||[];
    if(!entries.length) localBody.append(el("p",{},"暂无提醒记录。此处显示升级后最近 200 次发送结果。"));
    for(const entry of entries){
      const card=el("section",{class:"settings-section"},
        el("strong",{},entry.title+" · "+entry.status),
        el("p",{class:"muted"},fmtDateTime(entry.at)+(entry.ok?" · 推送命令成功":" · 发送失败")),
        el("p",{class:"local-text"},entry.body));
      if(!entry.seen && entry.status!=="已处理") card.append(localButton("标为已查看",async()=>{
        await postJson("/api/inbox",{id:entry.id});
        entry.seen=true; entry.status="已查看"; await refreshState(); showInbox();
      }));
      localBody.append(card);
    }
  }
  $("box-link").onclick=showInbox;
  async function reviewLog(q="",page=0){
    const data=await postJson("/api/journal/search",{q,page});
    openLocal("消息处理与反馈");
    const input=el("input",{type:"search",placeholder:"输入群名或原文片段","aria-label":"搜索本地消息"});
    input.value=q;
    const search=localButton("搜索",()=>reviewLog(input.value.trim()));
    input.onkeydown=e=>{if(e.key==="Enter")search.click();};
    localBody.append(el("div",{class:"backup-actions"},input,search));
    const cases=el("details",{class:"settings-section"},el("summary",{},"反馈样本 · "+data.cases.length+" 条"),
      el("p",{class:"muted"},"仅本地回放重要性规则，不调用模型。时间、分工和重复问题需人工复核。"));
    cases.append(localButton("补录漏掉的通知",async()=>{
      const text=window.prompt("原文将存入本地样本，不会创建任务");
      if(text?.trim()){await postJson("/api/feedback",{tag:"漏掉通知",text});await reviewLog(q,page);}
    }));
    for(const c of data.cases) cases.append(el("details",{},el("summary",{},c.tag+" · "+c.result+" · "+(c.title||c.text.slice(0,20))),
      el("p",{class:"local-text"},c.text),localButton("删除样本",async()=>{
        if(confirm("仅删除这条本地反馈？")){await postJson("/api/feedback",{remove:c.id});await reviewLog(q,page);}
      })));
    localBody.append(cases);
    const groups=el("details",{class:"settings-section"},el("summary",{},"各群采集和分析记录"));
    for(const g of data.groups){
      const w=g.window;
      groups.append(el("details",{},el("summary",{},g.name),
        el("p",{},w.at?fmtDateTime(w.at)+" · 采集 "+w.total+"，新入库 "+w.new+"，重复 "+w.duplicates+"，媒体 "+w.media+"，过滤 "+w.filtered:"暂无采集记录"),
        g.history.map(h=>el("p",{},fmtDateTime(h.at)+" · 分析 "+h.total+" 条 · "+Object.entries(h.counts).map(([k,v])=>k+" "+v).join(" / ")))));
    }
    localBody.append(groups,el("p",{class:"muted"},"仅显示本机已入库文字。未提取事项表示本轮未生成可关联的任务，仍可人工核对。"));
    for(const row of data.records)localBody.append(el("details",{class:"settings-section"},
      el("summary",{},row.result+" · "+row.name+" · "+fmtDateTime(row.at)),
      el("p",{class:"local-text"},row.text),el("div",{class:"backup-actions"},feedbackOptions(null,row.text))));
    if(!data.records.length)localBody.append(el("p",{},"没有匹配消息"));
    localBody.append(el("div",{class:"backup-actions"},page?localButton("上一页",()=>reviewLog(q,page-1)):null,
      "第 "+(page+1)+" 页",data.more?localButton("下一页",()=>reviewLog(q,page+1)):null));
  }

  function themeOption(theme, active) {
    const mark=window.NoticeTheme.preview(theme.id) || el("span",{class:"theme-swatch","aria-hidden":"true"},
      ...["top","paper","accent","ink"].map(type=>el("span",{class:"theme-swatch__"+type})));
    return el("button", {type:"button", class:"theme-option", dataset:{themeChoice:theme.id},
      "aria-pressed":String(active),"aria-label":"切换主题 " + theme.name + "，" + theme.note},
      mark,el("span",{class:"theme-option__copy"},el("strong",{},theme.name),el("small",{},theme.note),
      el("span",{class:"theme-option__current",hidden:!active},"当前使用")));
  }

  function updateThemeOptions(){
    const api=window.NoticeTheme;
    for(const button of els.settingsContent.querySelectorAll("button[data-theme-choice]")){
      const selected=api.current()===button.dataset.themeChoice;
      button.setAttribute("aria-pressed",String(selected));
      button.querySelector(".theme-option__current").hidden=!selected;
    }
  }

  function updateMotionOptions() {
    const motion=window.NoticeMotion?.settings();
    if(!motion) return;
    const root=els.settingsContent;
    for(const button of root.querySelectorAll("[data-motion-choice]")){
      button.setAttribute("aria-pressed",String(button.dataset.motionChoice===motion.mode));
      button.disabled=motion.reduced;
    }
    const description=root.querySelector(".motion-description");
    if(description) description.textContent=motion.reduced?"系统已开启减少动态效果，当前使用静态画面。":"";
  }
  window.addEventListener("notice-motion",updateMotionOptions);
  function motionOptions(){
    const api=window.NoticeMotion;
    if(!api) return null;
    const choices=el("div",{class:"motion-options",role:"group","aria-label":"动态视觉"});
    for(const [id,label] of [["full","完整"],["light","轻量"],["static","静态"]]){
      const button=el("button",{type:"button",dataset:{motionChoice:id}},label);
      button.onclick=()=>api.choose(id);
      choices.append(button);
    }
    queueMicrotask(updateMotionOptions);
    return el("div",{class:"motion-settings"},
      el("div",{class:"motion-line"},el("div",{class:"help-field"},el("strong",{},"动态视觉"),
        helpButton("动态视觉","完整模式连续播放主视觉和转场。轻量模式降低帧率并简化转场。静态模式关闭循环动效和转场。")),choices),
      el("p",{class:"motion-description","aria-live":"polite"}));
  }

  function themeSection() {
    const api = window.NoticeTheme;
    if (!api?.THEMES) return settingsSection("界面主题",el("p",{class:"muted"},"主题未加载，请刷新后重试。"));
    const grid=el("div",{class:"theme-grid",role:"group","aria-label":"界面主题"});
    for (const theme of api.THEMES) grid.append(themeOption(theme,theme.id===api.current()));
    return settingsSection("界面主题",grid,motionOptions());
  }

  function settingsIsEditing() {
    if (!els.settingsDialog.open) return false;
    if (state.settingsBusy || $("planner-enabled")?.disabled || $("reminder-form")?.dataset.dirty) return true;
    const active = document.activeElement;
    if (!active || !els.settingsContent.contains(active)) return false;
    return ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName) || active.isContentEditable;
  }

  let llmProviderEditing = null;
  function providerBalanceText(profile) {
    if (!profile.api_key_configured) return "未配置 API Key";
    const entry = (state.providerBalances || {})[profile.id];
    if (!entry || entry.status === "loading") return "查询中…";
    if (entry.status === "ok") return entry.text;
    return entry.message || "暂不可查";
  }
  function setProviderBalanceNode(id) {
    const profile = (state.data?.settings?.provider_profiles || []).find((p) => p.id === id);
    if (!profile) return;
    for (const node of document.querySelectorAll("[data-provider-balance]")) {
      if (node.dataset.providerBalance !== id) continue;
      node.textContent = providerBalanceText(profile);
    }
  }
  async function refreshProviderBalance(id) {
    state.providerBalances = state.providerBalances || {};
    if (state.providerBalances[id]?.status === "loading") return;
    state.providerBalances[id] = {status: "loading"};
    setProviderBalanceNode(id);
    try {
      const result = await postJson("/api/settings/providers/balance", {id});
      if (result.ok && result.supported) {
        state.providerBalances[id] = {status: "ok", text: result.display};
      } else if (result.ok) {
        state.providerBalances[id] = {status: "unsupported", message: result.message || "该供应商暂不支持余额查询"};
      } else {
        state.providerBalances[id] = {status: "error", message: result.error || result.message || "查询失败"};
      }
    } catch (error) {
      state.providerBalances[id] = {status: "error", message: error.message || "查询失败"};
    }
    setProviderBalanceNode(id);
  }
  function ensureProviderBalances(profiles) {
    state.providerBalances = state.providerBalances || {};
    for (const profile of profiles) {
      if (profile.api_key_configured && !state.providerBalances[profile.id]) refreshProviderBalance(profile.id);
    }
  }
  async function activateProvider(id, button) {
    if (button) button.disabled = true;
    try {
      const result = await postJson("/api/settings/providers/activate", {id});
      showToast(`已切换到 ${result.model}（${result.provider}）`);
      state.etag = null;
      state.signature = "";
      await refreshState();
      if (els.settingsDialog.open) renderSettings();
    } catch (error) {
      showToast(error.message || "切换供应商失败", {error: true});
      if (button) button.disabled = false;
    }
  }
  function openProviderEditor(id = null) {
    const data = state.data;
    const dialog = $("llm-provider-dialog");
    if (!data || !dialog) return;
    const presets = data.settings.providers || [];
    const profiles = data.settings.provider_profiles || [];
    const profile = id ? profiles.find((p) => p.id === id) : null;
    llmProviderEditing = profile ? profile.id : null;
    $("llm-provider-id").value = profile ? profile.id : "";
    $("llm-provider-title").textContent = profile ? "编辑供应商" : "添加供应商";
    $("llm-provider-lead").textContent = profile
      ? "修改后保存；API Key 留空表示沿用已保存的 Key。"
      : "选择预设并填写 API Key；可以获取模型列表，也可以手动填写模型名。";
    const presetSelect = $("llm-provider-preset");
    presetSelect.replaceChildren(...presets.map((p) => el("option", {value: p.id}, p.name)));
    presetSelect.value = profile ? profile.preset : "deepseek";
    if (!presetSelect.value) presetSelect.value = "custom";
    const preset = presets.find((p) => p.id === presetSelect.value) || presets[presets.length - 1] || {name: "", base_url: ""};
    $("llm-provider-name").value = profile ? profile.name : preset.name;
    $("llm-provider-base").value = profile ? profile.base_url : preset.base_url;
    $("llm-provider-base").readOnly = presetSelect.value !== "custom";
    const keyLink = $("llm-provider-key-link");
    keyLink.hidden = !preset.api_key_url;
    if (preset.api_key_url) { keyLink.href = preset.api_key_url; keyLink.textContent = `前往${preset.name}创建 API Key ↗`; }
    $("llm-provider-key").value = "";
    $("llm-provider-key").type = "password";
    $("llm-provider-key-toggle").textContent = "显示";
    $("llm-provider-key-toggle").setAttribute("aria-label", "显示 API Key");
    $("llm-provider-key").placeholder = profile?.api_key_configured ? "已配置，留空保持不变" : "粘贴该供应商的 API Key";
    $("llm-provider-model").value = profile ? profile.model : "";
    $("llm-provider-model-options").replaceChildren();
    state.llmModels = [];
    state.llmModelsFor = "";
    const activeBox = $("llm-provider-make-active");
    activeBox.checked = profile ? Boolean(profile.active) : true;
    activeBox.disabled = Boolean(profile?.active);
    $("llm-provider-delete").hidden = !profile || Boolean(profile.active);
    $("llm-provider-message").textContent = profile
      ? (profile.api_key_configured ? "API Key 已配置（只保存在本机）；留空沿用，换接口需重新填写。" : "尚未配置 API Key。")
      : "";
    $("llm-provider-test-result").textContent = "只发送固定测试短句，不发送聊天记录；可能产生少量费用。";
    if (!dialog.open) dialog.showModal();
    ($("llm-provider-key").value ? $("llm-provider-key") : $("llm-provider-name")).focus();
  }
  function closeProviderEditor() {
    const dialog = $("llm-provider-dialog");
    if (dialog?.open) dialog.close();
    llmProviderEditing = null;
  }
  function syncProviderEditorPreset() {
    const data = state.data;
    if (!data) return;
    const id = $("llm-provider-preset").value;
    const preset = (data.settings.providers || []).find((p) => p.id === id) || {name: id, base_url: ""};
    $("llm-provider-name").value = preset.name;
    $("llm-provider-base").value = preset.base_url;
    $("llm-provider-base").readOnly = id !== "custom";
    const keyLink = $("llm-provider-key-link");
    keyLink.hidden = !preset.api_key_url;
    if (preset.api_key_url) { keyLink.href = preset.api_key_url; keyLink.textContent = `前往${preset.name}创建 API Key ↗`; }
    $("llm-provider-model-options").replaceChildren();
    $("llm-provider-message").textContent = "";
    state.llmModels = [];
    state.llmModelsFor = "";
    $("llm-provider-test-result").textContent = "只发送固定测试短句，不发送聊天记录；可能产生少量费用。";
  }
  async function fetchProviderEditorModels() {
    const preset = $("llm-provider-preset").value;
    const base = $("llm-provider-base").value.trim();
    const key = $("llm-provider-key").value.trim();
    const message = $("llm-provider-message");
    const button = $("llm-provider-fetch");
    const datalist = $("llm-provider-model-options");
    if (preset === "custom" && !base) {
      message.textContent = "请先填写自定义供应商的 Base URL";
      return;
    }
    if (button) button.disabled = true;
    message.textContent = "正在向供应商获取模型列表…";
    try {
      const body = {provider: preset, base_url: base};
      if (key) body.api_key = key;
      const editing = $("llm-provider-id").value.trim();
      if (editing) body.profile_id = editing;
      const result = await postJson("/api/settings/provider/models", body);
      state.llmModels = Array.isArray(result.models) ? result.models : [];
      state.llmModelsFor = preset + "|" + base;
      datalist.replaceChildren(...state.llmModels.map((id) => el("option", {value: id})));
      // The native datalist filters by the input's current value. Keep it
      // empty after fetching so every returned model stays visible.
      if (state.llmModels.length) $("llm-provider-model").value = "";
      message.textContent = `获取到 ${result.count ?? state.llmModels.length} 个模型；请在「模型」下拉列表中选择，或手动填写。`;
    } catch (error) {
      message.textContent = error.message || "获取模型列表失败";
      showToast(error.message || "获取模型列表失败", {error: true});
    } finally {
      if (button) button.disabled = false;
    }
  }
  async function submitProviderEditor(event) {
    event.preventDefault();
    const message = $("llm-provider-message");
    const button = $("llm-provider-save");
    const id = $("llm-provider-id").value.trim();
    const preset = $("llm-provider-preset").value;
    const model = $("llm-provider-model").value.trim();
    const key = $("llm-provider-key").value.trim();
    const base = $("llm-provider-base").value.trim();
    if (!model) {
      message.textContent = "请填写模型名，或先点「获取模型」并选择";
      return;
    }
    if (preset === "custom" && !base) {
      message.textContent = "请先填写自定义供应商的 Base URL";
      return;
    }
    if (!id && !key) {
      message.textContent = "请填写 API Key";
      return;
    }
    button.disabled = true;
    message.textContent = "正在保存供应商…";
    try {
      const body = {preset, name: $("llm-provider-name").value.trim(), base_url: base, model};
      if (id) body.id = id;
      if (key) body.api_key = key;
      const result = await postJson("/api/settings/providers/save", body);
      const saved = result.profile;
      if ($("llm-provider-make-active").checked && !saved.active) {
        await postJson("/api/settings/providers/activate", {id: saved.id});
      }
      if (state.providerBalances) delete state.providerBalances[saved.id];
      state.etag = null;
      state.signature = "";
      await refreshState();
      closeProviderEditor();
      if (els.settingsDialog.open) renderSettings();
      if (els.manualDialog.open && !needsModel(state.data)) {
        els.manualMessage.textContent = "";
        $("manual-lead").textContent = "AI 会提取任务和时间。多件事可以分行写。";
        els.manualSubmit.textContent = "识别并保存";
      }
      showToast(result.created ? "已添加供应商" : "已保存供应商");
    } catch (error) {
      message.textContent = error.message || "保存供应商失败";
      showToast(error.message || "保存供应商失败", {error: true});
    } finally {
      button.disabled = false;
    }
  }

  async function testProviderConnection() {
    const message = $("llm-provider-test-result");
    const button = $("llm-provider-test");
    const preset = $("llm-provider-preset").value;
    const base = $("llm-provider-base").value.trim();
    const model = $("llm-provider-model").value.trim();
    const key = $("llm-provider-key").value.trim();
    if (preset === "custom" && !base) {
      message.textContent = "请先填写自定义供应商的 Base URL";
      return;
    }
    if (!model) {
      message.textContent = "请先填写或选择模型，再测试连接";
      return;
    }
    const body = {provider: preset, base_url: base, model};
    if (key) body.api_key = key;
    const editing = $("llm-provider-id").value.trim();
    if (editing) body.profile_id = editing;
    if (button) button.disabled = true;
    message.textContent = "正在测试连接…（只发送固定测试短句）";
    try {
      const result = await postJson("/api/settings/providers/test", body);
      const source = result.key_source === "saved" ? "使用已保存密钥" : "使用本次输入的密钥（未保存）";
      message.textContent = `连接成功 · 耗时 ${result.elapsed_ms} ms · 模型 ${result.model} · ${source}`;
    } catch (error) {
      const detail = error.payload || {};
      const bits = [];
      if (detail.elapsed_ms != null) bits.push(`耗时 ${detail.elapsed_ms} ms`);
      if (detail.model) bits.push(`模型 ${detail.model}`);
      if (detail.key_source) bits.push(detail.key_source === "saved" ? "使用已保存密钥" : "使用本次输入的密钥（未保存）");
      message.textContent = "连接失败" + (bits.length ? " · " + bits.join(" · ") : "") + "：" + (error.message || "未知错误");
    } finally {
      if (button) button.disabled = false;
    }
  }
  async function deleteProviderEditor() {
    const id = $("llm-provider-id").value.trim();
    if (!id || !confirm("确定删除这个供应商？这不会撤销已保存的 .env 当前设置。")) return;
    try {
      await postJson("/api/settings/providers/delete", {id});
      if (state.providerBalances) delete state.providerBalances[id];
      state.etag = null;
      state.signature = "";
      await refreshState();
      closeProviderEditor();
      if (els.settingsDialog.open) renderSettings();
      showToast("已删除供应商");
    } catch (error) {
      $("llm-provider-message").textContent = error.message || "删除供应商失败";
      showToast(error.message || "删除供应商失败", {error: true});
    }
  }

  function modelSettingsSection(data) {
    const profiles = data.settings.provider_profiles || [];
    const presets = data.settings.providers || [];
    state.providerBalances = state.providerBalances || {};
    const cards = el("div", {class: "provider-cards", id: "llm-provider-cards"});
    for (const profile of profiles) {
      const preset = presets.find((p) => p.id === profile.preset);
      const edit = el("button", {type: "button", class: "btn btn-quiet btn-compact", dataset: {providerEdit: profile.id}}, profile.api_key_configured ? "编辑" : "填写 API Key");
      edit.onclick = () => openProviderEditor(profile.id);
      const actions = el("div", {class: "provider-card__actions"}, edit);
      if (!profile.active) {
        const use = el("button", {type: "button", class: "btn btn-outline btn-compact", dataset: {providerActivate: profile.id}}, "设为当前");
        use.onclick = () => activateProvider(profile.id, use);
        actions.prepend(use);
      }
      const title = el("div", {class: "provider-card__name"},
        el("strong", {}, profile.name),
        profile.active ? el("span", {class: "provider-badge"}, "当前使用") : null);
      const meta = el("p", {class: "provider-card__meta"},
        el("span", {class: "provider-card__model"}, profile.model),
        el("span", {class: "provider-card__base"}, (profile.base_url || preset?.base_url || "").replace(/^https?:\/\//, "")));
      const balance = el("p", {class: "provider-card__balance"},
        "余额：", el("span", {dataset: {providerBalance: profile.id}}, providerBalanceText(profile)));
      cards.append(el("article", {class: `provider-card${profile.active ? " is-active" : ""}`, dataset: {providerId: profile.id}},
        el("div", {class: "provider-card__top"}, title, actions), meta, balance));
    }
    if (!profiles.length) cards.hidden = true;
    const add = el("button", {type: "button", class: "btn btn-outline btn-compact", id: "llm-provider-add"}, "＋ 添加供应商");
    if (!profiles.length) add.textContent = "配置模型 API";
    add.onclick = () => openProviderEditor();
    const refresh = el("button", {type: "button", class: "btn btn-quiet btn-compact", id: "llm-balance-refresh"}, "刷新余额");
    refresh.hidden = !profiles.length;
    refresh.onclick = () => { state.providerBalances = {}; renderSettings(); };
    const wrap = el("div", {class: "provider-manager"},
      el("div", {class: "provider-manager__head"},
        el("div",{class:"help-field"}, "模型供应商", helpButton("模型供应商","用于从群消息和手动录入的文字中提取待办。密钥只保存在本机。")),
        el("div", {class: "provider-manager__actions"}, refresh, add)),
      cards);
    queueMicrotask(() => ensureProviderBalances(profiles));
    return settingsSection("模型 API", wrap);
  }

  async function fetchProviderModels() {
    const provider = $("llm-provider")?.value || "deepseek";
    const base = $("llm-base-url")?.value.trim() || "";
    const key = $("llm-api-key")?.value.trim() || "";
    const message = $("llm-settings-message");
    const button = $("llm-fetch-models");
    const select = $("llm-model-select");
    if (provider === "custom" && !base) {
      if (message) message.textContent = "请先填写自定义供应商的 Base URL";
      return;
    }
    if (button) button.disabled = true;
    state.settingsBusy = true;
    if (message) message.textContent = "正在向供应商获取模型列表…";
    try {
      const body = { provider, base_url: base };
      if (key) body.api_key = key;
      const result = await postJson("/api/settings/provider/models", body);
      state.llmModels = Array.isArray(result.models) ? result.models : [];
      state.llmModelsFor = provider + "|" + base;
      const current = $("llm-model")?.value.trim() || "";
      if (select) {
        select.replaceChildren(el("option", { value: "" }, "选择获取到的模型…"),
          ...state.llmModels.map(id => el("option", { value: id }, id)));
        select.value = state.llmModels.includes(current) ? current : (state.llmModels[0] || "");
      }
      if (select?.value && $("llm-model")) $("llm-model").value = select.value;
      if (message) message.textContent = `获取到 ${result.count ?? state.llmModels.length} 个模型；选好后点「保存并应用」。`;
    } catch (error) {
      if (message) message.textContent = error.message || "获取模型列表失败";
      showToast(error.message || "获取模型列表失败", { error: true });
    } finally {
      state.settingsBusy = false;
      if (button) button.disabled = false;
    }
  }

  function profileSettingsSection(data) {
    const edit = el("button", {type: "button", class: "btn btn-outline btn-compact", id: "profile-edit-open"}, "编辑个人档案");
    edit.onclick = openProfileEditor;
    return settingsSection(
      "用户档案",
      el("div", {class: "profile-summary help-field"},
        el("strong", {}, data.settings.profile_name ? `当前档案：${data.settings.profile_name}` : "尚未填写用户档案"),
      helpButton("用户档案","填写班级、角色和课程，帮助模型判断哪些消息与你有关。档案保存在本机，群聊专属信息会保留。")),
      el("div", {class: "backup-actions"}, edit,
        el("button", {type: "button", class: "btn btn-quiet btn-compact", dataset: {profileImport: "choose"}}, "导入用户档案 JSON（高级）")),
      el("p", {id: "profile-import-message", class: "muted", role: "status"},
        ""));
  }
  function openProfileEditor() {
    const fields = state.data?.settings?.profile_fields || {};
    for (const node of document.querySelectorAll("#profile-dialog [data-profile-field]")) {
      const key = node.dataset.profileField;
      const value = fields[key];
      node.value = Array.isArray(value) ? value.join("\n") : (value || "");
    }
    $("profile-fields-message").textContent = "";
    const dialog = $("profile-dialog");
    if (!dialog.open) dialog.showModal();
    document.querySelector("#profile-dialog [data-profile-field=name]").focus();
  }
  function closeProfileDialog() {
    const dialog = $("profile-dialog");
    if (dialog?.open) dialog.close();
  }
  async function submitProfileFields(event) {
    event.preventDefault();
    const message = $("profile-fields-message");
    const button = $("profile-fields-save");
    const payload = {};
    for (const node of document.querySelectorAll("#profile-dialog [data-profile-field]")) {
      const key = node.dataset.profileField;
      payload[key] = (node.tagName === "TEXTAREA" && key !== "notes")
        ? node.value.split(/\r?\n|[,，]/).map((x) => x.trim()).filter(Boolean)
        : node.value.trim();
    }
    if (!payload.name) { message.textContent = "请填写姓名 / 称呼"; return; }
    button.disabled = true;
    message.textContent = "正在保存用户档案…";
    try {
      await postJson("/api/profile/fields", payload);
      state.etag = null;
      state.signature = "";
      await refreshState();
      closeProfileDialog();
      if (els.settingsDialog.open) renderSettings();
      showToast("已保存用户档案");
    } catch (error) {
      message.textContent = error.message || "保存用户档案失败";
      showToast(error.message || "保存用户档案失败", {error: true});
    } finally {
      button.disabled = false;
    }
  }

  const settingPages = {
    general: ["通用设置", "M4 7h4m4 0h8M4 17h8m4 0h4M8 4v6m8 4v6"],
    theme: ["界面主题", "M10 4H4v16h16V4H10v16M10 10h10"],
    reminders: ["到期提醒", "M5 16h14l-1.5-3V9a5.5 5.5 0 0 0-11 0v4zm5 3a2.3 2.3 0 0 0 4 0"],
    model: ["模型 API", "m12 3 9 5-9 5-9-5zm-9 9 9 5 9-5M3 16l9 5 9-5"],
    groups: ["群聊监听", "M20 5H4v12h4v4l5-4h7zM8 9h8M8 13h5"],
    profile: ["用户档案", "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 20a8 6 0 0 1 16 0"],
    backup: ["数据与备份", "M3 4h18v4H3zm2 4v12h14V8m-9 5h4"],
    sync: ["同步与诊断", "M3 11h4l3-7 4 16 3-9h4"],
    about: ["关于", "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 11v5m0-9v.5"],
  };
  function settingsMenu() {
    const menu = el("nav", {class:"setting-menu","aria-label":"常规配置"});
    const groups = { general:"使用偏好", model:"账号与服务", backup:"系统管理" };
    let group;
    for (const [id, [name, path]] of Object.entries(settingPages)) {
      if (groups[id]) {
        group = el("div",{class:"setting-group",role:"group","aria-label":groups[id]},
          el("span",{"aria-hidden":"true"},groups[id]));
        menu.append(group);
      }
      const icon = document.createElementNS("http://www.w3.org/2000/svg","svg");
      icon.setAttribute("viewBox","0 0 24 24");
      icon.setAttribute("aria-hidden","true");
      const line = document.createElementNS(icon.namespaceURI,"path");
      line.setAttribute("d", path);
      icon.append(line);
      const row = el("button",{type:"button",dataset:{settingsPane:id}},icon,name);
      row.onclick = () => openSettings(id);
      group.append(row);
    }
    return menu;
  }

  let hintTimer;
  const helpBox = $("settings-help");
  function hideSettingsHint() {
    clearTimeout(hintTimer);
    helpBox.hidden = true;
  }
  function helpButton(label, text) {
    const button = el("button",{class:"hint-button",type:"button","aria-label":label+"说明","aria-description":text},"?");
    function show() {
      hideSettingsHint();
      if (!button.isConnected || !els.settingsDialog.open) return;
      helpBox.textContent = text;
      helpBox.hidden = false;
      const r = button.getBoundingClientRect();
      const x = Math.min(innerWidth - helpBox.offsetWidth - 12, Math.max(12, r.left - 18));
      const y = r.bottom + 9 + helpBox.offsetHeight < innerHeight - 12 ? r.bottom + 9 : r.top - helpBox.offsetHeight - 9;
      helpBox.style.left = x + "px";
      helpBox.style.top = Math.max(10,y) + "px";
    }
    const target = () => button.closest("[data-hint-row]") || button.parentElement;
    queueMicrotask(() => {
      if (!target()) return;
      target().addEventListener("pointerenter", () => { hideSettingsHint(); hintTimer=setTimeout(show,780); });
      target().addEventListener("pointerleave", hideSettingsHint);
    });
    button.onfocus = () => { if(button.matches(":focus-visible")) show(); };
    button.onblur = hideSettingsHint;
    button.onclick = show;
    return button;
  }
  els.settingsDialog.addEventListener("scroll", hideSettingsHint, true);
  els.settingsDialog.addEventListener("close", hideSettingsHint);
  window.addEventListener("resize", hideSettingsHint);

  function renderSettings() {
    const pane = state.settingsPane;
    const data = state.data;
    const host = els.settingsContent;
    if (!pane && host.querySelector(".setting-menu")) return;
    hideSettingsHint();
    $("settings-back").hidden = !pane;
    $("settings-title").textContent = settingPages[pane]?.[0] || "设置";
    els.settingsDialog.dataset.view = pane || "menu";
    const openSettingsDetails = new Set([...host.querySelectorAll("details[open][data-settings-key]")].map(node=>node.dataset.settingsKey));
    host.replaceChildren();
    if (!pane) return host.append(settingsMenu());
    if (pane === "theme") {
      host.append(themeSection());
    } else if (!data) {
      host.append(el("p",{class:"muted"},"暂时没有读取到本地状态，请稍后再试。"));
    } else if (pane === "reminders") {
      host.append(reminderSettings(data.reminders || {}));
    } else if (pane === "profile") {
      host.append(profileSettingsSection(data));
    } else if (pane === "groups") {
      const count = data.sources.filter(s=>s.enabled).length;
      host.append(settingsSection("群聊监听",
        el("div",{class:"group-entry"}, el("span",{},count ? "已启用 "+count+" 个群" : "尚未启用群聊监听"),
          localButton("管理微信和 QQ 群 →",openWechatDialog))));
    } else if (pane === "general") {
      const auto = data.autostart;
      const autoOn = Boolean(auto?.installed);
      const autoToggle = el("input", {
        type: "checkbox", id: "autostart-toggle", "data-autostart-toggle": "1",
        "aria-label": "登录 Windows 后自动启动 DAYBOOK",
      });
      autoToggle.checked = autoOn;
      autoToggle.addEventListener("change", () => toggleAutostart(autoToggle));
      const desktopPrefs = data.desktop_preferences || { close_action: "ask", show_tray: true };
      const plannerToggle = el("input", {
        type: "checkbox", id: "planner-enabled",
      });
      plannerToggle.checked = plannerEnabled();
      plannerToggle.addEventListener("change", () =>
        saveDesktopPreference({ planner_enabled: plannerToggle.checked }, plannerToggle));
      els.settingsContent.append(settingsSection(
        "通用设置",
        el("div",{class:"help-field"},el("label", {class:"autostart-switch"}, plannerToggle, "开启任务排程"),
          helpButton("任务排程","根据空闲时间安排未来七天的待办。关闭后保留已有计划。")),
      ));
      const closeChoices = el("div", { class: "desktop-pref-options", role: "radiogroup", "aria-label": "关闭主窗口时" });
      for (const [value, label] of [["ask", "每次询问"], ["tray", "最小化到后台运行"], ["exit", "直接退出进程"]]) {
        const choice = el("input", {
          type: "radio", name: "desktop-close-action", value,
        });
        choice.checked = desktopPrefs.close_action === value;
        choice.addEventListener("change", () => saveDesktopPreference({ close_action: value }));
        closeChoices.append(el("label", { class: "desktop-pref-option" }, choice, " " + label));
      }
      const showTrayBox = el("input", {
        type: "checkbox", id: "desktop-show-tray", "aria-label": "在系统托盘显示图标",
      });
      showTrayBox.checked = desktopPrefs.show_tray !== false;
      showTrayBox.addEventListener("change", () => saveDesktopPreference({ show_tray: showTrayBox.checked }));
      els.settingsContent.append(settingsSection(
        "窗口与托盘",
        el("p", { class: "muted" }, "关闭主窗口时"),
        closeChoices,
        el("label", { class: "autostart-switch" }, autoToggle, "登录 Windows 后自动启动并同步一次"),
        el("p", { id: "autostart-message", class: "muted", role: "status" },
          auto?.detail?.startsWith("查询失败") ? "暂时无法确认自启状态，请稍后重试。" : ""),
        el("label", { class: "autostart-switch" }, showTrayBox, "在系统托盘显示图标（下次启动生效）"),
        el("p", { id: "desktop-prefs-message", class: "muted", role: "status" }, ""),
      ));
    } else if (pane === "model") {
      const modelSection = modelSettingsSection(data);
      els.settingsContent.append(modelSection);
      const usage = data.usage_today || {};
      const grid = el("div", { class: "usage-lines" });
      const stats = [
        ["模型批次", formatNumber(usage.batches)],
        ["缓存命中批次", formatNumber(usage.batches_cached)],
        ["输入 tokens", formatNumber(usage.prompt_tokens)],
        ["输出 tokens", formatNumber(usage.completion_tokens)],
        ["总 tokens", formatNumber(usage.total_tokens)],
        ["出错批次", formatNumber(usage.error_count)],
      ];
      for (const [label, value] of stats) {
        grid.append(el("span", {}, label + " " + value));
      }
      const usageDetails = el("details", {class:"model-usage",dataset:{settingsKey:"usage"}},
        el("summary", {}, "今日模型用量　" + formatNumber(usage.total_tokens) + " tokens · " + formatNumber(usage.batches) + " 批"), grid);
      usageDetails.open = openSettingsDetails.has("usage");
      modelSection.append(usageDetails);
    } else if (pane === "backup") {
      const backupActions = el("div", { class: "backup-actions" });
      const backupNow = el("button", {
        class: "btn btn-outline btn-compact", type: "button",
        dataset: { backupAction: "create" },
      }, "立即备份");
      const exportLink = el("a", {
        class: "btn btn-outline btn-compact", href: "/api/export",
        title: "下载包含任务、修改记录与来源的 JSON 文件",
      }, "导出任务 JSON");
      backupActions.append(backupNow, exportLink);
      const backupSection = el("section", { class: "settings-section" });
      backupSection.append(el("h3", {}, "数据与备份"));
      backupActions.append(helpButton("备份与恢复","每天首次运行、累计 10 条变动及晚间自动备份。保留最近 30 份和最多 8 周的每周快照，受保护快照不自动清理。恢复前会先备份当前数据。"));
      backupSection.append(backupActions);
      if(state.rotationAlert) backupSection.append(el("p",{class:"review-reasons"},state.rotationAlert),localButton("核对后恢复轮换",async()=>{
        if(confirm("恢复备份轮换？已保护的快照仍保留。")){
          await postJson("/api/rotation/resume",{alert:state.rotationAlert});await loadBackups();
        }
      }));
      if (!Array.isArray(state.backups)) {
        backupSection.append(el("p", { class: "muted" }, "正在读取备份列表…"));
      } else if (!state.backups.length) {
        backupSection.append(el("p", { class: "muted" }, "还没有备份。点「立即备份」创建第一份。"));
      } else {
        const backupList = el("ul", { class: "backup-list" });
        for (const backup of state.backups) {
          const item = el("li", { class: "backup-item" });
          item.append(el("div", { class: "backup-item__info" },
            el("strong", {}, fmtDateTime(backup.created_at)),
            el("span", { class: "muted" }, `${backup.name} · ${formatBytes(backup.size)}${backup.restorable ? "" : " · 旧版备份不可直接恢复"}`)));
          const restore = el("button", {
            class: "btn btn-quiet btn-compact", type: "button",
            dataset: { backupRestore: backup.name },
            "aria-label": `恢复备份：${backup.name}`,
          }, "恢复");
          restore.disabled = !backup.restorable;
          item.append(localButton(backup.protected?"解除保护":"保护",async()=>{
            if(backup.protected&&!confirm("解除后此备份将参与自动轮换，继续吗？")) return;
            await postJson("/api/pin",{name:backup.name,pin:!backup.protected});await loadBackups();
          }),restore);
          backupList.append(item);
        }
        backupSection.append(backupList);
      }
      els.settingsContent.append(backupSection);
    } else if (pane === "sync") {
      const runtime = data.runtime || {};
      const exporter = runtime.exporter || {};
      const runtimeLabel = RUNTIME_LABELS[runtime.phase] || runtime.phase || "未知";
      els.settingsContent.append(el("nav", { class: "settings-quicklinks", "aria-label": "快捷入口" },
        el("span", { class: "settings-quicklinks__label" }, "快捷入口"),
        el("div", { class: "backup-actions" },
          localButton("提醒收件箱", showInbox),
          localButton("消息处理与反馈", () => reviewLog()),
          localButton("同步错误日志", showSyncLog))));
      const enabledSources = data.sources.filter(source => source.enabled);
      const attentionSources = enabledSources.filter((source) =>
        ["error", "failed", "unread"].includes(source.status) || source.gap_count > 0);
      const overview = el("div", { class: "settings-overview" });
      const summaryItems = [
        ["后台状态", runtimeLabel, runtime.syncing ? "正在读取或分析" : "等待你手动触发"],
        ["监听中的群", `${enabledSources.length} 个`,
          data.sources.length > enabledSources.length
            ? `另有 ${data.sources.length - enabledSources.length} 个已暂停`
            : "全部已启用"],
        ["最近完成", runtime.last_cycle_finished_at ? fmtDateTime(runtime.last_cycle_finished_at) : "本次启动后尚未同步",
          runtime.last_cycle_finished_at ? relativePast(runtime.last_cycle_finished_at) : "旧记录见下方各群"],
        ["本地自检", runtime.health || "等待自检", runtime.last_error ? "有最近错误，见下方" : "未见最近错误"],
      ];
      for (const [label, value, hint] of summaryItems) {
        overview.append(el("div", { class: "settings-overview__item" },
          el("span", { class: "settings-overview__label" }, label),
          el("strong", { class: "settings-overview__value" }, value),
          el("span", { class: "settings-overview__hint" }, hint)));
      }
      const detailPairs = [
        ["导出器", exporter.available ? `已就绪（${exporter.mode || "本地"}）` : "未就绪，请查看 README 的安装步骤"],
        ["同步触发", "登录 Windows 后自动一轮；之后只在点「立即同步」或手动 sync-once 时读取"],
        ["微信来源", "视觉识别 · 只读取白名单群 · 无定时轮询"],
        ...reliabilityRows(state.data?.reliability),
        ["最近错误", runtime.last_error || "无"],
      ];
      const syncDetails = el("details", { class: "settings-details", dataset: { settingsKey: "sync-more" } },
        el("summary", {}, `更多同步指标（${detailPairs.length} 项）`),
        kvList(detailPairs));
      if (openSettingsDetails.has("sync-more")) syncDetails.open = true;
      const syncChildren = [overview];
      if (runtime.last_error) syncChildren.push(el("p", { class: "settings-alert" }, `最近错误：${runtime.last_error}`));
      syncChildren.push(syncDetails);
      els.settingsContent.append(settingsSection("同步状态", ...syncChildren));

      const sourceList = el("ul", { class: "source-list" });
      if (!data.sources.length) {
        sourceList.append(el("li", { class: "source-item" }, el("div", { class: "source-item__meta" }, "尚未添加监听的群。添加后后台才会读取消息。")));
      }
      const attentionOrder = (source) => !source.enabled ? 2
        : (["error", "failed", "unread"].includes(source.status) || source.gap_count > 0 ? 0 : 1);
      for (const source of [...data.sources].sort((a, b) =>
        attentionOrder(a) - attentionOrder(b) || a.id - b.id)) {
        const item = el("li", { class: "source-item" + (source.enabled ? "" : " source-item--paused") });
        const head = el("div", { class: "source-item__title" });
        head.append(el("span", {}, `${source.platform_label} · ${source.conversation_name}`));
        head.append(el("span", { class: `status-chip ${sourceStatusClass(source.status)}` }, source.status_label));
        item.append(head);
        const meta = [];
        meta.push(source.enabled ? "已启用" : "已暂停");
        if (source.last_success_at) meta.push(`上次成功：${fmtDateTime(source.last_success_at)}`);
        else meta.push("尚未成功同步");
        if (source.last_analyzed_messages) meta.push(`上次分析 ${source.last_analyzed_messages} 条`);
        item.append(el("div", { class: "source-item__meta" }, meta.join(" · ")));
        if (source.gap_count) {
          const times=source.gap_times.map(t=>fmtDateTime(t*1000)).join("、");
          item.append(el("div",{class:"source-item__meta"},source.gap_count+" 条记录待核对 · 最近时间 "+times));
          for (const gap of source.gap_details || []) {
            const bits = [];
            if (gap.error_code) bits.push("原因 " + gap.error_code);
            bits.push("已尝试 " + gap.attempts + " 次");
            if (gap.acknowledged) bits.push("已人工确认至 " + fmtDateTime(gap.ack_until * 1000));
            else if (gap.next_retry && gap.next_retry * 1000 > Date.now()) bits.push("下次可回查 " + fmtDateTime(gap.next_retry * 1000));
            else bits.push("下次同步可回查");
            const gapRow = el("div", {class:"source-item__meta"}, bits.join(" · "));
            if (!gap.acknowledged) gapRow.append(el("button", {type:"button", class:"btn btn-outline btn-compact",
              dataset:{qqAck:gap.token, qqAckSource:source.id}}, "已人工核对，7 天不回查"));
            item.append(gapRow);
          }
        }
        if (source.error_message) item.append(el("div", { class: "source-item__error" }, source.error_message));
        sourceList.append(item);
      }
      const pausedCount = data.sources.length - enabledSources.length;
      const sourceOverview = el("div", { class: "source-overview" },
        el("span", { class: "summary-pill summary-pill--ok" }, `已启用 ${enabledSources.length}`),
        pausedCount ? el("span", { class: "summary-pill" }, `已暂停 ${pausedCount}`) : null,
        attentionSources.length ? el("span", { class: "summary-pill summary-pill--warn" }, `需关注 ${attentionSources.length}`) : null,
        el("span", { class: "source-overview__hint" }, attentionSources.length ? "需关注的群排在前面" : "按来源顺序排列"));
      const sourceDetails = el("details", { class: "settings-details source-details", dataset: { settingsKey: "sources" } },
        el("summary", {}, `查看全部 ${data.sources.length} 个群的状态与上次成功时间`),
        sourceList);
      if (openSettingsDetails.has("sources")) sourceDetails.open = true;
      els.settingsContent.append(settingsSection("监听的群", sourceOverview, sourceDetails));

      const unresolved = data.unresolved_media || {};
      if (unresolved.recent_7d) {
        els.settingsContent.append(settingsSection(
          "无法识别的媒体消息",
          el("p", {}, `最近 7 天有 ${unresolved.recent_7d} 条图片/语音等媒体消息未识别，可能包含通知。请回原群查看。`),
          kvList((unresolved.groups || []).map((group) => [
            (PLATFORMS[group.platform] || "") + " · " + group.conversation_name,
            group.count + " 条，最近一条在 " + fmtDateTime(group.latest_at)
          ]))
        ));
      }
      const diagnosticsButton = el("button", {
        class: "btn btn-outline btn-compact", type: "button",
        dataset: { diagnosticsAction: "copy" },
      }, "复制诊断信息");
      els.settingsContent.append(settingsSection(
        "诊断",
        el("div",{class:"help-field"},diagnosticsButton, helpButton("诊断","复制版本、数据库完整性、来源错误与今日用量，不含 API 密钥、原文和聊天内容。")),
      ));
    } else if (pane === "about") {
      els.settingsContent.append(settingsSection(
        "关于",
        kvList([
          ["档案", data.settings.profile_name || "尚未导入（在“用户档案”中导入）"],
          ["模型", data.settings.model || "—"],
          ["版本", data.settings.assistant_version || "—"],
        ]),
        el("p", {}, "AI 抽取只用于筛选；重要事项请点“查看原文”核对。解析失败时对应群会显示异常并暂停推进进度。")
      ));
    }
    // Only the active category is mounted. Keep risk and error messages visible.
    const first = host.querySelector(".settings-section > h3");
    if (first?.textContent === settingPages[pane][0]) first.remove();
  }

  function openSettings(pane = null) {
    if (!canLeaveSettings()) return;
    const previous = state.settingsPane;
    state.settingsPane = Object.hasOwn(settingPages,pane) ? pane : null;
    renderSettings();
    if (!els.settingsDialog.open) els.settingsDialog.showModal();
    els.settingsDialog.scrollTop = 0;
    els.settingsContent.scrollTop = 0;
    if (state.settingsPane) $("settings-back").focus({preventScroll:true});
    else els.settingsContent.querySelector('[data-settings-pane="'+(previous || "general")+'"]')?.focus();
    if (state.settingsPane === "backup") loadBackups();
  }
  $("settings-back").onclick = () => openSettings();
  els.settingsDialog.addEventListener("cancel", event => {
    if (!helpBox.hidden) { event.preventDefault(); hideSettingsHint(); }
    else if (!canLeaveSettings()) event.preventDefault();
  });

  function canLeaveSettings() {
    const form = $("reminder-form");
    return !form || (!form.inert && (!form.dataset.dirty || confirm("提醒时间尚未保存，放弃本次修改？")));
  }
  function closeSettings() {
    if (els.settingsDialog.open && canLeaveSettings()) els.settingsDialog.close();
  }

  // ── toasts & actions ──────────────────────────────────────────────────────
  function dismissToast(node) {
    if (!node || !node.isConnected) return;
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 200);
  }

  function showToast(message, options = {}) {
    const toast = el("li", { class: `toast${options.error ? " toast--error" : ""}` });
    toast.append(el("span", {}, message));
    if (options.undo) {
      const undo = el("button", { type: "button" }, "撤销");
      undo.addEventListener("click", async () => {
        undo.disabled = true;
        try {
          await options.undo();
          dismissToast(toast);
        } catch (error) {
          undo.disabled = false;
          showToast(`撤销失败：${error.message}`, { error: true });
        }
      });
      toast.append(undo);
    }
    els.toastRegion.append(toast);
    setTimeout(() => dismissToast(toast), options.undo ? 9000 : 4500);
  }

  async function ackQQGap(button) {
    if (!window.confirm("确认已回原群核对这条无法解码的记录？原缺口仍会保留，7 天内不再自动回查。")) return;
    button.disabled = true;
    try {
      await postJson("/api/qq-gap/ack", {
        source_id: Number(button.dataset.qqAckSource), token: button.dataset.qqAck,
      });
      showToast("已记录人工核对，原缺口仍保留");
      await refreshState();
      if (state.data) renderSettings();
    } catch (error) {
      button.disabled = false;
      showToast(error.message, {error:true});
    }
  }

  async function postJson(url, body) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
    } catch (error) {
      throw new Error("无法连接本地服务");
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }
    if (!response.ok || !payload || payload.ok === false) {
      const error = new Error(payload && payload.error ? payload.error : `操作失败（HTTP ${response.status}）`);
      error.status = response.status;
      error.payload = payload;
      throw error;
    }
    return payload;
  }

  // Ask how a linked preparation task should be handled before its event is
  // ignored/cancelled.  Always resolves "keep", "dismiss" or null (abort).
  function askPrepDisposition(prep) {
    return new Promise((resolve) => {
      const dialog = el("dialog", { class: "dialog dialog--small", "aria-labelledby": "prep-disposition-title" });
      const form = el("form", { class: "dialog__body" });
      form.append(el("h2", { id: "prep-disposition-title" }, "原日程还有提前准备，要怎么处理？"));
      const progress = prep.done_minutes
        ? `已完成 ${prep.done_minutes} 分钟`
        : prep.planned_count ? `已有 ${prep.planned_count} 份安排了个人计划` : "尚未安排时间";
      form.append(el("p", { class: "muted" },
        `「${prep.title || "提前准备"}」${prep.count > 1 ? ` 等 ${prep.count} 份` : ""}尚未完成（${progress}）。` +
        "忽略后，任务会从清单中隐藏。"));
      const fieldset = el("fieldset", { class: "prep-disposition-choices" });
      const choices = [
        ["keep", "保留准备任务", "照常保留进度，可继续安排；原日程仍会被忽略。"],
        ["dismiss", "同时忽略准备任务", "与日程一起隐藏。可在操作后立即撤销。"],
      ];
      for (const [value, label, hint] of choices) {
        const row = el("label", { class: "prep-disposition-option" });
        const input = el("input", { type: "radio", name: "prep-disposition", value });
        input.checked = value === "keep";
        row.append(input, el("strong", {}, label), el("span", { class: "muted" }, hint));
        fieldset.append(row);
      }
      form.append(fieldset);
      const actions = el("div", { class: "dialog__actions" });
      const cancel = el("button", { class: "btn btn-quiet", type: "button" }, "取消");
      const confirm = el("button", { class: "btn btn-primary", type: "submit" }, "确定");
      actions.append(cancel, confirm);
      form.append(actions);
      dialog.append(form);
      document.body.append(dialog);
      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        dialog.remove();
        resolve(value);
      };
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const picked = form.querySelector('input[name="prep-disposition"]:checked');
        finish(picked ? picked.value : "keep");
      });
      cancel.addEventListener("click", () => finish(null));
      dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        finish(null);
      });
      dialog.showModal();
    });
  }

  function nextPlanAt(task) {
    const study = task.plan?.study;
    if (!study?.scheduled) return task.plan?.at;
    return study.parts.find(p => Date.parse(p.at)+p.minutes*60000>Date.now())?.at;
  }

  function findTask(taskId) {
    return state.data ? state.data.tasks.find((task) => task.id === taskId) : null;
  }

  window.addEventListener("planner-locations-ready", () => { if (state.data) renderAll(); });
  window.addEventListener("planner-changed", () => {
    state.historyCache.clear();
    refreshState();
  });
  async function refreshState() {
    if (state.fetching) return;
    state.fetching = true;
    const preferenceRevision = state.preferenceRevision;
    try {
      const headers = {};
      if (state.etag) headers["If-None-Match"] = state.etag;
      const response = await fetch("/api/state?light=1", { cache: "no-store", headers });
      if (response.status === 304) {
        const recovered = state.connectionError;
        state.connectionError = null;
        state.loading = false;
        const currentDay = new Date().toDateString();
        const changedDay = state.dayKey !== currentDay;
        state.dayKey = currentDay;
        if (recovered || changedDay) renderAll();
        else renderSyncPill(state.data);
        return;
      }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (!data || data.ok === false) throw new Error("invalid state response");
      // A poll started before a settings save may still contain the old toggle.
      if (preferenceRevision !== state.preferenceRevision) return;
      // Also hide dismissed records when an older backend serves this web client.
      data.tasks = data.tasks.filter(task => task.user_status !== "dismissed");
      state.etag = response.headers.get("ETag") || null;
      for (const [taskId, cached] of [...state.historyCache]) {
        const current = data.tasks.find((task) => task.id === taskId);
        if (!current || current.updated_at !== cached.updatedAt) state.historyCache.delete(taskId);
      }
      for (const taskId of [...state.openHistories]) {
        if (!data.tasks.some((task) => task.id === taskId)) state.openHistories.delete(taskId);
      }
      state.data = data;
      state.connectionError = null;
      state.loading = false;
      const todayKey = new Date().toDateString();
      const rebuiltDay = state.dayKey !== todayKey;
      state.dayKey = todayKey;
      const signature = buildSignature(data);
      if (signature !== state.signature || rebuiltDay) {
        state.signature = signature;
        renderAll();
        ensureOpenHistoriesLoaded();
      } else if (els.settingsDialog.open && !settingsIsEditing()) {
        renderSettings();
      }
    } catch (error) {
      state.loading = false;
      if (!state.connectionError) {
        state.connectionError = error.message || "连接失败";
        state.signature = "";
        renderAll();
      }
    } finally {
      state.fetching = false;
    }
  }

  function buildSignature(data) {
    return JSON.stringify({
      timeRange: state.timeRange,
      statusView: state.statusView,
      connection: state.connectionError,
      tasks: data.tasks,
      event_prep_templates: data.event_prep_templates,
      notice_changes: data.notice_changes,
      briefing: data.briefing,
      capacity: data.capacity,
      habit_suggestions: data.habit_suggestions,
      reminders: data.reminders,
      reliability:data.reliability,
      sources: data.sources,
      usage: data.usage_today,
      unresolved_media: data.unresolved_media,
      wechat: data.wechat,
      runtime: {
        visual_progress: data.runtime.visual_progress,
        phase: data.runtime.phase,
        syncing: data.runtime.syncing,
        health: data.runtime.health,
        worker_running: data.runtime.worker_running,
        last_cycle_finished_at: data.runtime.last_cycle_finished_at,
        last_error: data.runtime.last_error,
        qq_logon_warning: data.runtime.qq_logon_warning,
        exporter: data.runtime.exporter,
      },
      autostart: data.autostart,
      desktop_preferences: data.desktop_preferences,
      settings: data.settings,
    });
  }

  // Month view shares the same tasks and history pagination as the list.
  const monthView = { date: startOfDay(), active: false, returnDay: null, agenda: null };
  const monthNames = { due: "截止", event: "日程", plan: "计划", review: "待确认", unscheduled: "未定日期" };

  // Calendar themes receive the same dated entries and clocks as the full
  // calendar. Keep the selected date and the user's view options out of tasks.
  const calendarOptions = new Map();
  const calendarRoot = $("design-calendar");
  let calendarKey = "", lastCalendarDay = startOfDay(), detailedMonth=false;
  function selectCalendarDay(date) {
    if (!validDate(date) || date.getFullYear()<1900 || date.getFullYear()>2199) {
      showToast("请在 1900 至 2199 年之间选择日期");
      return;
    }
    monthView.date = startOfDay(date);
    monthView.returnDay = null;
    renderMonth();
  }
  function jumpCalendarMonth(year,month) {
    const d=Math.min(monthView.date.getDate(),new Date(year,month+1,0).getDate());
    selectCalendarDay(new Date(year,month,d));
  }
  function calendarPicker() {
    const select=$("db-year");
    if (!select.length) for (let y=1900;y<=2199;y++) select.add(new Option(y+" 年",y));
    select.value=monthView.date.getFullYear();
    function update() {
      $("db-prior-year").disabled=select.value==="1900";
      $("db-next-year").disabled=select.value==="2199";
      const buttons=Array.from({length:12},(_,i)=>{
        const selected=+select.value===monthView.date.getFullYear() && i===monthView.date.getMonth();
        const btn=el("button",{type:"button","aria-pressed":String(selected)},(i+1)+" 月");
        btn.onclick=()=>{$("db-picker").close();jumpCalendarMonth(+select.value,i)};
        return btn;
      });
      $("db-pick-month").replaceChildren(...buttons);
    }
    $("db-prior-year").onclick=()=>{select.selectedIndex--;update()};
    $("db-next-year").onclick=()=>{select.selectedIndex++;update()};
    $("db-cancel").onclick=()=>$("db-picker").close();
    select.onchange=update;
    update();
    $("db-picker").showModal();
  }
  function calendarPriorities(tasks) {
    const now=new Date();
    return priorityItems(tasks).map(({task,point,kind})=>{
      const [clock,date]=priorityClock(point,kind,now);
      return {task,clock,date,kind};
    });
  }
  function drawPinned(stars) {
    const rows=stars.map(({task,clock,date})=>{
      const b=el("button",{type:"button",class:"db-pin"},el("strong",{},task.title),
        el("span",{},clock),el("small",{},date));
      b.onclick=()=>{$("db-pinned").close();revealMonthTask(task.id,null)};
      return el("div",{class:"pinned-entry"},b,starButton(task));
    });
    $("db-pinned-body").replaceChildren(...(rows.length ? rows : [el("p",{},"在任务卡上添加星标后，可在这里查看倒计时。")]));
  }
  function redrawCalendar() {
    calendarKey="";
    if (monthView.active) renderMonth();
  }
  function renderCalendarLayout() {
    const api=window.NoticeTheme;
    const show=monthView.active;
    calendarRoot.hidden=!show || detailedMonth || !api?.render;
    $("month-panel").hidden=!show || !calendarRoot.hidden;
    $("month-detail").hidden=$("month-panel").hidden;
    if (!show || calendarRoot.hidden) return;
    const theme=api.current(), tasks=state.data?.tasks||[], today=startOfDay();
    if (!sameDay(lastCalendarDay,today) && sameDay(lastCalendarDay,monthView.date)) monthView.date=today;
    lastCalendarDay=today;
    const date=monthView.date;
    const stars=calendarPriorities(tasks);
    const model=new Map();
    function getMonth(d) {
      const y=d.getFullYear(),m=d.getMonth(),key=y*12+m;
      if (!model.has(key)) model.set(key,monthEntries(tasks,y,m));
      return model.get(key);
    }
    const cache=new Map();
    function entries(d) {
      const key=+startOfDay(d);
      if (!cache.has(key)) cache.set(key,(getMonth(d).days.get(d.getDate())||[]).map(e=>{
        const {task,done,kind,clock}=e;
        const category=categoryName(task.category);
        const label=[task.starred?"已星标":"",done?"已完成":"",category,monthNames[kind],clock,task.title].filter(Boolean).join(" · ");
        const location=e.segmentLocation || plannerLocation(task.id);
        return {...e,location,label,category};
      }));
      return cache.get(key);
    }
    const {undated}=getMonth(date);
    if ($("month-day").open) {
      const day=monthView.agendaDate;
      showMonthDay(day?.getDate()||0,day?entries(day):undated,day);
    }
    if ($("db-pinned").open) drawPinned(stars);
    const key=JSON.stringify([theme,plannerEnabled(),+date,+today,stars.map(s=>[s.clock,s.date]),
      tasks.map(t=>[t.id,t.updated_at,t.title,t.user_status,t.display_status,t.prep_for,t.starred,t.category,t.series_hidden,
        t.deadline,t.event_start,t.plan,t.recurrence,plannerLocation(t.id)])]);
    if(key===calendarKey)return;
    if (!calendarOptions.has(theme)) calendarOptions.set(theme,{});
    const options=calendarOptions.get(theme);
    const fragment=document.createDocumentFragment();
    api.render(fragment,{
      el,today,date:new Date(date),entries,stars,options,redraw:redrawCalendar,
      pick:selectCalendarDay,chooseMonth:calendarPicker,
      shiftMonth:delta=>jumpCalendarMonth(date.getFullYear(),date.getMonth()+delta),
      openTask:id=>revealMonthTask(id,null),
      openDay:d=>showMonthDay(d.getDate(),entries(d),d),
      openStars(){drawPinned(stars);$("db-pinned").showModal()},
      toggle(button,entry) {
        button.dataset.taskId=entry.task.id;
        button.dataset.action=entry.done?"reopen":"done";
        handleTaskAction(button);
      },
    });
    const focused=calendarRoot.contains(document.activeElement)?document.activeElement:null;
    const buttons=()=>[...calendarRoot.querySelectorAll("button")];
    const position=focused?buttons().indexOf(focused):-1;
    calendarRoot.replaceChildren(fragment);
    if(position>=0) {
      const next=buttons()[position];
      if(next?.textContent===focused.textContent)next.focus({preventScroll:true});
    }
    calendarKey=key;
  }
  const pageButtons={overview:"db-overview",calendar:"desk-month",tasks:"desk-list",planner:"open-planner"};
  let activePage;
  function showPage(page) {
    if (page === "planner" && !plannerEnabled()) return;
    for (const popup of [noticeDialog, $("day-load")]) if (popup.open) popup.close();
    $("calendar-tools").hidden = page !== "calendar";
    $("calendar-menu").hidePopover?.();
    const previous=activePage;
    window.NoticeMotion?.beforePage(previous,page);
    activePage=page;
    monthView.active=page==="calendar";
    $("db-work").hidden=page!=="overview";
    $("desk-tasks").hidden=page!=="tasks";
    $("planner-dialog").hidden=page!=="planner";
    if (!monthView.active) renderCalendarLayout();
    for(const [key,id] of Object.entries(pageButtons)){
      const button=$(id);
      button.setAttribute("aria-pressed",String(key===page));
      if(key===page) button.setAttribute("aria-current","page");
      else button.removeAttribute("aria-current");
    }
    document.title=({overview:"概览",calendar:"日历",tasks:"任务清单",planner:"任务排程"})[page]+" · 通知助手";
    if (previous==="planner" && page!=="planner") window.dispatchEvent(new Event("notice-leave-planner"));
    if (previous!==page) $("main").scrollTo({top:0,behavior:"instant"});
  }
  window.addEventListener("notice-open-planner",()=>showPage("planner"));
  function showWork() {
    showPage("overview");
    renderOverview();
    $("main").scrollTo({top:0,behavior:"instant"});
  }
  function returnToCalendar() {
    detailedMonth=false;
    openMonth();
    $("main").scrollTo({top:0,behavior:"instant"});
  }
  $("db-overview").onclick=showWork;
  const calendarMenu = $("calendar-menu");
  calendarMenu.addEventListener("beforetoggle", event => {
    if (event.newState !== "open") return;
    const rect = $("calendar-tools").getBoundingClientRect();
    calendarMenu.style.top = (rect.bottom + 6) + "px";
    calendarMenu.style.right = Math.max(10, Math.min(innerWidth - 222, innerWidth - rect.right)) + "px";
  });
  calendarMenu.addEventListener("click", event => {
    if (event.target.closest("button")) calendarMenu.hidePopover();
  });
  $("calendar-stars").onclick=()=>{drawPinned(calendarPriorities(state.data.tasks));$("db-pinned").showModal()};
  $("calendar-load").onclick=()=>openHomeCapacity();
  $("calendar-brief").onclick=openHomeDetails;
  $("db-return").onclick=returnToCalendar;
  $("db-details").onclick=()=>{
    detailedMonth=true;
    setDesk(true);
  };
  $("db-search").onclick=()=>{
    switchToList();
    els.taskSearch.focus();
    els.taskSearch.select();
  };
  window.addEventListener("notice-theme",()=>{
    renderGardenIndex();
    detailedMonth=false;
    redrawCalendar();
    renderOverview();
    if(els.settingsDialog.open) updateThemeOptions();
  });
  window.addEventListener("planner-place-change",()=>{if(monthView.active)renderMonth();else renderOverview()});



  function setDesk(month) {
    if (month && monthView.target) {
      monthView.target = null;
      els.taskList.querySelector(".month-target")?.classList.remove("month-target");
      els.taskList.querySelector(".month-back")?.remove();
    }
    const changed=monthView.active!==month;
    showPage(month?"calendar":"tasks");
    if(changed) $("desk-caption").textContent="";

    if (month) {
      if (state.selectedTasks.size) monthView.listDirty = true;
      state.selectedTasks.clear();
      renderBulkBar();
      renderMonth();
    }
  }

  function monthEntries(tasks, year, month) {
    const days = new Map(), undated = [], ids = new Set();
    for (const task of tasks) {
      if (seriesHidden(task) || task.user_status === "dismissed") continue;
      const seen = new Set();
      function add(point, kind, finished = false) {
        if (!point?.at) return;
        const date = new Date(point.at);
        if (!validDate(date)) return;
        const key = kind + ":" + date.getTime();
        if (seen.has(key)) return;
        seen.add(key);
        if (date.getFullYear() !== year || date.getMonth() !== month) return;
        ids.add(task.id);
        const day = date.getDate();
        if (!days.has(day)) days.set(day, []);
        days.get(day).push({task, kind, when: +date, segmentLocation:point.location || "", done: finished || task.user_status === "done",
          clock: point.precision === "date" || !String(point.at).includes(":") ? "" : pad2(date.getHours()) + ":" + pad2(date.getMinutes())});
      }
      const review = task.display_status === "needs_review";
      if (!task.prep_for) {
        add(task.deadline, review ? "review" : "due");
        add(task.event_start, review ? "review" : "event");
      }
      const plan = task.plan;
      if (plan?.segments?.length) {
        for (const part of plan.segments) if (part.result !== "skip") add(part, "plan", part.result === "complete");
      } else if (plan?.study?.scheduled && plan.study.parts?.length) {
        for (const part of plan.study.parts) add(part, "plan");
      } else add(plan, "plan");
      if (!seen.size && task.prep_for) add(primaryTimepoint(task), "plan");
      if (!seen.size && task.user_status === "open") undated.push({task, kind:"unscheduled"});
    }
    for (const entries of days.values()) entries.sort((a,b) => Number(a.done)-Number(b.done) || a.when-b.when);
    return { days, undated, count: ids.size };
  }

  function revealMonthTask(id, day) {
    if ($("month-day").open) $("month-day").close();
    const task = findTask(id);
    if (!task) return showToast("该事项已更新，请重新选择");
    const buckets = computeBuckets(state.data.tasks);
    monthView.fromOverview=activePage==="overview";
    prepareTaskReveal();
    const archive = buckets.done.indexOf(task);
    if (archive >= 0) {
      state.timeRange = "all";
      state.statusView = "done";
      const doneNow = filteredTasks(state.data.tasks);
      const index = doneNow.findIndex((t) => t.id === id);
      state.archivePage = index >= 0 ? Math.floor(index / 50) : 0;
    } else if (buckets.events.includes(task)) {
      state.timeRange = "all";
      state.filters.kind = "events";
      syncFilterInputs();
    } else if (buckets.review.includes(task)) {
      state.timeRange = "all";
      state.statusView = "review";
    }
    monthView.target = id;
    renderAll();
    const card = Array.from(els.taskList.querySelectorAll("[data-task-id]")).find(c => c.dataset.taskId === id);
    if (!card) return showToast("清单已更新，请重新选择");
    monthView.returnDay = day;
    card.tabIndex = -1;
    card.focus({preventScroll:true});
    card.scrollIntoView({block:"start", behavior:"instant"});
    arrive(card);
  }

  function monthStrip(item, day, full = false) {
    const {task, kind, clock, done} = item;
    const label = [task.starred?"已星标":"", done ? "已完成" : "", categoryName(task.category), monthNames[kind], clock, task.title].filter(Boolean).join(" · ");
    // Keep the underlying task title intact. A roomy single-entry cell can
    // typeset the generated preparation label next to the time instead.
    const title = el("span", {class:"month-text"}, task.title);
    const parts = !full && task.prep_for && task.title.match(/^(.+)( +· +[^·]{1,8})$/);
    if (parts) title.replaceChildren(
      el("span", {class:"month-subject"}, parts[1]),
      el("span", {class:"month-purpose"}, parts[2])
    );
    const btn = el("button", {type:"button", class:"month-strip", "data-kind":done ? "done" : kind, "data-category":task.category,
      "aria-label":label, title:label}, el("span", {class:"month-time"},
        [done ? "✓" : "", full || !clock || kind === "review" ? monthNames[kind] : "", clock].filter(Boolean).join(" ")),
      full&&el("span",{class:"category-label","data-category":task.category},categoryName(task.category)),
      task.starred && priorityIcon(), title);
    btn.onclick = () => revealMonthTask(task.id, day);
    return btn;
  }

  function showMonthDay(day, entries, date = null) {
    monthView.agenda = day;
    monthView.agendaDate = day ? new Date(date||monthView.date) : null;
    if (day) monthView.agendaDate.setDate(day);
    const stamp=monthView.agendaDate;
    $("month-day-title").textContent = (stamp ? stamp.getFullYear()+" 年 "+(stamp.getMonth()+1)+" 月 "+day+" 日" : "未定日期")+" · "+entries.length+" 条";
    const rows=entries.map(item => monthStrip(item,day,true));
    if(!rows.length)rows.push(el("p",{class:"muted"},"当天暂无安排。"));
    $("month-agenda").replaceChildren(...rows);
    if (!$("month-day").open) $("month-day").showModal();
  }

  function renderMonth() {
    if (!monthView.active) return;
    try {
      renderCalendarLayout();
      if (!calendarRoot.hidden) return;
    } catch (error) {
      console.error("主题日历渲染失败",error);
      detailedMonth=true;
      calendarRoot.hidden=true;
      $("month-panel").hidden=false;
      $("month-detail").hidden=false;
      showToast("已切换到明细月历，可在设置中重新选择主题。",{error:true});
    }
    const now = new Date(), year = monthView.date.getFullYear(), month = monthView.date.getMonth();
    const {days, undated, count} = monthEntries(state.data?.tasks || [], year, month);
    const signature=JSON.stringify([year,month,now.toDateString(),monthView.large,
      [...days].map(([key,list])=>[key,list.map(e=>[e.task.id,e.task.title,e.task.category,e.task.starred,e.kind,e.when,e.clock,e.done])]),
      undated.map(e=>[e.task.id,e.task.title,e.task.starred,e.task.category])]);
    if(signature===monthView.drawn)return;
    monthView.drawn=signature;
    $("month-year").value = year;
    $("month-number").value = month;
    $("month-prev").disabled = year === 1900 && month === 0;
    $("month-next").disabled = year === 2199 && month === 11;
    $("month-count").textContent = "本月 "+count+" 项";
    const pending = $("month-undated");
    pending.hidden = !undated.length;
    pending.textContent = "未定日期 " + undated.length + " ›";
    pending.onclick = () => showMonthDay(0, undated);
    const first = (new Date(year,month,1).getDay()+6)%7;
    const length = new Date(year,month+1,0).getDate();
    const grid = document.createDocumentFragment();
    for (let i=0; i<Math.ceil((first+length)/7)*7; i++) {
      const day = i-first+1, date = new Date(year,month,day);
      const cell = el("div", {class:"month-cell"});
      grid.append(cell);
      if (day < 1 || day > length) {
        cell.classList.add("month-out");
        cell.textContent = date.getDate();
        continue;
      }
      const today = sameDay(date,now), entries = days.get(day) || [];
      cell.dataset.count=String(entries.length);
      if (today) cell.classList.add("month-today");
      const label = (month+1)+"月"+day+"日，"+entries.length+"条安排";
      const head = el(entries.length ? "button" : "div", {class:"month-date", id:"month-date-"+day,
        "aria-current":today ? "date" : null, "aria-label":label, type:entries.length ? "button" : null},
        el("span", {}, day), today && el("b", {}, "今天"), entries.length > 0 && el("small", {}, entries.length));
      head.onclick = entries.length ? () => showMonthDay(day,entries) : null;
      cell.append(head);
      const limit=monthView.large?5:entries.length===3?3:2;
      for (const item of entries.slice(0,limit)) cell.append(monthStrip(item,day));
      if (entries.length > limit) {
        const more = el("button",{class:"month-more",type:"button"}, "+ 另有 " + (entries.length-limit) + " 条");
        more.onclick = head.onclick;
        cell.append(more);
      }
    }
    $("desk-caption").textContent="";
    $("month-grid").replaceChildren(grid);
    if ($("month-day").open) showMonthDay(monthView.agenda, monthView.agenda ? days.get(monthView.agenda) || [] : undated);
  }

  // Keep titles readable even when only one or two lines fit in a day cell.
  function previewStrip(event) {
    if (event.pointerType === "touch") return;
    const entering = event.type === "pointerover" || event.type === "focusin";
    const target = entering ? event.target : event.relatedTarget;
    const strip = target?.closest?.(".month-strip");
    const label = strip && $("month-grid").contains(strip) ? strip.title : "";
    const caption = $("desk-caption");
    if (caption.textContent !== label) {
      caption.textContent = label;
      if (label) arrive(caption);
    }
  }
  for (const type of ["pointerover", "pointerout", "focusin", "focusout"]) {
    $("month-grid").addEventListener(type, previewStrip);
  }

  function openMonth() {
    setDesk(true);
    if(!calendarRoot.hidden) {
      monthView.returnDay=null;
      $("main").scrollTo({top:0,behavior:"instant"});
      $("desk-month").focus({preventScroll:true});
      return;
    }
    const target = monthView.returnDay && $("month-date-" + monthView.returnDay);
    if (target) focusBriefTarget(target);
    else $("desk-month").scrollIntoView({block:"nearest"});
    monthView.returnDay = null;
  }

  function changeMonth(date) {
    const panel = $("month-panel");
    const scrolled = panel.getBoundingClientRect().top < (masthead?.offsetHeight || 0);
    const direction=date>monthView.date?10:-10;
    monthView.date = date;
    monthView.returnDay = null;
    renderMonth();
    arrive($("month-grid"),direction);
    arrive($("month-count"));
    if (scrolled) panel.scrollIntoView({block:"start",behavior:"instant"});
  }

  for (let y=1900; y<=2199; y++) $("month-year").add(new Option(y+" 年", y));
  for (let m=0; m<12; m++) $("month-number").add(new Option((m+1)+" 月", m));
  for (const id of ["month-number","month-year"]) $(id).onchange = () =>
    changeMonth(new Date(+$("month-year").value, +$("month-number").value, 1));
  $("month-prev").onclick = () => changeMonth(new Date(monthView.date.getFullYear(), monthView.date.getMonth()-1, 1));
  $("month-next").onclick = () => changeMonth(new Date(monthView.date.getFullYear(), monthView.date.getMonth()+1, 1));
  $("month-now").onclick = () => { changeMonth(new Date()); focusBriefTarget($("month-date-"+monthView.date.getDate())); };
  $("desk-list").onclick = switchToList;
  $("desk-month").onclick = returnToCalendar;
  const density=$("month-density");
  function setDensity(large) {
    monthView.large=large;
    $("month-panel").classList.toggle("expanded-month",large);
    density.setAttribute("aria-pressed",String(large));
    density.title=large?"切换为紧凑月历":"切换为大格月历";
    density.querySelector("span").textContent=large?"紧凑":"大格";
  }
  try {setDensity(localStorage.getItem("notice.month.large")==="1")}catch{setDensity(false)}
  density.onclick=()=>{
    setDensity(!monthView.large);
    try{localStorage.setItem("notice.month.large",monthView.large?"1":"0")}catch{}
    renderMonth();arrive($("month-grid"));
  };
  showWork();
  const masthead = document.querySelector(".topbar");
  if (masthead && window.ResizeObserver) {
    new ResizeObserver(() => document.documentElement.style.setProperty(
      "--desk-top", masthead.offsetHeight+"px")).observe(masthead);
  }

  function renderAll() {
    applyPlannerVisibility();
    const data = state.data;
    const unread=(data?.reminders?.inbox||[]).filter(e=>["未查看","已过期未查看"].includes(e.status));
    $("box-link").textContent = "提醒收件箱" + (unread.length ? " " + unread.length : "") + " ↗";
    renderSyncPill(data);
    renderRunBanner(data);
    renderBanner(data);
    $("db-overview").querySelector("i").hidden=!unread.length && !data?.briefing?.items?.some(i=>!i.read);
    $("db-overview").title=unread.length ? "提醒收件箱 · "+unread.length+" 条未查看" : "今日简报、任务负荷与同步状态";
    renderHabitSuggestions(data?.habit_suggestions);
    const {undated}=monthEntries(data?.tasks||[],monthView.date.getFullYear(),monthView.date.getMonth());
    const pending=$("db-undated");
    pending.hidden=!undated.length;
    pending.textContent="未定日期 "+undated.length+" ›";
    pending.onclick=()=>showMonthDay(0,undated);
    renderCapacity(data);
    renderNoticeChanges(data?.notice_changes);
    renderWechat(data);
    if (data) {
      const selectableIds = new Set(data.tasks.filter((task) =>
        task.user_status === selectionStatus() && !seriesHidden(task)).map((task) => task.id));
      for (const id of [...state.selectedTasks]) {
        if (!selectableIds.has(id)) state.selectedTasks.delete(id);
      }
    }
    if (plannerEnabled()) window.PlannerLocations?.setTasks(data?.tasks || []);
    const buckets = computeBuckets(data?.tasks || []);
    renderBriefing(data);
    if (noticeDialog.open) selectNotice(currentNotice);
    if ($("db-pinned").open) drawPinned(calendarPriorities(data?.tasks || []));
    if ($("day-load").open) $("load-empty").hidden = !els.capacityPanel.hidden;
    renderOverview(buckets);
    if(monthView.active){monthView.listDirty=true;renderMonth()}
    else drawList(buckets);
    if (els.settingsDialog.open && !settingsIsEditing()) renderSettings();
  }

  const actionSuccess = {
    done: "已标记为完成",
    dismissed: "已忽略这条事项",
    reopened: "已恢复为待办",
  };

  async function runTaskAction(taskId, action, body) {
    const response = await postJson(`/api/tasks/${encodeURIComponent(taskId)}/${action}`, body);
    return response;
  }

  function undoHandler(taskId, message) {
    return async () => {
      await runTaskAction(taskId, "status", { status: "open" });
      showToast("已撤销");
      await refreshState();
    };
  }

  function linkedPrepSummary(task) {
    const linked = (state.data?.tasks || []).filter(
      (item) => item.prep_for?.event_id === task.id && item.user_status === "open");
    if (!linked.length) return null;
    const planned = linked.filter((item) => item.plan?.at || item.plan?.segments?.length);
    const done = linked.reduce((total, item) =>
      total + Number(item.plan?.work?.done || item.plan?.study?.done || 0), 0);
    return {
      title: linked[0].title,
      count: linked.length,
      planned_count: planned.length,
      done_minutes: done,
    };
  }

  // ── snooze dialog: short presets or a custom resume time ──────────────────
  // The server clamps every request to the nearest unfinished plan period and
  // to the official-time protection, and returns the actual snoozed_until.
  // These presets only choose the requested time; the label always shows the
  // actual resume time computed from the server-provided snooze_limit.
  const SNOOZE_PRESETS = [
    { minutes: 10, label: "10 分钟后" },
    { minutes: 30, label: "30 分钟后" },
    { minutes: 60, label: "1 小时后" },
    { minutes: 240, label: "4 小时后" },
    { minutes: 1440, label: "24 小时后" },
  ];
  let snoozeUi = null;

  function snoozeCapMs(task) {
    const raw = task && task.snooze_limit;
    if (!raw) return null;
    const value = Date.parse(raw);
    return Number.isFinite(value) ? value : null;
  }

  function snoozeActualMs(task, requestedMs) {
    const cap = snoozeCapMs(task);
    return cap === null ? requestedMs : Math.min(requestedMs, cap);
  }

  function snoozeActualLabel(actualMs) {
    return fmtDateTime(new Date(actualMs).toISOString());
  }

  function snoozeTasks() {
    if (!state.data) return [];
    const wanted = new Set(state.snoozeTaskIds);
    return state.data.tasks.filter((task) => wanted.has(task.id) && task.user_status === "open");
  }

  function snoozeTimeSummary(tasks, requestedMs) {
    const actuals = tasks.map((task) => snoozeActualMs(task, requestedMs));
    const labels = [...new Set(actuals.map(snoozeActualLabel))];
    if (labels.length === 1) return `实际恢复时间：${labels[0]}`;
    return `实际恢复时间：最早 ${snoozeActualLabel(Math.min(...actuals))}，最晚 ${snoozeActualLabel(Math.max(...actuals))}（各条不同）`;
  }

  function ensureSnoozeDialog() {
    if (snoozeUi) return snoozeUi;
    const dialog = el("dialog", { id: "snooze-dialog", class: "dialog dialog--small", "aria-labelledby": "snooze-title" });
    const form = el("form", { id: "snooze-form", class: "dialog__body" });
    const title = el("h2", { id: "snooze-title" }, "稍后提醒");
    const summary = el("p", { id: "snooze-summary", class: "muted" });
    const presets = el("div", { id: "snooze-presets", class: "snooze-presets" });
    const label = el("label", { class: "field", for: "snooze-at" }, "自定义恢复时间（北京时间）");
    const input = el("input", { id: "snooze-at", type: "datetime-local", required: true });
    label.append(input);
    const preview = el("p", { id: "snooze-preview", class: "muted", role: "status" });
    const message = el("p", { id: "snooze-message", class: "muted", role: "status" });
    const cancel = el("button", { id: "snooze-cancel", class: "btn btn-quiet", type: "button" }, "取消");
    const submit = el("button", { id: "snooze-submit", class: "btn btn-primary", type: "submit" }, "按此时间稍后");
    const actions = el("div", { class: "dialog__actions" }, cancel, submit);
    form.append(title, summary, presets, label, preview, message, actions);
    dialog.append(form);
    document.body.append(dialog);
    presets.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-snooze-minutes]");
      if (!button || button.disabled) return;
      submitSnooze({ hours: Number(button.dataset.snoozeMinutes) / 60 });
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const date = new Date(input.value);
      if (!validDate(date)) {
        message.textContent = "请输入有效的恢复时间。";
        return;
      }
      submitSnooze({ until: date.toISOString() });
    });
    input.addEventListener("input", updateSnoozePreview);
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
    dialog.addEventListener("close", () => { state.snoozeTaskIds = []; state.snoozeBulk = false; });
    snoozeUi = { dialog, title, summary, presets, input, preview, message, cancel, submit };
    return snoozeUi;
  }

  function renderSnoozePresets(tasks, nowMs) {
    const ui = snoozeUi;
    if (!ui) return;
    ui.presets.replaceChildren();
    for (const preset of SNOOZE_PRESETS) {
      const requested = nowMs + preset.minutes * 60000;
      const actuals = tasks.map((task) => snoozeActualMs(task, requested));
      const labels = [...new Set(actuals.map(snoozeActualLabel))];
      const actual = labels.length === 1
        ? `实际 ${labels[0]}`
        : `最早 ${snoozeActualLabel(Math.min(...actuals))}（各条不同）`;
      const button = el("button", {
        type: "button",
        class: "btn btn-outline btn-compact",
        dataset: { snoozeMinutes: String(preset.minutes) },
        "aria-label": `${preset.label}，${actual}`,
      }, `${preset.label} · ${actual}`);
      if (actuals.some((value) => value <= nowMs)) {
        button.disabled = true;
        button.title = "已到下一段计划或正式时间，无法再稍后";
      } else if (labels.length > 1) {
        button.title = "各条实际恢复时间不同，提交后逐条显示";
      }
      ui.presets.append(button);
    }
  }

  function updateSnoozePreview() {
    const ui = snoozeUi;
    if (!ui) return;
    const tasks = snoozeTasks();
    if (!tasks.length) return;
    const nowMs = Date.now();
    const raw = new Date(ui.input.value);
    if (!validDate(raw) || raw.getTime() <= nowMs) {
      ui.preview.textContent = "自定义恢复时间需要晚于现在。";
      ui.submit.disabled = true;
      return;
    }
    const requestedMs = raw.getTime();
    const actuals = tasks.map((task) => snoozeActualMs(task, requestedMs));
    if (actuals.some((value) => value <= nowMs)) {
      ui.preview.textContent = tasks.length === 1
        ? "已到下一段计划或正式时间，无法再稍后；请先处理当前事项。"
        : "所选中有事项已到下一段计划或正式时间，整批无法稍后；请取消勾选后再试。";
      ui.submit.disabled = true;
      return;
    }
    let text = snoozeTimeSummary(tasks, requestedMs);
    if (actuals.some((value) => value < requestedMs - 1000)) {
      text += "（受下一段计划或正式时间保护，已提前恢复）";
    }
    ui.preview.textContent = text;
    ui.submit.disabled = false;
  }

  function openSnoozeDialog(taskIds, bulk = false) {
    const ui = ensureSnoozeDialog();
    state.snoozeTaskIds = [...new Set(taskIds)];
    state.snoozeBulk = Boolean(bulk);
    const tasks = snoozeTasks();
    if (!tasks.length) return;
    const single = !state.snoozeBulk;
    ui.title.textContent = single ? `稍后：${tasks[0].title}` : `稍后所选 ${tasks.length} 项`;
    ui.summary.textContent = single
      ? "可选短时或自定义恢复时间；不会越过下一段计划，也不会吞掉正式截止前的提醒。"
      : "每项按自己的下一段计划和正式时间取实际恢复时间；提交后会逐条显示。";
    ui.message.textContent = "";
    const nowMs = Date.now();
    renderSnoozePresets(tasks, nowMs);
    ui.input.value = toLocalInput(new Date(nowMs + 60 * 60000).toISOString());
    updateSnoozePreview();
    if (!ui.dialog.open) ui.dialog.showModal();
  }

  async function submitSnooze(payload) {
    const ui = snoozeUi;
    if (!ui || !state.snoozeTaskIds.length) return;
    const ids = state.snoozeTaskIds.slice();
    const single = !state.snoozeBulk;
    const requestedMs = payload.until ? Date.parse(payload.until) : Date.now() + Number(payload.hours) * 3600000;
    ui.submit.disabled = true;
    ui.message.textContent = "正在保存…";
    for (const button of ui.presets.querySelectorAll("button")) button.disabled = true;
    try {
      let result;
      if (single) {
        result = await postJson(`/api/tasks/${encodeURIComponent(ids[0])}/snooze`, payload);
        const updated = result.task || {};
        const until = updated.snoozed_until;
        const actualMs = until ? Date.parse(until) : NaN;
        let message = Number.isFinite(actualMs) ? `已稍后，实际恢复时间：${fmtDateTime(until)}` : "已稍后";
        if (Number.isFinite(actualMs) && Number.isFinite(requestedMs) && actualMs < requestedMs - 1000) {
          message += "（按下一段计划或正式时间提前恢复）";
        }
        ui.dialog.close();
        state.signature = "";
        await refreshState();
        showToast(message, {
          undo: async () => {
            await postJson(`/api/tasks/${encodeURIComponent(ids[0])}/snooze`, { clear: true });
            showToast("已取消稍后");
            state.signature = "";
            await refreshState();
          },
        });
      } else {
        result = await postJson("/api/tasks/bulk", { ids, action: "snooze", ...payload });
        const items = Array.isArray(result.snoozed) ? result.snoozed : [];
        const stamps = [...new Set(items.map((item) => item.snoozed_until).filter(Boolean))].sort();
        const labels = stamps.length ? stamps.map(fmtDateTime) : ["时间未知"];
        let message = `已批量稍后 ${ids.length} 条`;
        if (labels.length === 1) message += `，实际恢复时间：${labels[0]}`;
        else if (labels.length > 1) message += `，实际恢复时间：${labels[0]} 至 ${labels[labels.length - 1]}（各条不同）`;
        ui.dialog.close();
        state.selectedTasks.clear();
        state.signature = "";
        await refreshState();
        showToast(message, {
          undo: async () => {
            await postJson("/api/tasks/bulk", { ids, action: "undo", undo: result.undo });
            showToast("已撤销批量操作");
            state.signature = "";
            await refreshState();
          },
        });
      }
    } catch (error) {
      ui.message.textContent = error.message || "操作失败，请稍后重试";
      renderSnoozePresets(snoozeTasks(), Date.now());
      updateSnoozePreview();
    }
  }

  async function runSeriesAction(taskId, body) {
    return postJson(`/api/tasks/${encodeURIComponent(taskId)}/series`, body);
  }

  async function handleSeriesCommand(task, command) {
    if (!task) return;
    try {
      if (command === "pause") {
        await runSeriesAction(task.id, { action: "pause" });
        showToast("已暂停系列；不再自动生成新的事项", { undo: async () => {
          await runSeriesAction(task.id, { action: "resume" });
          showToast("已继续系列");
          state.signature = "";
          await refreshState();
        }});
      } else if (command === "resume") {
        await runSeriesAction(task.id, { action: "resume" });
        showToast("已继续系列", { undo: async () => {
          await runSeriesAction(task.id, { action: "pause" });
          showToast("已重新暂停系列");
          state.signature = "";
          await refreshState();
        }});
      } else if (command === "end") {
        if (!window.confirm(`结束重复系列「${task.title}」？\n尚未处理的重复事项会隐藏，自动续期停止；撤销或“恢复系列”可还原。`)) return;
        await runSeriesAction(task.id, { action: "end" });
        showToast("已结束系列；可点撤销恢复", { undo: async () => {
          await runSeriesAction(task.id, { action: "restore" });
          showToast("已恢复系列");
          state.signature = "";
          await refreshState();
        }});
      } else if (command === "restore") {
        await runSeriesAction(task.id, { action: "restore" });
        showToast("已恢复系列", { undo: async () => {
          await runSeriesAction(task.id, { action: "end" });
          showToast("已重新结束系列");
          state.signature = "";
          await refreshState();
        }});
      }
      state.signature = "";
      await refreshState();
    } catch (error) {
      showToast(error.message || "系列操作失败", { error: true });
    }
  }

  async function handleSeriesEndDate(task) {
    if (!task) return;
    const current = task.recurrence?.until_date || "";
    const input = window.prompt(
      "设置重复系列的结束日期（含当天，格式 YYYY-MM-DD；留空清除结束日期）：", current
    );
    if (input === null) return;
    const until = input.trim();
    if (until && !/^\d{4}-\d{2}-\d{2}$/.test(until)) {
      showToast("请输入 YYYY-MM-DD 格式的日期（含当天）", { error: true });
      return;
    }
    try {
      await runSeriesAction(task.id, { action: "set_end", until: until || null });
      showToast(until ? `已设置结束日期：${until}（含当天）` : "已清除结束日期", {
        undo: async () => {
          await runSeriesAction(task.id, { action: "set_end", until: current || null });
          showToast("已恢复原来的结束日期");
          state.signature = "";
          await refreshState();
        },
      });
      state.signature = "";
      await refreshState();
    } catch (error) {
      showToast(error.message || "设置结束日期失败", { error: true });
    }
  }

  let seriesBannerNode = null;

  function renderSeriesBanners(data) {
    let box = seriesBannerNode;
    if (!box || !box.isConnected) {
      box = el("div", { id: "series-banners", class: "series-banners", hidden: true });
      if (els.taskList.parentNode) els.taskList.parentNode.insertBefore(box, els.taskList);
      seriesBannerNode = box;
    }
    box.replaceChildren();
    const groups = new Map();
    for (const task of data?.tasks || []) {
      if (task.user_status !== "open") continue;
      const rule = task.recurrence || {};
      if (rule.paused !== true && rule.ended !== true) continue;
      const key = rule.series_id || task.id;
      let group = groups.get(key);
      if (!group) {
        group = { task, count: 0, ended: false, paused: false };
        groups.set(key, group);
      }
      group.count += 1;
      group.ended = group.ended || rule.ended === true;
      group.paused = group.paused || rule.paused === true;
    }
    if (!groups.size) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.append(el("div", { class: "series-banners__title" }, "已暂停或结束的重复系列"));
    for (const group of groups.values()) {
      const task = group.task;
      const rule = task.recurrence || {};
      const row = el("div", { class: "series-banner", dataset: { seriesRow: rule.series_id || task.id } });
      const copy = el("div", { class: "series-banner__copy" });
      const stateText = group.ended ? "已结束" : "已暂停";
      copy.append(
        el("strong", {}, `${stateText}：${task.title}`),
        el("span", { class: "muted" }, `${recurrenceText(rule)} · 隐藏 ${group.count} 项未处理 · ` +
          (group.ended ? "不再自动生成（可恢复）" : "暂不自动生成")),
      );
      const actions = el("div", { class: "series-banner__actions" });
      if (group.ended) {
        actions.append(el("button", {
          type: "button", class: "btn btn-outline btn-compact",
          dataset: { seriesTask: task.id, seriesAction: "restore" },
        }, "恢复系列"));
      } else {
        actions.append(el("button", {
          type: "button", class: "btn btn-outline btn-compact",
          dataset: { seriesTask: task.id, seriesAction: "resume" },
        }, "继续系列"));
        actions.append(el("button", {
          type: "button", class: "btn btn-subtle btn-compact",
          dataset: { seriesTask: task.id, seriesAction: "end" },
        }, "结束系列"));
      }
      row.append(copy, actions);
      box.append(row);
    }
  }

  async function handleTaskAction(button) {
    const card = button.closest("[data-task-id]");
    if (!card) return;
    const taskId = card.dataset.taskId;
    const action = button.dataset.action;
    const task = findTask(taskId);
    if (!task) return;
    if (action === "edit-task") {
      openEditDialog(task);
      return;
    }
    if (action === "edit-deadline") {
      openDeadlineDialog(task);
      return;
    }
    if (action === "snooze") {
      openSnoozeDialog([taskId]);
      return;
    }
    if (action === "pause-series") {
      await handleSeriesCommand(task, "pause");
      return;
    }
    if (action === "end-series") {
      await handleSeriesCommand(task, "end");
      return;
    }
    if (action === "end-date") {
      await handleSeriesEndDate(task);
      return;
    }
    const previousDisabled = button.disabled;
    button.disabled = true;
    try {
      if (action === "done" || action === "dismiss" || action === "reopen") {
        const nextStatus = action === "reopen" ? "open" : action === "done" ? "done" : "dismissed";
        const body = { status: nextStatus };
        let dismissingPrep = [];
        if (nextStatus === "dismissed" && task.prep_link) {
          const prep = linkedPrepSummary(task);
          if (prep) {
            const disposition = await askPrepDisposition(prep);
            if (!disposition) {
              button.disabled = previousDisabled;
              return;
            }
            body.prep_disposition = disposition;
          }
        }
        const result = await runTaskAction(taskId, "status", body);
        if (nextStatus === "open") {
          showToast(actionSuccess.reopened);
        } else if (result.next_task) {
          const next = result.next_task;
          const nextAt = (next.deadline && next.deadline.at) || (next.event_start && next.event_start.at);
          const nextDay = next.recurrence?.anchor_date
            ? fmtDayWithWeek(new Date(next.recurrence.anchor_date + "T00:00:00+08:00")) : "";
          const nextLabel = nextAt ? fmtDateTime(nextAt) : nextDay;
          if (nextStatus === "dismissed" && result.prep_disposition === "dismiss") {
            dismissingPrep = result.prep_task_ids || [];
            showToast(`已跳过本次并忽略 ${dismissingPrep.length} 份提前准备（下一次已生成，进度保留，可撤销）`, {
              undo: async () => {
                await runTaskAction(taskId, "status", { status: "open" });
                for (const prepId of dismissingPrep) {
                  await runTaskAction(prepId, "status", { status: "open" });
                }
                showToast("已撤销");
                await refreshState();
              },
            });
          } else {
            const prefix = nextStatus === "done" ? "已完成；下一次已生成" : "已跳过本次；下一次已生成";
            showToast(`${prefix}${nextLabel ? `：${nextLabel}` : ""}`, { undo: undoHandler(taskId) });
          }
        } else if (nextStatus === "dismissed" && result.prep_disposition === "dismiss") {
          dismissingPrep = result.prep_task_ids || [];
          showToast(`已忽略日程和 ${dismissingPrep.length} 份提前准备（进度保留，可撤销）`, {
            undo: async () => {
              await runTaskAction(taskId, "status", { status: "open" });
              for (const prepId of dismissingPrep) {
                await runTaskAction(prepId, "status", { status: "open" });
              }
              showToast("已撤销");
              await refreshState();
            },
          });
        } else {
          const message = nextStatus === "done"
            ? actionSuccess.done
            : (task.recurrence ? "已跳过本次" : actionSuccess.dismissed);
          showToast(
            message,
            { undo: undoHandler(taskId) }
          );
        }
      } else if (action === "unsnooze") {
        await runTaskAction(taskId, "snooze", { clear: true });
        showToast("已取消稍后");
      } else if (action === "confirm") {
        await runTaskAction(taskId, "confirm", { confirmed: true });
        showToast("已确认需要处理");
      }
      await refreshState();
    } catch (error) {
      showToast(error.message || "操作失败", { error: true });
      button.disabled = previousDisabled;
    }
  }

  function prepareTaskReveal() {
    setDesk(false);
    state.timeRange = "all";
    state.statusView = "all";
    state.filters = { query: "", source: "" };
    state.archivePage = 0;
    syncFilterInputs();
    state.selectedTasks.clear();
    state.signature = "";
  }

  function revealTask(taskId, { flash = false } = {}) {
    prepareTaskReveal();
    renderAll();
    const card = [...els.taskList.querySelectorAll(".task-card")]
      .find((item) => item.dataset.taskId === taskId);
    if (!card) return false;
    if (flash) {
      card.classList.add("is-new-prep");
      setTimeout(() => card.classList.remove("is-new-prep"), 3600);
    }
    window.requestAnimationFrame(() => {
      card.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    return true;
  }

  async function createEventPreparation(button) {
    const card = button.closest("[data-task-id]");
    const eventId = card?.dataset.taskId;
    if (!eventId) return;
    const select = card.querySelector(".event-prep__select");
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "正在生成…";
    try {
      const result = await postJson(
        `/api/tasks/${encodeURIComponent(eventId)}/prepare`,
        { template: select ? select.value : "" },
      );
      prepareTaskReveal();
      await refreshState();
      for (let i = 0; i < 25 && !findTask(result.task_id); i++) {
        await new Promise((resolve) => setTimeout(resolve, 120));
        await refreshState();
      }
      if (findTask(result.task_id) && revealTask(result.task_id, { flash: true })) {
        showToast(`${result.created ? "已生成" : "已找到"}独立准备任务「${result.task_title}」`);
      } else {
        showToast("准备任务已生成，请刷新页面后查看");
      }
    } catch (error) {
      showToast(error.message || "生成准备任务失败", { error: true });
      button.disabled = false;
      button.textContent = original;
    }
  }

  async function plannerInputRevision() {
    const response = await fetch("/api/planner/context?days=7", { cache: "no-store" });
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok || !data?.ok) throw new Error(data?.error || "读取计划版本失败，请稍后重试");
    return data.input_revision;
  }

  async function chooseStudyCredit(button) {
    if (button.disabled) return;
    button.disabled = true;
    try {
      const inputRevision = await plannerInputRevision();
      const mode = button.dataset.studyCreditMode;
      await postJson("/api/planner/preparation", {
        task_id: button.dataset.studyCreditEvent, input_revision: inputRevision, confirm: true,
        operation: "credit_mode", source_key: button.dataset.studyCreditSource, mode,
      });
      state.historyCache.clear();
      showToast(mode === "counted"
        ? "已计入总复习目标：只计关联后完成的每日准备，每次只计一次。"
        : "已改为独立准备，不计入总复习目标。");
      await refreshState();
    } catch (error) {
      showToast(error.message || "选择未保存", { error: true });
      button.disabled = false;
    }
  }

  async function recordStudyCredit(button) {
    if (button.disabled) return;
    const input = button.closest(".study-credit__partial")?.querySelector("input");
    const minutes = Number(input?.value);
    if (!input || input.value === "" || !Number.isInteger(minutes) || minutes < 0) {
      showToast("请输入实际完成的分钟数（只记部分时须小于该次估时）", { error: true });
      return;
    }
    button.disabled = true;
    try {
      const inputRevision = await plannerInputRevision();
      await postJson("/api/planner/preparation", {
        task_id: button.dataset.studyCreditEvent, input_revision: inputRevision, confirm: true,
        operation: "credit", occurrence_id: button.dataset.studyCreditOccurrence, minutes,
      });
      state.historyCache.clear();
      showToast(minutes ? `已把这次每日准备的 ${minutes} 分钟计入总复习进度` : "已清除这次每日准备的部分进度记录");
      await refreshState();
    } catch (error) {
      showToast(error.message || "进度未记录", { error: true });
      button.disabled = false;
    }
  }

  const planDialog = $("plan-dialog");
  const planStart = $("plan-start");
  const planMinutes = $("plan-minutes");
  const planPreview = $("plan-preview");
  let editingPlan = null;

  function updatePlanPreview() {
    if (!editingPlan) return;
    const start = Date.parse(planStart.value + ":00+08:00");
    const minutes = Number(planMinutes.value);
    if (editingPlan.prep_for) {
      const validStart = Number.isFinite(start) && start > Date.now();
      const validMinutes = Number.isFinite(minutes) && minutes > 0 && minutes <= 43200;
      const limit = Date.parse(editingPlan.plan_info?.limit);
      const hasLimit = Number.isFinite(limit);
      const release = Date.parse(editingPlan.prep_release || "");
      const tooEarly = Number.isFinite(release) && Number.isFinite(start) && start < release;
      const afterLimit = hasLimit && Number.isFinite(start) && start >= limit;
      const overflow = hasLimit && validMinutes && Number.isFinite(start) && !afterLimit &&
        start + minutes * 60000 > limit;
      const need = overflow ? Math.ceil((start + minutes * 60000 - limit) / 60000) : 0;
      const dateOnly = Boolean(editingPlan.prep_limit_date_only);
      const boundText = hasLimit ? fmtDateTime(new Date(limit).toISOString()) : "";
      let hint;
      if (!Number.isFinite(start)) hint = "请选择计划开始时间";
      else if (tooEarly) hint = `这份每日准备属于 ${fmtDayWithWeek(new Date(release))}，不能提前到当天之前安排`;
      else if (start <= Date.now()) hint = "计划开始时间应在现在之后";
      else if (!validMinutes) hint = "请填写大概需要多少分钟（1–43200）";
      else if (afterLimit) hint = `计划开始时间超出了这份准备的安排上限（${prepBoundText(editingPlan) || boundText}）`;
      else if (overflow) hint = `时间不够：还差 ${need} 分钟，才能在这份准备的安排上限（${boundText}）前完成 ${minutes} 分钟`;
      else hint = `提前准备 · 按估时 ${minutes} 分钟 · 无需官方截止` +
        (hasLimit ? ` · 需在 ${boundText} 前完成` +
          (Number.isFinite(limit - minutes * 60000)
            ? `（最晚 ${fmtDateTime(new Date(limit - minutes * 60000).toISOString())} 开始）` : "") : "") +
        (dateOnly ? " · 原日程只写了日期，请核对开始时刻" : "");
      planPreview.textContent = hint;
      planPreview.classList.toggle("plan-error",
        !validStart || !validMinutes || tooEarly || afterLimit || overflow);
      return;
    }
    const limit = Date.parse(editingPlan.plan_info?.limit);
    const latest = limit - minutes * 60000;
    const conflict = start >= limit || start > latest || start <= Date.now();
    const hint = !Number.isFinite(limit) || !Number.isFinite(latest) ? "请核对正式时间和预计耗时" :
      minutes > 0 && minutes <= 43200 ? "最晚建议开始 " + fmtDateTime(new Date(latest).toISOString()) : "保存计划将保留正式时间";
    planPreview.textContent = hint + (conflict ? " · 请调整计划开始时间" : "");
    planPreview.classList.toggle("plan-error",conflict);
  }

  function openPlan(task, suggestedDate) {
    if (!task || !planDialog) return;
    editingPlan = task;
    $("plan-title").textContent = task.title;
    const times = [];
    if (task.prep_for) {
      const estimate = prepEstimatedMinutes(task);
      const bound = prepBoundText(task);
      $("plan-official").textContent = "提前准备 · 无需官方截止时间" +
        (estimate ? ` · 模板建议 ${estimate} 分钟` : "") + (bound ? ` · ${bound}` : "");
    } else {
      if (task.deadline?.at) times.push("官方截止 " + fmtDateTime(task.deadline.at));
      if (task.event_start?.at) times.push("日程开始 " + fmtDateTime(task.event_start.at));
      $("plan-official").textContent = times.join(" · ");
    }
    let startValue = task.plan?.at?.slice(0,16) || "";
    if (!startValue && /^\d{4}-\d{2}-\d{2}$/.test(suggestedDate || "")) {
      const suggested = new Date(suggestedDate + "T09:00:00+08:00");
      if (validDate(suggested) && suggested.getTime() > Date.now() + 60000) {
        startValue = toLocalInput(suggested.toISOString());
      }
    }
    planStart.value = startValue;
    planMinutes.value = task.plan?.minutes || (task.prep_for ? prepEstimatedMinutes(task) : 0);
    $("plan-clear").hidden = !task.plan?.at;
    updatePlanPreview();
    planDialog.showModal();
  }

  async function savePlan(clear) {
    const task = editingPlan;
    if (!task) return;
    if (task.plan?.study && !window.confirm("修改或清除个人计划会移除准备进度及分段提醒。继续吗？")) return;
    if (task.plan?.adoption && !window.confirm(clear
      ? "将清除这项任务的全部排程时段。继续吗？"
      : "将用一个新计划替换这项任务的全部排程时段。继续吗？")) return;
    $("plan-save").disabled = $("plan-clear").disabled = true;
    try {
      await postJson("/api/tasks/" + task.id + "/plan", {
        replace_work: task.plan?.work?.token, replace_study: task.plan?.study?.token, replace_adoption: task.plan?.adoption, expected_limit: task.plan_info?.limit, clear, at:planStart.value + ":00+08:00", minutes:Number(planMinutes.value)
      });
      state.historyCache.delete(task.id);
      planDialog.close();
      showToast(clear ? "已清除计划" : (task.prep_for ? "已安排准备时间" : "计划已保存，正式时间未变"));
      await refreshState();
    } catch (err) {
      planPreview.textContent = err.message;
      planPreview.classList.add("plan-error");
    } finally {
      $("plan-save").disabled = $("plan-clear").disabled = false;
    }
  }
  $("plan-form")?.addEventListener("input",updatePlanPreview);
  $("plan-form")?.addEventListener("submit",event => {event.preventDefault();savePlan(false);});
  $("plan-clear")?.addEventListener("click",() => savePlan(true));
  $("plan-cancel")?.addEventListener("click",() => planDialog.close());

  function openDeadlineDialog(task) {
    state.deadlineTaskId = task.id;
    els.deadlineTaskId.value = task.id;
    els.deadlineInput.value = toLocalInput(task.deadline && task.deadline.at ? task.deadline.at : task.event_start && task.event_start.at ? task.event_start.at : null);
    if (!els.deadlineDialog.open) els.deadlineDialog.showModal();
    setTimeout(() => els.deadlineInput.focus(), 30);
  }

  async function submitDeadline(event) {
    event.preventDefault();
    const taskId = state.deadlineTaskId;
    if (!taskId) return;
    const date = new Date(els.deadlineInput.value);
    if (!validDate(date)) {
      showToast("请输入有效的截止时间", { error: true });
      return;
    }
    els.deadlineInput.disabled = true;
    try {
      await runTaskAction(taskId, "deadline", { at: date.toISOString() });
      els.deadlineDialog.close();
      state.deadlineTaskId = null;
      showToast("截止时间已更新");
      await refreshState();
    } catch (error) {
      showToast(error.message || "保存失败", { error: true });
    } finally {
      els.deadlineInput.disabled = false;
    }
  }

  function openEditDialog(task) {
    state.editBase = Object.fromEntries(["title","action","steps","deadline","event_start","recurrence","user_status"].map(k=>[k,task[k]]));
    state.editTaskId = task.id;
    els.editTaskId.value = task.id;
    els.editTitle.value = task.title || "";
    els.editAction.value = task.action || "";
    els.editSteps.value = (Array.isArray(task.steps) ? task.steps : []).join("\n");
    els.editNl.value = "";
    els.editMessage.textContent = "";
    const parts = [];
    if (task.deadline && task.deadline.at) parts.push(`截止 ${fmtDateTime(task.deadline.at)}`);
    if (task.event_start && task.event_start.at) parts.push(`开始 ${fmtDateTime(task.event_start.at)}`);
    if (!parts.length) parts.push("尚未设置时间");
    parts.push(task.recurrence ? `重复：${task.recurrence_label || recurrenceText(task.recurrence)}` : "不重复");
    els.editCurrentTime.textContent = `当前：${parts.join(" · ")}`;
    if (!els.editDialog.open) els.editDialog.showModal();
    setTimeout(() => els.editTitle.focus(), 30);
  }

  async function submitEdit(event) {
    event.preventDefault();
    const taskId = state.editTaskId;
    if (!taskId) return;
    const title = els.editTitle.value.trim();
    if (!title) {
      els.editMessage.textContent = "标题不能为空。";
      els.editTitle.focus();
      return;
    }
    const steps = els.editSteps.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const nl = els.editNl.value.trim();
    const original = els.editSubmit.textContent;
    els.editSubmit.disabled = true;
    els.editSubmit.textContent = nl ? "AI 识别中…" : "保存中…";
    els.editMessage.textContent = nl ? "AI 正在理解你写的时间或重复规则，请稍候…" : "";
    try {
      const result = await postJson(`/api/tasks/${encodeURIComponent(taskId)}/edit`, {
        title,
        action: els.editAction.value.trim(),
        steps,
        base: state.editBase,
        time_text: nl,
      });
      els.editDialog.close();
      state.editTaskId = null;
      state.signature = "";
      if (!result.changed || result.edit_id == null) {
        // A no-op save has no edit record, so it must not offer 撤销.
        showToast("没有修改，无需保存");
      } else {
        showToast(nl ? "已保存修改，时间/重复规则已更新" : "已保存修改", {
          undo: async () => {
            await postJson(`/api/tasks/${encodeURIComponent(taskId)}/undo-edit`, {
              edit_id: result.edit_id,
            });
            showToast("已撤销本次编辑");
            state.signature = "";
            await refreshState();
          },
        });
      }
      await refreshState();
    } catch (error) {
      els.editMessage.textContent = error.message || "保存失败";
    } finally {
      els.editSubmit.disabled = false;
      els.editSubmit.textContent = original;
    }
  }

  function updateCountdowns() {
    if(document.hidden || monthView.active)return;
    document.querySelectorAll(".countdown[data-due]").forEach((node) => {
      if (node.dataset.precision !== "datetime") return;
      const info = countdownFor({ at: node.dataset.due, precision: "datetime" });
      if (!info) return;
      if(node.textContent!==info.text)node.textContent = info.text;
      node.classList.toggle("is-overdue", info.overdue);
    });
  }

  // ── events & startup ──────────────────────────────────────────────────────
  function openManualDialog() {
    els.manualMessage.textContent = "";
    $("manual-lead").textContent = needsModel(state.data) ? "写下要做的事，稍后再补充时间。" : "AI 会提取任务和时间。多件事可以分行写。";
    els.manualSubmit.textContent = needsModel(state.data) ? "保存到待确认" : "识别并保存";
    if (needsModel(state.data)) els.manualMessage.append("尚未连接模型，可先按原文保存。", localButton("配置模型 API", setupModel));
    const choice=categorySelect();
    choice.id="manual-category";
    $("manual-category-control").replaceChildren(choice);
    choice.onchange=manualHint;
    manualHint();
    if (!els.manualDialog.open) els.manualDialog.showModal();
    setTimeout(() => els.manualText.focus(), 40);
  }

  async function submitManual(event) {
    event.preventDefault();
    const text = els.manualText.value.trim();
    if (!text) {
      els.manualMessage.textContent = "请先写下要记录的事情。";
      els.manualText.focus();
      return;
    }
    const original = els.manualSubmit.textContent;
    els.manualSubmit.disabled = true;
    els.manualSubmit.textContent = "保存中…";
    els.manualMessage.textContent = needsModel(state.data) ? "" : "正在识别任务和时间…";
    try {
      const result = await postJson("/api/tasks/manual", { text, category:$("manual-category")?.value || "" });
      els.manualDialog.close();
      els.manualText.value = "";
      let message = "";
      if (result.created) message = `已添加 ${result.created} 条事项`;
      if (result.updated) message += `${message ? "，" : ""}更新 ${result.updated} 条已有事项`;
      if (result.fallback) message = "AI 识别暂不可用，已按原文保存为待确认";
      else if (Array.isArray(result.warnings) && result.warnings.length) message += "（部分内容需确认）";
      showToast(message || "已保存");
      state.signature = "";
      await refreshState();
    } catch (error) {
      els.manualMessage.textContent = error.message || "手动录入失败";
    } finally {
      els.manualSubmit.disabled = false;
      els.manualSubmit.textContent = original;
    }
  }

  els.openManual.addEventListener("click", openManualDialog);
  els.manualText.addEventListener("input",manualHint);
  els.manualCancel.addEventListener("click", () => els.manualDialog.close());
  els.manualDialog.addEventListener("click", (event) => {
    if (event.target === els.manualDialog) els.manualDialog.close();
  });
  els.manualForm.addEventListener("submit", submitManual);

  els.editCancel.addEventListener("click", () => els.editDialog.close());
  els.editDialog.addEventListener("click", (event) => {
    if (event.target === els.editDialog) els.editDialog.close();
  });
  els.editForm.addEventListener("submit", submitEdit);

  els.habitPanel.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-habit-action]");
    if (!button) return;
    button.disabled = true;
    try {
      if (button.dataset.habitAction === "accept") {
        const result = await postJson("/api/habits/accept", { task_id: button.dataset.taskId });
        showToast(`已设为${result.task.recurrence_label || "每周"}重复，完成这一条后会自动生成下一次`);
      } else {
        await postJson("/api/habits/dismiss", { key: button.dataset.habitKey });
        showToast("已先不用，之后不再为这项重复记录提醒");
      }
      state.signature = "";
      await refreshState();
    } catch (error) {
      showToast(error.message || "操作失败", { error: true });
      button.disabled = false;
    }
  });

  els.capacityPanel.addEventListener("click", async (event) => {
    const dateButton = event.target.closest("button[data-capacity-date]");
    if (dateButton && dateButton.dataset.capacityDate) {
      const date = dateButton.dataset.capacityDate;
      state.capacityDate = state.capacityDate === date ? null : date;
      renderCapacity(state.data);
      if(state.capacityDate)arrive(els.capacityAlert);
      if(event.detail===0) {
        const active=[...els.capacityPanel.querySelectorAll("[data-capacity-date]")].find(b=>b.dataset.capacityDate===date);
        active?.focus({preventScroll:true});
      }
      return;
    }
    const close = event.target.closest("button[data-capacity-close]");
    if (close) {
      state.capacityDate = null;
      renderCapacity(state.data);
      return;
    }
    const planButton = event.target.closest("button[data-capacity-plan]");
    if (planButton) {
      const task = findTask(planButton.dataset.capacityPlan);
      if (task) openPlan(task, state.capacityDate);
      return;
    }
    const taskButton = event.target.closest("button[data-capacity-task]");
    if (taskButton) {
      if (!revealTask(taskButton.dataset.capacityTask, { flash: true })) {
        showToast("没有找到这条任务，请刷新页面", { error: true });
      }
      return;
    }
    const button = event.target.closest("button[data-prepone]");
    if (!button || !button.dataset.taskId) return;
    const task = findTask(button.dataset.taskId);
    if (button.dataset.prepone === "custom") return openPlan(task);
    button.disabled = true;
    try {
      const result = await postJson(
        `/api/tasks/${encodeURIComponent(button.dataset.taskId)}/prepone`,
        { days: Number(button.dataset.days) || 2, expected_limit:task?.plan_info?.limit },
      );
      const movedAt = result.task?.plan?.at;
      showToast(movedAt ? `已安排提前准备：${fmtDateTime(movedAt)}` : "已安排提前准备");
      state.signature = "";
      await refreshState();
    } catch (error) {
      showToast(error.message || "提前失败", { error: true });
      button.disabled = false;
    }
  });

  function applyFilterInputs() {
    state.timeRange = $("task-range").value;
    state.filters = {
      category: $("category-filters").value,
      kind: $("task-kind").value,
      query: els.taskSearch.value,
      source: els.filterSource.value,
    };
    state.archivePage = 0;
    monthView.target = null;
    drawList();
  }
  $("task-more").addEventListener("click", () => {
    const panel = $("task-refine");
    panel.hidden = !panel.hidden;
    $("task-more").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) arrive(panel);
  });
  function filterAfterComposition(event) {
    if(!event.isComposing && state.filters.query!==els.taskSearch.value)applyFilterInputs();
  }
  els.taskSearch.addEventListener("input",filterAfterComposition);
  els.taskSearch.addEventListener("compositionend",filterAfterComposition);
  for (const id of ["task-range", "category-filters", "filter-source", "task-kind"]) {
    $(id).addEventListener("change", applyFilterInputs);
  }
  els.clearFilters.addEventListener("click", clearFilters);
  els.taskSearch.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && hasActiveFilters()) {
      event.preventDefault();
      clearFilters();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    const tag = event.target?.tagName;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || event.target?.isContentEditable) return;
    if (document.querySelector("dialog[open]")) return;
    event.preventDefault();
    if ($("month-day").open) return;
    switchToList();
    els.taskSearch.focus();
    els.taskSearch.select();
  });

  els.taskList.addEventListener("change", (event) => {
    const box = event.target.closest("input[data-select-task]");
    if (!box) return;
    if (box.checked) state.selectedTasks.add(box.dataset.selectTask);
    else state.selectedTasks.delete(box.dataset.selectTask);
    renderBulkBar();
  });
  for (const [button, action] of [
    [els.bulkDone, "done"], [els.bulkDismiss, "dismissed"],
    [els.bulkClearDone, "clear_done"], [els.bulkRestoreDone, "restore_done"],
  ]) {
    button.addEventListener("click", () => runBulkAction(action).catch((error) => {
      showToast(error.message || "批量操作失败", { error: true });
    }));
  }
  els.bulkSnooze.addEventListener("click", () => {
    const ids = selectedBulkTasks().map((task) => task.id);
    if (!ids.length) return;
    openSnoozeDialog(ids, true);
  });
  function syncSelectionBoxes() {
    for (const box of els.taskList.querySelectorAll("input[data-select-task]")) {
      box.checked = state.selectedTasks.has(box.dataset.selectTask);
    }
    renderBulkBar();
  }

  els.bulkAllDone.addEventListener("change", () => {
    if (state.bulkBusy || selectionStatus() !== "done") return;
    const matches = matchingDoneTasks();
    if (matches.length > ARCHIVE_BULK_LIMIT) return renderBulkBar();
    state.selectedTasks.clear();
    state.archiveSelectionScope = null;
    if (els.bulkAllDone.checked) {
      for (const task of matches) state.selectedTasks.add(task.id);
      if (matches.length > renderedSelectableIds().length) state.archiveSelectionScope = archiveScope();
    }
    syncSelectionBoxes();
  });
  els.bulkSelectAll.addEventListener("click", () => {
    const pageIds = renderedSelectableIds();
    if (selectionStatus() === "done" && pageIds.every(id => state.selectedTasks.has(id))) {
      for (const id of pageIds) state.selectedTasks.delete(id);
    } else if (acrossArchivePages()) {
      for (const id of pageIds) state.selectedTasks.add(id);
    } else {
      selectAllVisible(state.selectedTasks, renderedSelectableIds());
    }
    syncSelectionBoxes();
  });
  els.bulkClear.addEventListener("click", () => {
    state.selectedTasks.clear();
    state.signature = "";
    renderAll();
  });

  els.tabs.addEventListener("click", (event) => {
    const tab = event.target.closest("button[data-status]");
    if (!tab || tab.dataset.status === state.statusView) return;
    state.statusView = tab.dataset.status;
    monthView.target = null;
    state.archivePage = 0;
    state.openProofs = new Set();
    state.signature = "";
    renderAll();
    arrive(els.taskList);
  });

  els.taskList.addEventListener("click", (event) => {
    const creditModeButton = event.target.closest("button[data-study-credit-mode]");
    if (creditModeButton) {
      chooseStudyCredit(creditModeButton);
      return;
    }
    const creditProgressButton = event.target.closest("button[data-study-credit-occurrence]");
    if (creditProgressButton) {
      recordStudyCredit(creditProgressButton);
      return;
    }
    const prepCreate = event.target.closest("button[data-prep-create]");
    if (prepCreate) {
      createEventPreparation(prepCreate);
      return;
    }
    const prepView = event.target.closest("button[data-prep-view]");
    if (prepView) {
      if (!revealTask(prepView.dataset.prepView)) {
        showToast("没有找到这条准备任务，请刷新页面", { error: true });
      }
      return;
    }
    const button = event.target.closest("button[data-action]");
    if (button) handleTaskAction(button);
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-series-action]");
    if (!button) return;
    const task = findTask(button.dataset.seriesTask);
    if (!task) return;
    handleSeriesCommand(task, button.dataset.seriesAction);
  });
  els.taskList.addEventListener("toggle", (event) => {
    const details = event.target.closest?.("details[data-history-task]");
    if (!details) return;
    const taskId = details.dataset.historyTask;
    if (details.open) {
      state.openHistories.add(taskId);
      if (!state.historyCache.has(taskId)) loadHistory(taskId);
    } else {
      state.openHistories.delete(taskId);
    }
  }, true);

  els.syncNow.addEventListener("click", async () => {
    if (needsModel(state.data)) return setupModel();
    if (state.data && !state.data.sources.some(s => s.enabled)) return openWechatDialog();
    const original = $("sync-action").textContent;
    els.syncNow.disabled = true;
    $("sync-action").textContent = "已请求同步";
    try {
      await postJson("/api/sync", {});
      showToast("已请求后台立即同步");
      setTimeout(refreshState, 900);
      setTimeout(refreshState, 2800);
    } catch (error) {
      showToast(error.message || "无法请求同步", { error: true });
    } finally {
      setTimeout(() => {
        els.syncNow.disabled = Boolean(state.data && !state.data.runtime?.worker_running);
        $("sync-action").textContent = original;
      }, 1800);
    }
  });

  els.openSettings.addEventListener("click", () => openSettings());
  els.settingsContent.addEventListener("click", (event) => {
    const themeButton = event.target.closest("button[data-theme-choice]");
    if (themeButton) {
      const api = window.NoticeTheme;
      if (!api) return;
      api.apply(themeButton.dataset.themeChoice);
      updateThemeOptions();
      themeButton.focus({ preventScroll:true });
      return;
    }
    const actionButton = event.target.closest("button[data-backup-action]");
    if (actionButton) {
      createBackupFromUI(actionButton);
      return;
    }
    const restoreButton = event.target.closest("button[data-backup-restore]");
    if (restoreButton) { restoreBackupFromUI(restoreButton, restoreButton.dataset.backupRestore); return; }
    const diagnosticsButton = event.target.closest("button[data-diagnostics-action]");
    if (diagnosticsButton) { copyDiagnostics(diagnosticsButton); return; }
    const profileImport = event.target.closest("button[data-profile-import]");
    if (profileImport) { els.profileFile.click(); return; }
    const qqAck = event.target.closest("button[data-qq-ack]");
    if (qqAck) { ackQQGap(qqAck); return; }
  });
  els.closeSettings.addEventListener("click", closeSettings);
  els.profileFile.addEventListener("change", importProfileFromFile);
  els.settingsDialog.addEventListener("click", (event) => {
    if (event.target === els.settingsDialog) closeSettings();
  });
  if ($("profile-dialog")) {
    $("profile-dialog-close").addEventListener("click", closeProfileDialog);
    $("profile-fields-cancel").addEventListener("click", closeProfileDialog);
    $("profile-fields-form").addEventListener("submit", submitProfileFields);
    $("profile-dialog").addEventListener("click", (event) => {
      if (event.target === $("profile-dialog")) closeProfileDialog();
    });
  }
  if ($("llm-provider-dialog")) {
    $("llm-provider-close").addEventListener("click", closeProviderEditor);
    $("llm-provider-cancel").addEventListener("click", closeProviderEditor);
    $("llm-provider-form").addEventListener("submit", submitProviderEditor);
    $("llm-provider-fetch").addEventListener("click", fetchProviderEditorModels);
    $("llm-provider-test").addEventListener("click", testProviderConnection);
    $("llm-provider-delete").addEventListener("click", deleteProviderEditor);
    $("llm-provider-preset").addEventListener("change", () => {
      $("llm-provider-key").value = "";
      $("llm-provider-test-result").textContent = "";
      syncProviderEditorPreset();
    });
    $("llm-provider-base").addEventListener("input", () => {
      $("llm-provider-key").value = "";
      $("llm-provider-test-result").textContent = "";
    });
    $("llm-provider-key-toggle").addEventListener("click", async () => {
      const input = $("llm-provider-key");
      const button = $("llm-provider-key-toggle");
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      button.textContent = reveal ? "隐藏" : "显示";
      button.setAttribute("aria-label", reveal ? "隐藏 API Key" : "显示 API Key");
      input.focus();
    });
    $("llm-provider-dialog").addEventListener("click", (event) => {
      if (event.target === $("llm-provider-dialog")) closeProviderEditor();
    });
  }
  els.deadlineCancel.addEventListener("click", () => {
    els.deadlineDialog.close();
    state.deadlineTaskId = null;
  });
  els.deadlineDialog.addEventListener("click", (event) => {
    if (event.target === els.deadlineDialog) els.deadlineDialog.close();
  });
  els.deadlineForm.addEventListener("submit", submitDeadline);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshState();
  });
  window.addEventListener("focus", refreshState);
  syncFilterInputs();

  refreshState();
  setInterval(() => {
    if (!document.hidden) refreshState();
  }, POLL_MS);
  setInterval(updateCountdowns, 30000);
  setInterval(()=>{
    if(document.hidden)return;
    renderOverview();
    const tasks = state.data?.tasks || [];
    if ($("db-pinned").open) drawPinned(calendarPriorities(tasks));
    if (monthView.active && !calendarRoot.hidden && (!sameDay(lastCalendarDay,new Date()) ||
        tasks.some(task => task.starred && task.user_status === "open"))) renderMonth();
  },30000);
})();
