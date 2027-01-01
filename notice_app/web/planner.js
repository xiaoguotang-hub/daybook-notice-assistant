/* 任务排程 M1 前端：只读预览、双时间轴、滑块/时间输入、临时草稿。
   所有服务端/任务文本都用 textContent 写入 DOM，不拼 innerHTML。 */
(() => {
  "use strict";

  const STORE_KEY = "notice_assistant.planner.draft.v1";
  const DEFAULT_STOP = "20:00";
  const DEFAULT_AVAILABILITY_START = "08:00";
  const DEFAULT_AVAILABILITY_END = "23:00";
  const SAMPLE_FALLBACK_DATE = "2026-12-28";
  const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  const $ = (id) => document.getElementById(id);

  function byId(id) {
    const node = document.getElementById(id);
    if (!node) throw new Error("planner missing element: " + id);
    return node;
  }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function makeButton(className, text, onClick) {
    const node = make("button", className, text);
    node.type = "button";
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  function parseClock(text) {
    const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(String(text || ""));
    if (!match) return null;
    return Number(match[1]) * 60 + Number(match[2]);
  }

  function clockText(total) {
    const value = ((Number(total) % 1440) + 1440) % 1440;
    return String(Math.floor(value / 60)).padStart(2, "0") + ":" + String(value % 60).padStart(2, "0");
  }

  function isoClock(iso) {
    return typeof iso === "string" && iso.length >= 16 ? iso.slice(11, 16) : "--:--";
  }

  function isoDate(iso) {
    return typeof iso === "string" && iso.length >= 10 ? iso.slice(0, 10) : "";
  }

  function displayDate(dateText) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateText || "")) return dateText || "";
    const date = new Date(dateText + "T00:00:00Z");
    if (Number.isNaN(date.getTime())) return dateText;
    return `${Number(dateText.slice(5, 7))}月${Number(dateText.slice(8, 10))}日 ${WEEKDAYS[date.getUTCDay()]}`;
  }

  function displayDeadline(iso) {
    if (!iso) return "未定";
    return `${iso.slice(5, 10)} ${isoClock(iso)}`;
  }

  function localToday() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, "0");
    const d = String(now.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }

  function dayBefore(isoDateText) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(isoDateText || "")) return "";
    const date = new Date(isoDateText + "T00:00:00Z");
    if (Number.isNaN(date.getTime())) return "";
    date.setUTCDate(date.getUTCDate() - 1);
    return date.toISOString().slice(0, 10);
  }

  function toneFor(taskId) {
    let total = 0;
    for (const ch of String(taskId)) total = (total + ch.codePointAt(0)) % 6;
    return total;
  }

  function plannerUid(prefix) {
    return prefix + "-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 7);
  }

  function normalizeM2(raw) {
    const source = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
    const rules = Array.isArray(source.weekly_classes) ? source.weekly_classes : [];
    const exceptions = Array.isArray(source.timetable_exceptions) ? source.timetable_exceptions : [];
    const resources = Array.isArray(source.resources) ? source.resources : [];
    const resourceWindows = Array.isArray(source.resource_windows) ? source.resource_windows : [];
    const travel = Array.isArray(source.travel_times) ? source.travel_times : [];
    const locks = Array.isArray(source.locked_blocks) ? source.locked_blocks : [];
    const taskRules = source.task_rules && typeof source.task_rules === "object" && !Array.isArray(source.task_rules)
      ? source.task_rules : {};
    const cleanRules = rules.filter((r) => r && typeof r === "object").map((r) => ({
      id: typeof r.id === "string" && r.id ? r.id : plannerUid("rule"),
      title: String(r.title || ""),
      weekday: Number(r.weekday) >= 1 && Number(r.weekday) <= 7 ? Number(r.weekday) : 1,
      start: parseClock(r.start) === null ? "19:00" : r.start,
      end: parseClock(r.end) === null ? "20:00" : r.end,
      weeks: ["all", "odd", "even"].includes(r.weeks) ? r.weeks : "all",
      skip_exam_weeks: Boolean(r.skip_exam_weeks),
      location: String(r.location || ""),
      resources: Array.isArray(r.resources) ? r.resources.map(String) : [],
      week_list: Array.isArray(r.week_list)
        ? Array.from(new Set(r.week_list.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 60))).sort((a, b) => a - b)
        : [],
      week_text: typeof r.week_text === "string" ? r.week_text : "",
      teachers: Array.isArray(r.teachers) ? r.teachers.map(String) : [],
      source: typeof r.source === "string" ? r.source : "",
      manual_override: Boolean(r.manual_override),
    }));
    const cleanExceptions = exceptions.filter((e) => e && typeof e === "object").map((e) => ({
      kind: ["cancel", "override", "add"].includes(e.kind) ? e.kind : "cancel",
      date: typeof e.date === "string" ? e.date : "",
      rule_id: String(e.rule_id || ""),
      title: String(e.title || ""),
      start: parseClock(e.start) === null ? "" : e.start,
      end: parseClock(e.end) === null ? "" : e.end,
      location: String(e.location || ""),
    }));
    const cleanResources = resources.filter((r) => r && typeof r === "object").map((r) => ({
      id: typeof r.id === "string" && r.id ? r.id : plannerUid("res"),
      name: String(r.name || ""),
      kind: ["place", "equipment"].includes(r.kind) ? r.kind : "equipment",
    }));
    const cleanWindows = resourceWindows.filter((w) => w && typeof w === "object").map((w) => ({
      resource_id: String(w.resource_id || ""),
      date: typeof w.date === "string" ? w.date : "",
      start: parseClock(w.start) === null ? "19:00" : w.start,
      end: parseClock(w.end) === null ? "20:00" : w.end,
    }));
    const cleanTravel = travel.filter((t) => t && typeof t === "object").map((t) => ({
      from: String(t.from || ""),
      to: String(t.to || ""),
      minutes: Number.isFinite(Number(t.minutes)) ? Number(t.minutes) : 15,
    }));
    const cleanLocks = locks.filter((l) => l && typeof l === "object").map((l) => ({
      task_id: String(l.task_id || ""),
      date: typeof l.date === "string" ? l.date : "",
      start: parseClock(l.start) === null ? "19:00" : l.start,
      end: parseClock(l.end) === null ? "19:30" : l.end,
    }));
    return {
      term_start: typeof source.term_start === "string" ? source.term_start : "",
      exam_weeks: Array.isArray(source.exam_weeks) ? source.exam_weeks.filter((d) => typeof d === "string") : [],
      weekly_classes: cleanRules,
      timetable_exceptions: cleanExceptions,
      resources: cleanResources,
      resource_windows: cleanWindows,
      travel_times: cleanTravel,
      task_rules: JSON.parse(JSON.stringify(taskRules)),
      locked_blocks: cleanLocks,
      ics_text: typeof source.ics_text === "string" ? source.ics_text : "",
      ics_include: Boolean(source.ics_include),
    };
  }

  function normalizeDraft(raw) {
    const draft = raw && typeof raw === "object" ? raw : {};
    const result = {
      mode: draft.mode === "sample" ? "sample" : "real",
      scenario: typeof draft.scenario === "string" && draft.scenario ? draft.scenario : "base",
      weeks: [1,2,4,8].includes(draft.weeks) ? draft.weeks : 1,
      stop: parseClock(draft.stop) === null ? DEFAULT_STOP : draft.stop,
      stopDate: typeof draft.stopDate === "string" && /^\d{4}-\d{2}-\d{2}$/.test(draft.stopDate) ? draft.stopDate : null,
      availability: Array.isArray(draft.availability)
        ? draft.availability
            .filter((item) => Array.isArray(item) && item.length === 3)
            .map((item) => [String(item[0] || ""), String(item[1] || ""), String(item[2] || "")])
        : null,
      availability_filled_until:
        typeof draft.availability_filled_until === "string" &&
        /^\d{4}-\d{2}-\d{2}$/.test(draft.availability_filled_until)
          ? draft.availability_filled_until : "",
      durations: {},
      m2: normalizeM2(draft.m2),
    };
    if (draft.durations && typeof draft.durations === "object" && !Array.isArray(draft.durations)) {
      for (const [key, value] of Object.entries(draft.durations)) {
        if (Number.isInteger(value) && value >= 0 && value <= 1440) result.durations[key] = value;
      }
    }
    return result;
  }

  // ---- local draft sync: content equality + revision conflict detection ----
  function canonicalJson(value) {
    if (value === undefined) return "u";
    if (value === null) return "null";
    if (Array.isArray(value)) return "[" + value.map(canonicalJson).join(",") + "]";
    if (typeof value === "object") {
      const keys = Object.keys(value).filter((key) => value[key] !== undefined).sort();
      return "{" + keys.map((key) => JSON.stringify(key) + ":" + canonicalJson(value[key])).join(",") + "}";
    }
    return JSON.stringify(value);
  }

  // Three-way merge for the JSON-shaped draft.  Plain objects (durations,
  // task_rules, ...) merge per key; arrays and scalars are atomic and are
  // reported as conflicts when both tabs changed them differently.
  function threeWayMerge(base, local, remote) {
    const conflicts = [];
    const owns = (value, key) => value !== null && typeof value === "object" && Object.prototype.hasOwnProperty.call(value, key);
    const read = (value, key) => owns(value, key) ? value[key] : undefined;
    const plain = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
    const copy = (value) => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
    const same = (left, right) => canonicalJson(left) === canonicalJson(right);
    const walk = (b, l, r, path) => {
      if (same(l, r)) return copy(l);
      if (same(l, b)) return copy(r);
      if (same(r, b)) return copy(l);
      if (plain(l) && plain(r) && (b === undefined || plain(b))) {
        const out = {};
        const keys = new Set([...Object.keys(b || {}), ...Object.keys(l), ...Object.keys(r)]);
        for (const key of keys) {
          const merged = walk(read(b, key), read(l, key), read(r, key), path.concat(key));
          if (merged !== undefined) out[key] = merged;
        }
        return out;
      }
      conflicts.push(path);
      return copy(l);
    };
    const value = walk(base, local, remote, []);
    return { ok: conflicts.length === 0, value, conflicts };
  }

  // Stored draft = normalized draft + private `_rev` / `_savedAt`.  Older raw
  // drafts (without `_rev`) use a content-derived revision, so the first save
  // after upgrading is still conflict-checked against the legacy content.
  function readDraftStorage(storage, key) {
    let raw;
    try {
      raw = storage.getItem(key);
    } catch (_) {
      return { available: false, exists: false, corrupt: false, content: normalizeDraft(null), rev: "" };
    }
    if (raw === null || raw === undefined) {
      return { available: true, exists: false, corrupt: false, content: normalizeDraft(null), rev: "" };
    }
    let parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (_) {
      return { available: true, exists: true, corrupt: true, content: normalizeDraft(null), rev: "corrupt" };
    }
    const content = normalizeDraft(parsed);
    const custom = parsed && typeof parsed === "object" && typeof parsed._rev === "string" && parsed._rev ? parsed._rev : "";
    return { available: true, exists: true, corrupt: false, content, rev: custom || ("legacy:" + canonicalJson(content)) };
  }

  // The keeper owns the last stored content/rev of this tab.  commit() only
  // writes when the *content* changed and the stored revision is still the
  // one this tab loaded/saved; otherwise it returns a conflict and writes
  // nothing.  sync() rebases an unmodified tab onto a newer stored draft.
  function createDraftKeeper(storage, key) {
    const pageToken = "tab-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    let revisionSeq = 0;
    let lastSaved = "";
    let knownRev = "";
    let pending = null;

    function read() { return readDraftStorage(storage, key); }
    function nextRevision() { revisionSeq += 1; return pageToken + ":" + revisionSeq; }

    function load() {
      const stored = read();
      if (!stored.available) {
        lastSaved = canonicalJson(normalizeDraft(null));
        knownRev = "";
        return { draft: normalizeDraft(null), available: false };
      }
      const content = stored.exists && !stored.corrupt ? stored.content : normalizeDraft(null);
      lastSaved = canonicalJson(content);
      knownRev = stored.rev;
      return { draft: content, available: true, rev: stored.rev, corrupt: stored.corrupt };
    }

    function persist(draft, content) {
      const rev = nextRevision();
      try {
        storage.setItem(key, JSON.stringify(Object.assign({}, draft, { _rev: rev, _savedAt: new Date().toISOString() })));
      } catch (_) {
        return { status: "error" };
      }
      const verified = read();
      if (!verified.available || verified.rev !== rev) {
        pending = {
          baseContent: lastSaved,
          localContent: content,
          remoteContent: verified.available ? canonicalJson(verified.content) : lastSaved,
          remoteRev: verified.available ? verified.rev : "",
          conflicts: null,
        };
        return { status: "conflict", conflict: pending };
      }
      knownRev = rev;
      lastSaved = content;
      pending = null;
      return { status: "saved", rev };
    }

    function commit(draft) {
      const content = canonicalJson(draft);
      const stored = read();
      if (!stored.available) {
        lastSaved = content;
        return { status: "memory" };
      }
      if (pending) {
        if (stored.rev !== pending.remoteRev) {
          pending.remoteContent = canonicalJson(stored.content);
          pending.remoteRev = stored.rev;
        }
        pending.localContent = content;
        return { status: "conflict", conflict: pending };
      }
      if (content === lastSaved) return { status: "unchanged" };
      if (stored.rev !== knownRev) {
        if (stored.content === lastSaved) {
          knownRev = stored.rev;
        } else if (stored.content === content) {
          knownRev = stored.rev;
          lastSaved = content;
          return { status: "converged" };
        } else {
          pending = {
            baseContent: lastSaved,
            localContent: content,
            remoteContent: canonicalJson(stored.content),
            remoteRev: stored.rev,
            conflicts: null,
          };
          return { status: "conflict", conflict: pending };
        }
      }
      return persist(draft, content);
    }

    function sync(draft) {
      const stored = read();
      if (!stored.available) return { status: "unavailable" };
      const content = canonicalJson(draft);
      const incoming = stored.exists && !stored.corrupt ? stored.content : normalizeDraft(null);
      if (stored.rev === knownRev) {
        if (pending && pending.remoteRev === stored.rev) return { status: "conflict", conflict: pending };
        if (pending) { pending = null; return { status: "cleared" }; }
        return { status: "same" };
      }
      if (canonicalJson(incoming) === lastSaved) {
        knownRev = stored.rev;
        if (pending) { pending = null; return { status: "cleared" }; }
        return { status: "same" };
      }
      if (canonicalJson(incoming) === content) {
        knownRev = stored.rev;
        lastSaved = content;
        pending = null;
        return { status: "same" };
      }
      if (content === lastSaved) {
        lastSaved = canonicalJson(incoming);
        knownRev = stored.rev;
        pending = null;
        return { status: "adopted", draft: incoming };
      }
      pending = {
        baseContent: lastSaved,
        localContent: content,
        remoteContent: canonicalJson(incoming),
        remoteRev: stored.rev,
        conflicts: null,
      };
      return { status: "conflict", conflict: pending };
    }

    function resolve(draft, action) {
      const stored = read();
      if (!stored.available) {
        pending = null;
        lastSaved = canonicalJson(draft);
        return { status: "memory" };
      }
      const content = canonicalJson(draft);
      if (action === "remote") {
        const incoming = stored.exists && !stored.corrupt ? stored.content : normalizeDraft(null);
        lastSaved = canonicalJson(incoming);
        knownRev = stored.rev;
        pending = null;
        return { status: "adopted", draft: incoming };
      }
      if (action === "local") {
        const written = persist(draft, content);
        return written.status === "saved" ? { status: "written", rev: written.rev } : written;
      }
      if (action === "merge") {
        const base = pending ? pending.baseContent : lastSaved;
        let baseValue;
        try { baseValue = JSON.parse(base); } catch (_) { baseValue = normalizeDraft(null); }
        const remoteValue = stored.exists && !stored.corrupt ? stored.content : normalizeDraft(null);
        const merged = threeWayMerge(baseValue, JSON.parse(content), remoteValue);
        if (!merged.ok) {
          if (!pending) {
            pending = { baseContent: base, localContent: content, remoteContent: canonicalJson(remoteValue), remoteRev: stored.rev, conflicts: null };
          }
          pending.conflicts = merged.conflicts;
          pending.localContent = content;
          pending.remoteContent = canonicalJson(remoteValue);
          pending.remoteRev = stored.rev;
          return { status: "merge-conflict", conflicts: merged.conflicts, conflict: pending };
        }
        const mergedDraft = normalizeDraft(merged.value);
        const mergedContent = canonicalJson(mergedDraft);
        const written = persist(mergedDraft, mergedContent);
        if (written.status !== "saved") return written;
        return { status: "merged", draft: mergedDraft, rev: written.rev };
      }
      return pending ? { status: "conflict", conflict: pending } : { status: "same" };
    }

    return {
      load, commit, sync, resolve,
      conflict: () => pending,
      knownRevision: () => knownRev,
      lastSavedContent: () => lastSaved,
    };
  }

  const draftStorage = {
    getItem: (key) => localStorage.getItem(key),
    setItem: (key, value) => localStorage.setItem(key, value),
  };
  const draftKeeper = createDraftKeeper(draftStorage, STORE_KEY);
  let draft = draftKeeper.load().draft;
  let context = null;
  let pendingContext = null;
  let currentResult = null;
  let sampleMeta = null;
  let stickyBanner = null;
  let missingSignature = "";
  let enabled = false;
  let bound = false;
  let refreshInterval = null;
  let contextLoadSeq = 0;
  let previewSeq = 0;
  let previewTimer = null;
  let previewController = null;
  let backgroundInFlight = false;
  let refreshing = false;
  let lastTasksKey = null;
  const NIGHT_END = 1439;
  let sliderBounds = { min: 19 * 60, max: NIGHT_END };
  let m2EditorReady = false;
  let m2TaskSignature = "";
  let m2Catalog = [];
  let pdfPreview = null;
  let pdfConfirmPending = false;

  const shell = document.querySelector(".planner-shell");
  function showPage(page) {
    if (draft.mode === "sample" && !["home", "analysis"].includes(page)) page = "home";
    shell.dataset.page = page;
    for (const tab of shell.querySelectorAll("[data-tab]")) {
      if (tab.dataset.tab === page) tab.setAttribute("aria-current","page");
      else tab.removeAttribute("aria-current");
    }
    if (page === "rules") refreshPlaces();
    if (page === "calendar" && $("planner-m2-details")) {
      byId("planner-m2-details").open=true;
      renderCourseWeek(currentResult?.mode==="real"?currentResult:null);
    }
    if (page === "time") {byId("planner-setup").open=true;renderWindows()}
    if (dialogOpen()) document.getElementById("main")?.scrollTo({top:0,behavior:"instant"});
  }

  function saveDraft() {
    const result = draftKeeper.commit(draft);
    renderDraftConflict();
    if (result.status === "error") {
      setStickyBanner({ kind: "error", message: "本机草稿保存失败（浏览器存储不可用或已满），本次修改尚未写入。" });
    }
    return result.status;
  }

  const DRAFT_FIELD_LABELS = {
    mode: "数据来源", scenario: "样例情景", weeks: "准备周数", stop: "收工时间", stopDate: "收工日期",
    availability: "可用时段", durations: "估时",
  };
  const DRAFT_M2_LABELS = {
    term_start: "学期起始日", exam_weeks: "考试周", weekly_classes: "周表课程", timetable_exceptions: "课表例外",
    resources: "资源", resource_windows: "资源可用时段", travel_times: "通勤时间", task_rules: "任务补录规则",
    locked_blocks: "锁定块", ics_text: "ICS 文本", ics_include: "ICS 纳入",
  };

  function changedDraftLabels(baseContent, content) {
    let base = {};
    let next = {};
    try {
      base = JSON.parse(typeof baseContent === "string" ? baseContent : canonicalJson(baseContent)) || {};
      next = JSON.parse(typeof content === "string" ? content : canonicalJson(content)) || {};
    } catch (_) {
      return [];
    }
    const labels = [];
    const keys = new Set([...Object.keys(base), ...Object.keys(next)]);
    for (const key of keys) {
      if (key === "m2") continue;
      if (canonicalJson(base[key]) !== canonicalJson(next[key])) labels.push(DRAFT_FIELD_LABELS[key] || key);
    }
    const baseM2 = base.m2 || {};
    const nextM2 = next.m2 || {};
    const m2Keys = new Set([...Object.keys(baseM2), ...Object.keys(nextM2)]);
    for (const key of m2Keys) {
      if (canonicalJson(baseM2[key]) !== canonicalJson(nextM2[key])) labels.push(DRAFT_M2_LABELS[key] || ("m2." + key));
    }
    return labels;
  }

  function draftConflictPathLabel(path) {
    const parts = Array.isArray(path) ? path : [];
    if (!parts.length) return "草稿";
    if (parts[0] === "m2") {
      const label = DRAFT_M2_LABELS[parts[1]] || ("m2." + parts[1]);
      if (parts.length <= 2) return label;
      if (parts[1] === "task_rules" && parts.length >= 4) return label + "（" + parts[2] + " · " + parts.slice(3).join(".") + "）";
      return label + "（" + parts.slice(2).join(".") + "）";
    }
    const base = DRAFT_FIELD_LABELS[parts[0]] || parts[0];
    return parts.length > 1 ? base + "（" + parts.slice(1).join(".") + "）" : base;
  }

  function renderDraftConflict() {
    const conflict = draftKeeper.conflict();
    let box = $("planner-draft-conflict");
    if (!conflict) {
      if (box) box.hidden = true;
      return;
    }
    if (!box) {
      const anchor = $("planner-data-banner");
      if (!anchor || !anchor.parentNode) return;
      box = make("div", "planner-banner planner-draft-conflict");
      box.id = "planner-draft-conflict";
      box.setAttribute("role", "alert");
      box.style.flexDirection = "column";
      box.style.alignItems = "stretch";
      anchor.after(box);
    }
    box.replaceChildren();
    box.hidden = false;
    const info = make("div", "planner-draft-conflict__info");
    info.append(make("strong", "", "草稿冲突：其他标签页也修改了本机草稿，尚未写入任何一边。"));
    const localLabels = changedDraftLabels(conflict.baseContent, conflict.localContent);
    const remoteLabels = changedDraftLabels(conflict.baseContent, conflict.remoteContent);
    info.append(make("p", "", `本页改了：${localLabels.join("、") || "（已变化）"}；其他页改了：${remoteLabels.join("、") || "（已变化）"}。`));
    if (Array.isArray(conflict.conflicts) && conflict.conflicts.length) {
      const names = Array.from(new Set(conflict.conflicts.map(draftConflictPathLabel)));
      info.append(make("p", "", `无法自动合并（两边都改了）：${names.join("、")}。请选择保留哪一边；不会静默覆盖。`));
    } else {
      info.append(make("p", "", "可以点“合并两边修改”保留双方改动，也可以明确选择只保留一边。"));
    }
    const actions = make("div", "planner-m2-inline");
    actions.style.display = "flex";
    actions.style.flexWrap = "wrap";
    actions.style.gap = "6px";
    const merge = makeButton("btn btn-outline btn-compact", "合并两边修改", () => resolveDraftConflict("merge"));
    merge.dataset.draftConflictAction = "merge";
    const remote = makeButton("btn btn-outline btn-compact", "采用其他标签页的草稿", () => resolveDraftConflict("remote"));
    remote.dataset.draftConflictAction = "remote";
    const local = makeButton("btn btn-quiet btn-compact", "保留本页并覆盖其他标签页", () => resolveDraftConflict("local"));
    local.dataset.draftConflictAction = "local";
    actions.append(merge, remote, local);
    box.append(info, actions);
  }

  function resolveDraftConflict(action) {
    const result = draftKeeper.resolve(draft, action);
    if (result.status === "adopted" || result.status === "merged") {
      draft = normalizeDraft(result.draft);
      refreshPlaces();
      missingSignature = "";
      if (dialogOpen()) {
        syncModeUI();
        renderSetup(true);
        schedulePreview(0);
      } else {
        syncModeUI();
      }
      setStatus(action === "merge" ? "已合并两边修改并写入本机草稿。" : "已采用其他标签页的草稿。", false);
    } else if (result.status === "written") {
      setStatus("已保留本页修改，并覆盖了其他标签页的草稿。", false);
    }
    renderDraftConflict();
    return result;
  }

  function adoptExternalDraft(nextDraft) {
    draft = normalizeDraft(nextDraft);
    refreshPlaces();
    missingSignature = "";
    if (dialogOpen()) {
      syncModeUI();
      if (draft.mode === "real") renderSetup(true);
      schedulePreview(0);
    } else {
      syncModeUI();
    }
  }

  function syncDraftFromStorage() {
    const result = draftKeeper.sync(draft);
    if (result.status === "adopted") {
      adoptExternalDraft(result.draft);
      renderDraftConflict();
      return true;
    }
    if (result.status === "conflict" || result.status === "cleared") renderDraftConflict();
    return false;
  }

  function dialogOpen() {
    const dialog = $("planner-dialog");
    return Boolean(dialog && !dialog.hidden);
  }

  function backendSupportsM2() {
    // A controlled release restarts the Python service separately from static
    // files.  Do not show/edit M2 assumptions until the serving backend has
    // actually announced M2 capability, so an older 0.9.0 process never
    // silently ignores new controls.
    return Boolean(context && context.planner_version === "m2");
  }

  function setStatus(text, isError) {
    const node = $("planner-status");
    if (!node) return;
    node.textContent = text || "";
    node.classList.toggle("is-error", Boolean(isError));
  }

  function setStickyBanner(banner) {
    stickyBanner = banner || null;
    renderBanner();
  }

  function setStaleBanner() {
    ++previewSeq;
    window.PlannerActions?.invalidate();
    setStickyBanner({
      kind: "stale",
      message: "有新通知或任务变化，旧方案与草稿都还在。重新比较不会重置滑块、可用时段或时长草稿。",
      buttonText: "重新比较",
      onClick: recompareFresh,
    });
  }

  function importantWarnings(result) {
    if (!result || !result.explanation) return [];
    const generic = /^(只读预览|可用时段是|默认可用时段|这是内置虚构)/;
    return (result.explanation.data_warnings || []).filter((text) => text && !generic.test(text));
  }

  function renderBanner() {
    const box = $("planner-data-banner");
    if (!box) return;
    box.replaceChildren();
    box.classList.remove("is-error");
    let banner = stickyBanner;
    let warnings = [];
    if (!banner) {
      warnings = importantWarnings(currentResult);
      if (warnings.length) banner = { kind: "data", message: warnings.join(" ") };
    }
    if (!banner) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.classList.toggle("is-data", banner.kind === "data");
    if (banner.kind === "error") box.classList.add("is-error");
    box.append(make("span", "", banner.message));
    if (banner.buttonText && banner.onClick) {
      box.append(makeButton("btn btn-outline btn-compact", banner.buttonText, banner.onClick));
    }
  }

  async function fetchContext() {
    const response = await fetch("/api/planner/context?days=7", {
      method: "GET",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }
    if (!response.ok || !data || !data.ok) {
      const detail = data && data.error ? data.error : `HTTP ${response.status}`;
      throw new Error(detail);
    }
    return data;
  }

  function coverageSummary(data) {
    const cov = (data && data.coverage) || {};
    return {
      included: Number(cov.included || 0),
      unknown: Number(cov.unknown || 0),
      overdue: Number(cov.overdue || 0),
      pending: Number(cov.pending_review || 0),
      outside: Number(cov.outside_window || 0),
      virtual: Number(cov.virtual_instances || 0),
      timetable: Number(cov.timetable_occurrences || 0),
      ics: Number(cov.ics_events || 0),
    };
  }

  function updateEntry(data) {
    if (!enabled) return;
    const entry = $("planner-entry");
    if (!entry) return;
    entry.hidden = false;
    const cov = coverageSummary(data);
    let summary = "";
    if (cov.included > 0) {
      summary = `按已确认的 ${cov.included} 项估算`;
      if (cov.unknown) summary += ` · 另有 ${cov.unknown} 项资料不足未纳入`;
      if (cov.overdue) summary += ` · ${cov.overdue} 项已逾期`;
    } else if (cov.unknown > 0) {
      summary = `还不能估今晚：${cov.unknown} 项待补时长或明确时间，先不替你猜`;
    } else if (cov.overdue > 0) {
      summary = `${cov.overdue} 项已超过原截止时间，需要重设个人目标`;
    } else if (cov.pending > 0) {
      summary = `按已确认的 0 项估算 · 另有 ${cov.pending} 项待核对`;
    } else {
      summary = "目前没有已确认、时间与估时齐全的必做事项";
    }
    const project = data.preparation?.find(p => p.left > 0);
    if (project) summary = project.title + " · 还需准备 " + project.left + " 分钟" +
      (cov.included ? " · 另有 " + cov.included + " 项待办" : "");
    byId("planner-entry-summary").textContent = summary;
    const health = (data && data.source_health) || {};
    const bits = [`计算 ${isoDate(data.now).slice(5)} ${isoClock(data.now)}`];
    bits.push(health.last_success_at ? `最近同步 ${displayDeadline(health.last_success_at)}` : "暂无同步记录");
    bits.push("先试算，确认后只保存个人计划");
    byId("planner-entry-meta").textContent = bits.join(" · ");
  }

  function entryError(message) {
    if (!enabled) return;
    const entry = $("planner-entry");
    if (!entry) return;
    entry.hidden = false;
    byId("planner-entry-summary").textContent = "任务排程暂时读不到只读快照：" + message;
    byId("planner-entry-meta").textContent = "没有改动任何正式数据；可稍后刷新重试。";
  }

  function realDate() {
    return (context && context.horizon && context.horizon.start) || localToday();
  }

  function addIsoDay(dateText) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateText || "")) return "";
    const date = new Date(dateText + "T00:00:00Z");
    if (Number.isNaN(date.getTime())) return "";
    date.setUTCDate(date.getUTCDate() + 1);
    return date.toISOString().slice(0, 10);
  }

  // Fill only dates *after* the latest already-present date (and after the
  // watermark of dates this tab has already offered).  A user who deletes a
  // particular day's window keeps that day unavailable; tomorrow's new date
  // still appears automatically at the daily default.
  function extendAvailabilityWithDailyDefaults(rows, start, endExclusive, filledUntil = "") {
    const result = (rows || []).map(row => row.slice());
    if (!/^\d{4}-\d{2}-\d{2}$/.test(start || "") ||
        !/^\d{4}-\d{2}-\d{2}$/.test(endExclusive || "") || endExclusive <= start) return result;
    let latest = /^\d{4}-\d{2}-\d{2}$/.test(filledUntil || "") ? filledUntil : "";
    for (const row of result) {
      if (/^\d{4}-\d{2}-\d{2}$/.test(row[0] || "") && row[0] > latest) latest = row[0];
    }
    for (let day = start; day < endExclusive; day = addIsoDay(day)) {
      if (day > latest) result.push([day, DEFAULT_AVAILABILITY_START, DEFAULT_AVAILABILITY_END]);
    }
    return result;
  }

  // One-time cosmetic upgrade for the old hand-labelled placeholder pattern
  // (exactly one 09:00–22:30 window per date).  Any other/customized or mixed
  // list is preserved untouched; the watermark marks a list as user-managed.
  function upgradeLegacyDailyPlaceholder(rows, hasHorizonState = false) {
    if (hasHorizonState || !rows || !rows.length) return rows;
    const dates = new Set();
    for (const row of rows) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(row[0] || "") ||
          row[1] !== "09:00" || row[2] !== "22:30" || dates.has(row[0])) return rows;
      dates.add(row[0]);
    }
    return rows.map(row => [row[0], DEFAULT_AVAILABILITY_START, DEFAULT_AVAILABILITY_END]);
  }

  function markAvailabilityFilled() {
    const end = context && context.horizon && context.horizon.end;
    if (/^\d{4}-\d{2}-\d{2}$/.test(end || "")) draft.availability_filled_until = dayBefore(end);
  }

  function effectiveAvailability() {
    if (draft.availability !== null) {
      const first = realDate();
      let rows = draft.availability.map(item => {
        const row=item.slice();
        if (draft.weeks>1 && row[0]<first && /^\d{4}-\d\d-\d\d$/.test(row[0])) {
          const age=(Date.parse(first)-Date.parse(row[0]))/86400000;
          if (Number.isFinite(age)) row[0]=new Date(Date.parse(row[0])+Math.ceil(age/7)*604800000).toISOString().slice(0,10);
        }
        return row;
      }).filter(row=>!row[0] || row[0]>=first);
      rows = upgradeLegacyDailyPlaceholder(rows, Boolean(draft.availability_filled_until));
      const end = (context && context.horizon && context.horizon.end) || "";
      return extendAvailabilityWithDailyDefaults(
        rows, first, end, draft.availability_filled_until || ""
      );
    }
    return ((context && context.suggested_available) || []).map(item => item.slice());
  }

  function availabilityIsComplete(list) {
    return list.every((item) =>
      /^\d{4}-\d{2}-\d{2}$/.test(item[0] || "") && parseClock(item[1]) !== null && parseClock(item[2]) !== null
    );
  }

  function boundsForDate(dateText) {
    if (draft.mode === "sample") {
      const slider = (sampleMeta && sampleMeta.slider) || (currentResult && currentResult.scenario && currentResult.scenario.slider);
      const fallback = { min: 19 * 60, max: 22 * 60 + 30 };
      if (!slider) return fallback;
      return { min: parseClock(slider.min) ?? fallback.min, max: parseClock(slider.max) ?? fallback.max };
    }
    const starts = effectiveAvailability().filter(w => w[0] === dateText)
      .map(w => parseClock(w[1])).filter(n => n !== null);
    const min = starts.length ? Math.min(...starts) : 19 * 60;
    return { min: Math.min(min, NIGHT_END - 15), max: NIGHT_END };
  }

  function nextStopMinute(value, direction, bounds) {
    const next = direction > 0 ? (Math.floor(value / 15) + 1) * 15 : (Math.ceil(value / 15) - 1) * 15;
    return Math.max(bounds.min, Math.min(bounds.max, next));
  }

  function lastWindow(rows) {
    const today = rows.filter(w => w[0] === realDate());
    if (!today.length || !availabilityIsComplete(today) || today.some(w => w[2] <= w[1])) return null;
    return today.sort((a,b) => b[2].localeCompare(a[2]))[0];
  }

  function showStopGap() {
    const last = lastWindow(effectiveAvailability());
    const gap = byId("planner-stop-gap");
    gap.hidden = draft.mode !== "real" || !last || last[2] >= draft.stop;
    if (!gap.hidden) {
      byId("planner-stop-gap-text").textContent = "收工目标 " + draft.stop + "，已填的可用时间只到 " + last[2] + "。";
      byId("planner-extend-tonight").textContent = "今晚延长至 " + draft.stop;
    }
  }

  function updateTimeControls() {
    const dateText = draft.mode === "sample"
      ? (sampleMeta && sampleMeta.date) || (currentResult && currentResult.scenario && currentResult.scenario.date) || SAMPLE_FALLBACK_DATE
      : realDate();
    const dateInput = byId("planner-stop-date");
    const timeInput = byId("planner-stop-time");
    const range = byId("planner-stop-range");
    dateInput.value = dateText;
    // M1 deliberately only accepts stopping "tonight" (the computation day);
    // the date is still shown for clarity but is not user-editable.
    dateInput.disabled = true;
    timeInput.value = draft.stop;
    byId("planner-stop-display").textContent = draft.stop;
    sliderBounds = boundsForDate(dateText);
    const span = Math.max(15, sliderBounds.max - sliderBounds.min);
    range.min = String(sliderBounds.min);
    range.max = String(Math.max(sliderBounds.min, sliderBounds.max));
    range.step = draft.mode === "sample" ? "15" : "1";
    range.value = String(Math.max(sliderBounds.min, Math.min(sliderBounds.max, parseClock(draft.stop) ?? 0)));
    showStopGap();
    range.setAttribute("aria-valuetext", draft.stop);
    range.setAttribute("aria-label", `想收工的时间，当前 ${draft.stop}`);
    byId("planner-axis").replaceChildren(
      make("span", "", clockText(sliderBounds.min)),
      make("span", "", clockText(Math.round((sliderBounds.min + span / 2) / 15) * 15)),
      make("span", "", clockText(sliderBounds.max))
    );
    byId("planner-stop-label").textContent = draft.mode === "sample"
      ? "样例中的任务最晚排到几点？"
      : "今天的任务最晚排到几点？";
  }

  function setStopClock(clock, delay) {
    if (parseClock(clock) === null) return;
    draft.stop = clock;
    saveDraft();
    updateTimeControls();
    schedulePreview(delay === undefined ? 0 : delay);
  }

  function schedulePreview(delay) {
    ++previewSeq;
    window.PlannerActions?.invalidate();
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = null;
    if (dialogOpen()) markRecomputing("正在试算…");
    if (delay && delay > 0) {
      previewTimer = setTimeout(() => {
        previewTimer = null;
        triggerPreview();
      }, delay);
    } else {
      triggerPreview();
    }
  }

  function renderStrip() {
    const node = $("planner-context-strip");
    if (!node) return;
    node.replaceChildren();
    if (draft.mode === "sample") {
      const label = sampleMeta && sampleMeta.label ? sampleMeta.label : "验收样例";
      node.append(
        make("span", "", `内置验收样例 · ${label}`),
        make("span", "", "全部为虚构数据 · 只读试算"),
        make("span", "", "15 分钟网格 · 可拖滑块或直接输入时间")
      );
      return;
    }
    const freshResult = !pendingContext && currentResult && currentResult.mode === "real" &&
      context && currentResult.input_revision === context.input_revision ? currentResult : null;
    const data = pendingContext || freshResult || context;
    if (!data) {
      node.append(make("span", "", "正在读取只读快照…"));
      return;
    }
    const cov = coverageSummary(data);
    const stripItems = [make("span", "", "已纳入 " + cov.included + " 项")];
    if (pendingContext) stripItems.push(make("span", "", "任务有更新，请重新试排"));
    if (cov.unknown) stripItems.push(make("span", "", cov.unknown + " 项待补充"));
    if (cov.pending) stripItems.push(make("span", "", cov.pending + " 项待核对"));
    if (cov.outside) stripItems.push(make("span", "", cov.outside + " 项在本周范围外"));
    stripItems.push(make("span", "", draft.availability === null ? "默认空闲时段 08:00–23:00" : "使用自定义时段"));
    node.append(...stripItems);
  }

  function syncModeUI() {
    shell.dataset.sample = String(draft.mode === "sample");
    byId("run-weeks").value = String(draft.weeks);
    byId("run-period").hidden = draft.mode !== "real" || !context?.preparation?.length;
    window.PlannerTools?.context(draft.mode, context, recompareFresh, (tid, minutes) => {
      if (draft.durations[tid] || draft.m2.task_rules[tid]?.estimated_minutes) {
        setStickyBanner({kind:"error",message:"这项任务已有手填估时，未覆盖。"});
        return;
      }
      draft.durations[tid]=minutes;
      missingSignature="";
      saveDraft(); showPage("time"); renderSetup(true); schedulePreview(0);
    });
    window.PlannerActions?.syncMode(draft.mode, context, recompareFresh);
    byId("planner-mode-real").setAttribute("aria-selected", String(draft.mode === "real"));
    byId("planner-mode-sample").setAttribute("aria-selected", String(draft.mode === "sample"));
    const setup = $("planner-setup");
    if (setup) setup.hidden = draft.mode !== "real";
    const m2Editor = $("planner-m2-editor");
    if (m2Editor) m2Editor.hidden = draft.mode !== "real" || !backendSupportsM2();
    const tabs = $("planner-sample-tabs");
    if (tabs && draft.mode !== "sample") tabs.hidden = true;
    updateTimeControls();
    renderStrip();
    renderSampleTabs();
  }

  function renderSampleTabs() {
    const container = $("planner-sample-tabs");
    if (!container) return;
    container.replaceChildren();
    if (draft.mode !== "sample") {
      container.hidden = true;
      return;
    }
    const meta = sampleMeta || (currentResult && currentResult.scenario);
    if (!meta || !Array.isArray(meta.scenarios)) {
      container.hidden = true;
      return;
    }
    for (const scenario of meta.scenarios) {
      const button = makeButton("planner-chip", scenario.label, () => {
        draft.scenario = scenario.id;
        saveDraft();
        renderSampleTabs();
        triggerPreview();
      });
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", String(draft.scenario === scenario.id));
      container.append(button);
    }
    container.hidden = false;
  }

  let editDay = "";
  const standardDay = () => [[DEFAULT_AVAILABILITY_START, DEFAULT_AVAILABILITY_END]];
  function daySpans(day) {
    return effectiveAvailability().filter(w => w[0] === day).map(w => w.slice(1,3));
  }

  function avDuration(m) {
    return (m >= 60 ? Math.floor(m/60) + "小时" : "") + (m % 60 || !m ? (m % 60) + "分" : "");
  }

  // Minute intervals are half-open. Count overlaps once, even for overlapping fixed events.
  function avStats(day, rows, busy, now, stop, previous=[]) {
    const midnight = Date.parse(day + "T00:00:00+08:00");
    const minute = value => Math.round((Date.parse(value) - midnight)/60000);
    const lo = Math.max(0,minute(now) || 0);
    const hi = parseClock(stop) ?? 1440;
    const flags = new Uint8Array(1440);
    const carry=previous.filter(([a,b])=>a>b && b!=="00:00").map(([,b])=>["00:00",b]);
    for (const [start,end] of rows.concat(carry)) {
      const a=parseClock(start), endMinute=parseClock(end);
      if (a === null || endMinute === null || endMinute===a) continue;
      const b=endMinute<a?1440:endMinute;
      for (let i=a;i<b;i++) flags[i]=i<lo || i>=hi ? 1 : 2;
    }
    const events=[];
    for (const item of busy) {
      const a=Math.max(0,minute(item.start)), b=Math.min(1440,minute(item.end));
      if (!(b>a)) continue;
      events.push({a,b,title:item.title});
      for(let i=a;i<b;i++) if(flags[i]===2) flags[i]=3;
    }
    const spans=[];
    let free=0,longest=0;
    for(let i=0,j;i<1440;i=j) {
      for(j=i+1;j<1440 && flags[i]===flags[j];j++);
      if(flags[i]) spans.push({a:i,b:j,kind:flags[i]});
      if(flags[i]===2){free+=j-i;longest=Math.max(longest,j-i)}
    }
    return {free,longest,spans,carry,events:events.sort((x,y)=>x.a-y.a)};
  }

  function avDayName(day) {
    return day===realDate() ? "今天" : day===addIsoDay(realDate()) ? "明天" : displayDate(day).split(" ")[1];
  }

  function renderWeekAvailability() {
    if (!context || draft.mode!=="real") return;
    const data=currentResult?.mode==="real" && currentResult.input_revision===context.input_revision ? currentResult : null;
    const root=byId("av-days");
    const axis=make("div","av-line av-axis");
    const ticks=make("div","av-ticks");
    for(const hour of ["00","06","12","18","24"]) ticks.append(make("span","",hour));
    axis.append(make("span","","日期"),ticks,make("span","","剩余空档"));
    root.replaceChildren(axis);
    let day=realDate();
    for(let i=0;i<7;i++,day=addIsoDay(day)) {
      const date=day,rows=daySpans(date),today=i===0;
      const stats=avStats(date,rows,data?.busy||[],data?.now||context.now,today?draft.stop:null,i?daySpans(dayBefore(date)):[]);
      const off=!rows.length && !stats.carry.length;
      const label=avDayName(date);
      const btn=makeButton("av-line av-day","",()=>{
        if(!byId("av-error").hidden) {byId("av-error").scrollIntoView({block:"nearest"});return}
        editDay=date;renderWindows();
        byId("av-days").querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
        if(matchMedia("(max-width: 850px)").matches) byId("av-title").scrollIntoView({block:"center"});
      });
      btn.setAttribute("aria-pressed",String(editDay===date));
      btn.setAttribute("aria-label",displayDate(date)+"，"+(!off ? "空档"+avDuration(stats.free):"全天休息")+"，调整时段");
      const name=make("span","av-name",label);
      name.append(make("small","",date.slice(5).replace("-","/")));
      const rail=make("span","av-rail");
      for(const s of stats.spans) {
        const part=make("span","av-part av-k"+s.kind);
        part.style.left=s.a/14.4+"%";part.style.width=(s.b-s.a)/14.4+"%";
        part.title=clockText(s.a)+"–"+clockText(s.b)+" "+["","已过去或收工后","空档","固定占用"][s.kind];
        rail.append(part);
      }
      const custom=rows.length && JSON.stringify(rows)!==JSON.stringify(standardDay());
      if(custom)name.classList.add("av-custom");
      btn.append(name,rail,make("strong","",off?"休息":data?avDuration(stats.free):"计算中"));
      root.append(btn);
      if(date===editDay) {
        byId("av-title").textContent=(i<2?label+" · ":"")+displayDate(date);
        byId("av-info").textContent=off?"当天不排新任务，已有日程保留。":!data?"正在读取固定安排…":
          "空档 "+avDuration(stats.free)+"　最长连续 "+avDuration(stats.longest);
        const list=byId("av-blocks");
        list.replaceChildren();
        if(data && stats.free){
          const gaps=make("div","av-gaps");
          for(const s of stats.spans.filter(p=>p.kind===2))
            gaps.append(make("span","",clockText(s.a)+"–"+(s.b===1440?"24:00":clockText(s.b))));
          list.append(gaps);
        }
        if(stats.carry.length)list.append(make("p","muted","凌晨含前一天的跨夜时段，请在前一天调整。"));
        for(const ev of stats.events){
          const item=make("div","av-fixed");
          item.append(make("b","",clockText(ev.a)+"–"+(ev.b===1440?"24:00":clockText(ev.b))),make("span","",ev.title));
          list.append(item);
        }
        byId("av-note").textContent=today?"今晚目标 "+draft.stop+"，今天只计算当前时刻到收工前的空档。修改时段不会推迟收工目标。":"固定安排自动扣除，无需拆开填写。只修改这一天。";
      }
    }
    const gap=data?.coverage?.unknown;
    byId("av-foot").textContent=(gap?gap+" 项资料待补，空档可能偏多。":"")+"空档已扣除时段内的固定占用，尚未扣除待办和通勤。点击日期调整，金点表示已自定义。";
  }

  function commitDay(spans,keep=false) {
    const rest=effectiveAvailability().filter(w=>w[0]!==editDay);
    if(!spans.length) {
      for(const w of rest) if(w[0]===dayBefore(editDay) && w[1]>w[2]) w[2]="00:00";
    }
    draft.availability=rest.concat(spans.map(w=>[editDay,...w])).sort((a,b)=>a[0].localeCompare(b[0]));
    markAvailabilityFilled();saveDraft();
    if(!keep)renderWindows();
    else {updateDayActions(spans);renderWeekAvailability()}
    renderStrip();updateTimeControls();schedulePreview(180);
  }

  function updateDayActions(rows){
    const overnight=rows.some(([a,b])=>b<a);
    byId("av-lunch").disabled=!rows.some(([a,b])=>a<"13:00" && (b<a || b>"12:00"));
    byId("av-extra").textContent=overnight?"结束早于开始，按次日结束计算。":"";
    byId("av-extra").hidden=!overnight;
    byId("av-rest").disabled=!rows.length && !daySpans(dayBefore(editDay)).some(([a,b])=>a>b && b!=="00:00");
    byId("planner-add-window").textContent=rows.length?"＋ 加一段":"恢复可用";
  }

  function renderWindows() {
    const container=$("planner-windows");
    if(!container || draft.mode!=="real" || !context)return;
    if(!editDay || editDay<realDate() || editDay>=context.horizon.end) editDay=realDate();
    const rows=daySpans(editDay);
    container.replaceChildren();
    byId("av-error").hidden=true;
    rows.forEach(([a,b],i)=>{
      const row=make("div","planner-window-row");
      const clock=(value,start)=>{
        const input=make("input",start?"win-start":"win-end");
        input.type="time";input.step="60";input.value=value;
        input.setAttribute("aria-label",displayDate(editDay)+" 第 "+(i+1)+" 段"+(start?"开始":"结束"));
        return input;
      };
      const remove=makeButton("planner-remove-window","删除",()=>commitDay(daySpans(editDay).filter((_,j)=>i!==j)));
      remove.setAttribute("aria-label","删除第 "+(i+1)+" 个可用时段");
      row.append(clock(a,true),make("span","planner-arrow","至"),clock(b,false),remove);
      container.append(row);
    });
    updateDayActions(rows);
    renderWeekAvailability();
  }

  function avError(message) {
    const note=byId("av-error");note.hidden=false;
    note.replaceChildren(make("span","",message+" 未应用。"),makeButton("btn btn-quiet btn-compact","撤回编辑",renderWindows));
  }

  function syncWindowsFromControls() {
    const rows=Array.from(byId("planner-windows").children,row=>[row.querySelector(".win-start").value,row.querySelector(".win-end").value]);
    if(rows.some(([a,b])=>!a||!b||a===b))return avError("起止时间要填完整且不能相同。");
    const sorted=rows.slice().sort();
    if(sorted.some(([a],i)=>i && (a<sorted[i-1][1] || sorted[i-1][1]<sorted[i-1][0])))return avError("时段有重叠，请调整起止时间。");
    byId("av-error").hidden=true;
    if(JSON.stringify(rows)!==JSON.stringify(daySpans(editDay)))commitDay(rows,true);
  }

  function renderMissingControls(data, force) {
    if (draft.mode !== "real") return;
    const container = $("planner-missing");
    if (!container) return;
    const coverage = (data && data.coverage) || (context && context.coverage) || {};
    const missing = Array.isArray(coverage.missing) ? [...coverage.missing] : [];
    for (const item of context?.coverage?.missing || []) {
      if (draft.durations[item.task_id] && !missing.some(m => m.task_id === item.task_id && m.field === item.field)) missing.push(item);
    }
    const unresolved = coverage.missing || [];
    byId("av-count").textContent=data===context?"正在核对…":unresolved.length ? unresolved.length+" 项待补" : "无需补填";
    const signature=JSON.stringify(missing.map(m=>[m.task_id,m.field,m.title]));
    if (force || signature!==missingSignature || !container.childElementCount) {
      missingSignature=signature;
      container.replaceChildren();
      missing.forEach((item,i)=>{
        const box=make("div","planner-missing-item");
        const label=make("label","",item.title);
        box.append(label);
        if(["event_duration","estimate"].includes(item.field)){
          const input=make("input");
          input.type="number";input.min="1";input.max="1440";input.step="1";
          input.id="planner-duration-"+i;input.inputMode="numeric";
          input.dataset.taskId=item.task_id;input.dataset.missingField=item.field;
          input.value=draft.durations[item.task_id]??"";
          input.placeholder="待填";
          label.htmlFor=input.id;
          input.setAttribute("aria-label",item.title+" · "+(item.field==="event_duration"?"活动时长":"估时")+"（分钟）");
          const boxTime=make("div","av-mins");boxTime.append(input,make("span","","分钟"));box.append(boxTime);
        }
        box.append(make("p",""));container.append(box);
      });
      if(!missing.length)container.append(make("p","planner-no-missing","任务和日程没有需要补填的时长。"));
    }
    missing.forEach((item,i)=>{
      const box=container.children[i], line=box.querySelector("p");
      const block=data?.busy?.find(b=>b.id==="event:"+item.task_id);
      const event=context?.events?.find(e=>e.task_id===item.task_id);
      const applied=!unresolved.some(m=>m.task_id===item.task_id && m.field===item.field);
      box.classList.toggle("av-applied",applied);
      if(data===context && draft.durations[item.task_id])line.textContent="已填时长，正在核对占用…";
      else if(block) line.textContent="已占用 · "+displayDeadline(block.start)+"–"+(isoDate(block.end)===isoDate(block.start)?isoClock(block.end):displayDeadline(block.end));
      else if(applied)line.textContent="已补充 · 仅用于本次试算";
      else if(item.field==="event_duration")line.textContent=(event?.start?displayDeadline(event.start)+" 开始 · ":"")+"补充时长后才会占用时间";
      else line.textContent=item.message || "需要补充后才能纳入估算。";
    });
  }

  function renderTaskSummaries(data) {
    const container = $("planner-tasks-summary");
    if (!container) return;
    container.replaceChildren();
    if (draft.mode !== "real") return;
    const tasks = [...(data.tasks || [])].sort((a,b)=>String(a.deadline).localeCompare(String(b.deadline)));
    const total=tasks.reduce((sum,t)=>sum+Number(t.remaining_minutes??t.estimated_minutes??0),0);
    byId("av-summary").textContent="查看纳入试算的任务 · "+tasks.length+" 项，待排 "+avDuration(total);
    if (!tasks.length) {
      container.append(make("p", "planner-no-missing", "目前没有纳入排程的必做事项。"));
      return;
    }
    for (const task of tasks) {
      const line = make("p", "planner-task-line");
      line.append(make("strong", "", task.title));
      let detail = `共 ${task.estimated_minutes} 分钟`;
      if (Number(task.remaining_minutes) !== Number(task.estimated_minutes) && task.remaining_minutes !== undefined) {
        detail += `（已锁定 ${Number(task.estimated_minutes) - Number(task.remaining_minutes)}，待排 ${task.remaining_minutes}）`;
      } else if (task.chunk_minutes !== undefined && task.chunk_count !== undefined) {
        detail += `（当前 ${task.chunk_count} 段 × ${task.chunk_minutes} 分钟）`;
      }
      detail += ` · 官方截止 ${displayDeadline(task.deadline)}`;
      if (task.effective_deadline !== task.deadline) detail += ` · 生效上限 ${displayDeadline(task.effective_deadline)}`;
      if (task.fixed_start) detail += ` · 保留个人计划 ${displayDeadline(task.fixed_start)}–${isoClock(task.fixed_end)}`;
      if (task.pinned_window) detail += " · 仅一个窗口可放";
      if (task.virtual) detail += " · 虚拟重复实例（不写回正式任务）";
      if (task.location) detail += ` · 地点 ${task.location}`;
      if (Array.isArray(task.resources) && task.resources.length) detail += ` · 资源 ${task.resources.join("、")}`;
      if (Array.isArray(task.depends_on) && task.depends_on.length) detail += ` · 依赖 ${task.depends_on.join("、")}`;
      const spec = task.split_spec || {};
      if (spec.legacy === false) {
        detail += spec.splittable ? ` · 可拆 ${spec.min_chunk_minutes}–${spec.max_chunk_minutes} 分钟/段，最多 ${spec.max_chunks} 段` : " · 不可拆";
      }
      line.append(make("span", "", detail));
      container.append(line);
    }
  }

  function renderSetup(force) {
    if (draft.mode !== "real") return;
    renderWindows();
    renderMissingControls(currentResult && currentResult.mode === "real" ? currentResult : context, Boolean(force));
    if (currentResult && currentResult.mode === "real") renderTaskSummaries(currentResult);
    else {
      const container = $("planner-tasks-summary");
      if (container) container.replaceChildren();
    }
    renderM2Editor(Boolean(force));
  }

  function addWindow() {
    if (draft.mode!=="real" || !editDay) return;
    const rows=daySpans(editDay).sort();
    if(!rows.length)return commitDay(standardDay());
    const ends=rows.map(w=>w[1]<w[0]?1440:parseClock(w[1])),starts=rows.map(w=>parseClock(w[0]));
    const gaps=ends.map((end,i)=>[end,starts[i+1]??1439]);
    gaps.push([0,starts[0]]);
    const gap=gaps.find(([a,b])=>b-a>=15);
    if(!gap)return avError("没有至少 15 分钟的空白时段，请先缩短已有时段。");
    const [a,b]=gap;
    rows.push([clockText(a===0?Math.max(0,b-60):a),clockText(a===0?b:Math.min(b,a+60))]);
    commitDay(rows.sort());
  }

  function reserveLunch(rows) {
    return rows.flatMap(([a,b])=>(b>=a && b<="12:00") || a>="13:00"?[[a,b]]:
      [...(a<"12:00"?[[a,"12:00"]]:[]),...(b<a || b>"13:00"?[["13:00",b]]:[])]);
  }

  function resetWindows() {
    if (!window.confirm("恢复七天每天 08:00–23:00？自定义时段和休息日会被替换，时长补充与正式日程保留。")) return;
    draft.availability=null;draft.availability_filled_until="";
    saveDraft();renderWindows();renderStrip();updateTimeControls();schedulePreview(0);
  }

  function renderTimeline(data) {
    const container = $("planner-comparison");
    const note = $("planner-timeline-note");
    if (!container || !note) return;
    container.replaceChildren();
    const baseline = data.baseline || {};
    const proposal = data.proposal || {};
    const baselineFeasible = baseline.status === "feasible";
    const proposalFeasible = proposal.status === "feasible";
    const rescueMode = !proposalFeasible && baselineFeasible && data.requested && data.requested.stop_at;
    const leftBlocks = baselineFeasible ? baseline.blocks || [] : [];
    const rightBlocks = proposalFeasible ? proposal.blocks || [] : baselineFeasible ? baseline.blocks || [] : [];
    const busy = Array.isArray(data.busy) ? data.busy : [];
    const taskById = {};
    for (const task of data.tasks || []) taskById[task.task_id] = task;
    const dayMap = new Map();
    const ensureDay = (key) => {
      if (!dayMap.has(key)) dayMap.set(key, { left: [], right: [], busy: [] });
      return dayMap.get(key);
    };
    for (const block of leftBlocks) ensureDay(isoDate(block.start)).left.push(block);
    for (const block of rightBlocks) ensureDay(isoDate(block.start)).right.push(block);
    for (const item of busy) ensureDay(isoDate(item.start)).busy.push(item);

    if (!dayMap.size) {
      container.append(make("p", "planner-empty", "暂时没有可对比的安排。添加带截止时间的待办，或在「可用时间」里补充空闲时段。"));
      if (draft.mode === "real") container.append(makeButton("btn btn-primary", "添加待办", () => byId("open-manual").click()));
      note.textContent = "";
      return;
    }

    const stopMinute = data.requested && Number.isFinite(data.requested.stop_minute) ? data.requested.stop_minute : null;
    const nextMidnight = data.requested && Number.isFinite(data.requested.allowed_to_relax_stop) ? data.requested.allowed_to_relax_stop : null;
    const isLate = (block) => {
      if (!rescueMode || stopMinute === null || nextMidnight === null) return false;
      return Number(block.end_minute) > stopMinute && Number(block.start_minute) < nextMidnight;
    };
    const makeBusyBlock = (item) => {
      const block = make("div", "planner-block planner-block--fixed");
      const time = make("time", "", `${isoClock(item.start)}–${isoClock(item.end)}`);
      block.append(time, make("span", "planner-block__name", "固定 · " + item.title));
      const badges = make("span", "planner-block__badges");
      badges.append(make("span", "planner-tag planner-tag--fixed", "固定/锁定"));
      block.append(badges);
      return block;
    };
    const makeWorkBlock = (block, side) => {
      const tone = toneFor(block.task_id);
      let className = `planner-block planner-block--tone-${tone}`;
      if (rescueMode && side === "right") className += " planner-block--rescue";
      if (side === "right" && isLate(block)) className += " planner-block--late";
      const node = make("div", className);
      const time = make("time", "", `${isoClock(block.start)}–${isoClock(block.end)}`);
      const task = taskById[block.task_id];
      let name = block.title || block.task_id;
      if (task && Number(task.chunk_count) > 1) name += ` · 第 ${block.segment}/${task.chunk_count} 段`;
      node.append(time, make("span", "planner-block__name", name));
      const badges = make("span", "planner-block__badges");
      if (task && task.pinned) badges.append(make("span", "planner-tag", "🔒 保留的个人计划"));
      if (task && task.pinned_window) badges.append(make("span", "planner-tag", "🔒 固定预约（仅一窗口）"));
      if (block.locked) badges.append(make("span", "planner-tag", "🔒 已锁定工作"));
      if (block.virtual || (task && task.virtual)) badges.append(make("span", "planner-tag", "虚拟重复实例"));
      if (block.location) badges.append(make("span", "planner-tag", `地点 ${block.location}`));
      if (Array.isArray(block.resources) && block.resources.length) badges.append(make("span", "planner-tag", `资源 ${block.resources.join("、")}`));
      if (rescueMode && side === "right") {
        badges.append(make("span", "planner-tag planner-tag--rescue", "备选方案，超过目标时间"));
      }
      if (side === "right" && isLate(block)) {
        badges.append(make("span", "planner-tag planner-tag--late", `超出 ${data.requested.at} 收工点`));
      }
      if (block.real_minutes !== block.reserved_minutes) {
        badges.append(make("span", "planner-tag", `实际 ${block.real_minutes} 分钟 · 占格 ${block.reserved_minutes} 分钟`));
      }
      if (badges.childElementCount) node.append(badges);
      return node;
    };
    const renderColumn = (target, busyItems, blocks, side) => {
      const items = [];
      for (const item of busyItems) items.push({ start: item.start, kind: "busy", item });
      for (const block of blocks) items.push({ start: block.start, kind: "work", item: block });
      items.sort((a, b) => String(a.start).localeCompare(String(b.start)));
      if (!items.length) {
        target.append(make("p", "planner-empty", side === "left"
          ? (baselineFeasible ? "此日无安排" : "原安排没有可行解")
          : (proposalFeasible ? "此日无安排" : rescueMode ? "此日无救援块" : "当前限制下没有可行安排")));
        return;
      }
      for (const entry of items) {
        target.append(entry.kind === "busy" ? makeBusyBlock(entry.item) : makeWorkBlock(entry.item, side));
      }
    };

    for (const [dateKey, column] of Array.from(dayMap.entries()).sort((a, b) => a[0].localeCompare(b[0]))) {
      const day = make("div", "planner-day");
      const head = make("div", "planner-day__head");
      head.append(make("span", "planner-day__date", displayDate(dateKey)));
      day.append(head);
      const columns = make("div", "planner-columns");
      const left = make("div", "planner-column planner-column--left");
      const right = make("div", "planner-column planner-column--right");
      left.append(make("p", "planner-column__title", `原安排${baselineFeasible ? " · 最早 " + baseline.finish_local : ""}`));
      const rightLabel = proposalFeasible
        ? `假设 · ${data.requested && data.requested.at ? data.requested.at + " 收工" : "本次试算"} · 最早 ${proposal.finish_local}`
        : rescueMode
          ? `救援方案 · 最早 ${baseline.finish_local}（超出要求，虚线）`
          : "假设 · 当前限制下没有可行方案";
      right.append(make("p", "planner-column__title", rightLabel));
      renderColumn(left, column.busy, column.left, "left");
      renderColumn(right, column.busy, column.right, "right");
      columns.append(left, right);
      day.append(columns);
      container.append(day);
    }

    if (proposalFeasible) {
      note.textContent = data.requested && data.requested.stop_at
        ? `左：原安排；右：按 ${data.requested.at} 收工的最早可行方案。`
        : `左：原安排；右：本次最早方案。`;
    } else if (rescueMode) {
      note.textContent = `${data.requested.at} 前排不完。右侧虚线是备选方案，斜纹表示超时的部分。`;
    } else if (data.status === "unknown") {
      note.textContent = "计算未完成：不能把未知当作可行或无解。";
    } else if (proposalFeasible === false && baselineFeasible === false) {
      note.textContent = "原时限与当前假设都排不下；请看下方冲突和修复依据。";
    } else {
      note.textContent = "没有可展示的双时间轴安排。";
    }
  }

  function renderWhy(data) {
    const container = $("planner-why");
    if (!container) return;
    container.replaceChildren();
    const seen = new Set();
    const conflicts = Array.isArray(data.conflicts) ? data.conflicts : [];
    for (const conflict of conflicts) {
      const message = conflict.message || "存在冲突";
      const box = make("div", "planner-conflict" + (conflict.kind === "locked_overlap" ? " is-locked" : ""));
      box.append(make("p", "", message));
      if (conflict.task_id) {
        box.append(makeButton("planner-link", "查看对应依据", () => {
          const target = document.getElementById("planner-source-" + String(conflict.task_id));
          const details = $("planner-evidence");
          showPage("analysis");
          if (details) details.open = true;
          if (target) target.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }));
      }
      container.append(box);
      seen.add(message);
    }
    for (const text of (data.explanation && data.explanation.why) || []) {
      if (!text || seen.has(text)) continue;
      seen.add(text);
      container.append(make("p", "", text));
    }
    if (data.explanation && data.explanation.repair_note) {
      const note = data.explanation.repair_note;
      if (!seen.has(note)) container.append(make("p", "", note));
    }
    if (!container.childElementCount) {
      container.append(make("p", "planner-empty", "这一次没有额外冲突或资料缺口。"));
    }
  }

  function evidenceBlock(ref) {
    const block = document.createElement("blockquote");
    block.append(document.createTextNode(ref.quote || "（空引文）"));
    const metaParts = [];
    if (ref.conversation_name) metaParts.push(ref.conversation_name);
    if (ref.platform) metaParts.push(ref.platform);
    if (ref.sender_name) metaParts.push(ref.sender_name);
    if (ref.timestamp) metaParts.push(ref.timestamp);
    metaParts.push(ref.verified ? "原文已校验" : "原文未校验");
    block.append(make("span", "planner-source__quote-meta", metaParts.join(" · ")));
    return block;
  }

  function renderSources(data) {
    const container = $("planner-sources");
    if (!container) return;
    container.replaceChildren();
    const tasks = Array.isArray(data.tasks) ? data.tasks : [];
    const conflicts = Array.isArray(data.conflicts) ? data.conflicts : [];
    const conflictTask = conflicts.length ? conflicts[0].task_id : null;
    for (const task of tasks) {
      const box = make("article", "planner-source" + (task.task_id === conflictTask ? " is-conflict" : ""));
      box.id = "planner-source-" + task.task_id;
      const head = make("div", "planner-source__head");
      head.append(make("strong", "", task.title));
      let meta = `需 ${task.estimated_minutes} 分钟（${task.chunk_count} 段 × ${task.chunk_minutes} 分钟） · 官方截止 ${displayDeadline(task.deadline)}`;
      if (task.effective_deadline !== task.deadline) meta += ` · 生效上限 ${displayDeadline(task.effective_deadline)}（提交缓冲 ${task.buffer_applied} 分钟）`;
      if (task.fixed_start) meta += ` · 保留原个人计划 ${displayDeadline(task.fixed_start)}–${isoClock(task.fixed_end)}`;
      head.append(make("span", "planner-source__meta", meta));
      box.append(head);
      const refs = Array.isArray(task.evidence_refs) ? task.evidence_refs : [];
      if (refs.length) {
        for (const ref of refs) box.append(evidenceBlock(ref));
      } else if (task.evidence) {
        const block = document.createElement("blockquote");
        block.textContent = task.evidence;
        box.append(block);
      } else {
        box.append(make("p", "planner-source__assumption", "没有可展示的原文依据；这项只按当前字段或用户填写参与试算。"));
      }
      if (task.pinned_window) {
        box.append(make("p", "planner-source__assumption", "窗口恰好只够一段，按固定预约处理，不额外扣一次工时，也不受提交缓冲移动。"));
      }
      container.append(box);
    }
    const busy = Array.isArray(data.busy) ? data.busy : [];
    if (busy.length) {
      container.append(make("p", "planner-source__subhead", `固定/锁定占用（${busy.length}）`));
      for (const item of busy) {
        const box = make("article", "planner-source");
        const head = make("div", "planner-source__head");
        head.append(make("strong", "", item.title));
        head.append(make("span", "planner-source__meta", `${displayDeadline(item.start)}–${isoClock(item.end)} · 不移动、不擅自合并`));
        box.append(head);
        const refs = Array.isArray(item.source_refs) ? item.source_refs : [];
        for (const ref of refs) {
          if (ref && typeof ref === "object" && "quote" in ref) box.append(evidenceBlock(ref));
        }
        container.append(box);
      }
    }
    const foot = make("p", "planner-source__assumption",
      data.mode === "sample"
        ? "以上是内置验收样例的虚构原文与假设；所有最早收工时间由输入推导，不是查表。"
        : "以上只读字段来自当前通知助手快照；数字为本次试算的估时，不改变原任务、官方时间或提醒。");
    container.append(foot);
  }

  function renderQuickActions(data) {
    const container = $("planner-quick-actions");
    if (!container) return;
    container.replaceChildren();
    const repairs = Array.isArray(data.repairs) ? data.repairs : [];
    for (const repair of repairs) {
      if (repair.op === "stop_work") {
        const text = `试试 ${repair.at} 收工${repair.extra_minutes ? "（多留 " + repair.extra_minutes + " 分钟）" : ""}`;
        container.append(makeButton("btn btn-primary btn-compact", text, () => setStopClock(repair.at, 0)));
      } else if (repair.op === "scenario") {
        container.append(makeButton("btn btn-outline btn-compact", `换成「${repair.label}」${repair.at ? " · " + repair.at : ""}`, () => {
          draft.mode = "sample";
          draft.scenario = repair.scenario_id;
          saveDraft();
          syncModeUI();
          triggerPreview();
        }));
      }
    }
    if (data.status === "feasible" && data.baseline && data.baseline.status === "feasible" && data.baseline.optimal) {
      const earliest = data.preparation?.length ? null : data.baseline.finish_local;
      if (earliest && draft.stop !== earliest) {
        container.append(makeButton("btn btn-outline btn-compact", `收紧到最早 ${earliest} 收工`, () => setStopClock(earliest, 0)));
      }
    }
    if (!container.childElementCount && data.status === "feasible" && data.is_tight) {
      container.append(make("span", "planner-tag planner-tag--late", "排得下但刚好踩线，没有提交余量"));
    }
  }

  function m2Input(type, value, placeholder) {
    const input = document.createElement("input");
    input.type = type || "text";
    input.value = value === undefined || value === null ? "" : String(value);
    if (placeholder) input.placeholder = placeholder;
    if (type === "time") input.step = "60";
    return input;
  }

  function m2Number(value, placeholder, minimum, maximum) {
    const input = m2Input("number", value === undefined || value === null ? "" : value, placeholder || "");
    if (minimum !== undefined) input.min = String(minimum);
    if (maximum !== undefined) input.max = String(maximum);
    input.step = "1";
    input.inputMode = "numeric";
    return input;
  }

  function m2Select(options, value) {
    const select = document.createElement("select");
    for (const item of options) {
      const option = document.createElement("option");
      option.value = item[0];
      option.textContent = item[1];
      if (String(value) === String(item[0])) option.selected = true;
      select.append(option);
    }
    if (value !== undefined && !options.some((item) => String(item[0]) === String(value))) {
      const option = document.createElement("option");
      option.value = String(value);
      option.textContent = String(value);
      option.selected = true;
      select.append(option);
    }
    return select;
  }

  function m2Field(labelText, control, className) {
    const label = make("label", "planner-m2-field" + (className ? " " + className : ""));
    label.append(make("span", "", labelText), control);
    return label;
  }

  function bindM2Field(input, scope, index, key, kind, onChange) {
    const apply = () => {
      const rows = draft.m2[scope];
      if (!Array.isArray(rows) || !rows[index]) return;
      const row = rows[index];
      if (kind === "bool") row[key] = Boolean(input.checked);
      else if (kind === "int") {
        const numeric = Number(input.value);
        row[key] = Number.isFinite(numeric) ? Math.round(numeric) : 0;
      } else if (kind === "list") {
        row[key] = input.value.split(/[,，]/).map((text) => text.trim()).filter(Boolean);
      } else row[key] = input.value;
      if (scope === "weekly_classes" && row.source === "pdf" &&
          ["title", "weekday", "start", "end", "weeks", "location"].includes(key)) {
        row.manual_override = true;
      }
      saveDraft();
      if (onChange) onChange(input);
      schedulePreview(420);
    };
    input.addEventListener("input", apply);
    input.addEventListener("change", apply);
  }

  function m2CurrentCatalog() {
    return m2Catalog.slice();
  }

  function m2CatalogFromData(data) {
    const map = new Map();
    if (data && Array.isArray(data.tasks)) {
      for (const task of data.tasks) {
        if (task && task.task_id) map.set(task.task_id, task);
      }
    } else if (data && Array.isArray(data.included_tasks)) {
      for (const task of data.included_tasks) {
        if (task && task.task_id && !map.has(task.task_id)) map.set(task.task_id, task);
      }
    }
    if (data && data.coverage && Array.isArray(data.coverage.missing)) {
      for (const item of data.coverage.missing) {
        if (item && item.field === "estimate" && item.task_id && !map.has(item.task_id)) {
          map.set(item.task_id, {
            task_id: item.task_id,
            title: item.title || item.task_id,
            estimated_minutes: null,
            deadline: item.deadline,
          });
        }
      }
    }
    return Array.from(map.values()).sort((a, b) => String(a.task_id).localeCompare(String(b.task_id)));
  }

  function ensureCandidatePanel() {
    if ($("planner-m2-candidates")) return;
    const layout = document.querySelector(".planner-layout");
    if (!layout) return;
    const panel = make("section", "planner-panel planner-m2-candidates");
    panel.id = "planner-m2-candidates";
    panel.hidden = true;
    panel.setAttribute("aria-label", "候选方案与压力测试");
    const head = make("div", "planner-panel__head");
    head.append(make("h3", "", "候选方案与压力测试"));
    head.append(make("p", "muted", context?.adoptions && draft.mode === "real"
      ? "两种候选都已独立验算。符合收工目标的不同安排可在下方核对。"
      : "两种候选都已独立验算；只用于比较，不采用、不写入。"));
    const grid = make("div", "planner-candidate-grid");
    grid.id = "planner-candidate-grid";
    const summary = make("p", "planner-candidate-summary muted");
    summary.id = "planner-candidate-summary";
    const stress = make("div", "planner-stress");
    stress.id = "planner-stress";
    panel.append(head, grid, summary, stress);
    layout.after(panel);
  }

  function proofLabel(proof) {
    return {
      exhaustive_grid: "穷举证明最早",
      lower_bound: "达到当前时刻下界，已证最早",
      timeout: "搜索超时，未证最早",
      model_truncated: "拆分枚举未穷尽，未证最早",
      fixed_conflict: "固定安排冲突",
    }[proof] || String(proof || "");
  }

  function renderCandidatePanel(data) {
    ensureCandidatePanel();
    const panel = $("planner-m2-candidates");
    const grid = $("planner-candidate-grid");
    const summaryNode = $("planner-candidate-summary");
    const stressNode = $("planner-stress");
    if (!panel || !grid || !summaryNode || !stressNode) return;
    const candidates = Array.isArray(data.candidates) ? data.candidates : [];
    const stress = data.stress || null;
    if (!candidates.length && !stress) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    grid.replaceChildren();
    candidates.forEach((candidate) => {
      const card = make("article", "planner-candidate-card planner-candidate-card--" + String(candidate.id || candidate.strategy));
      const head = make("div", "planner-candidate-card__head");
      head.append(make("strong", "", candidate.label || candidate.id || "候选"));
      const status = candidate.status === "feasible"
        ? `今晚 ${candidate.finish_local} 收工`
        : candidate.status === "infeasible" ? "排不下" : "未算完";
      head.append(make("span", "planner-candidate-card__finish", status));
      card.append(head);
      card.append(make("p", "planner-source__meta", candidate.description || ""));
      if (candidate.status === "feasible") {
        const metrics = candidate.metrics || {};
        const facts = [
          proofLabel(candidate.proof),
          `最紧任务余量 ${Number(metrics.min_buffer_minutes || 0)} 分钟`,
          `共 ${Number(metrics.chunk_count || 0)} 段`,
        ];
        if (metrics.locked_chunks) facts.push(`锁定 ${metrics.locked_chunks} 段`);
        card.append(make("p", "planner-candidate-card__meta", facts.join(" · ")));
        const list = make("ol", "planner-candidate-blocks");
        for (const block of candidate.blocks || []) {
          const li = make("li", block.locked ? "is-locked" : "");
          li.append(
            make("time", "", `${displayDeadline(block.start)}–${isoClock(block.end)}`),
            make("span", "", ` ${block.title}${block.locked ? " · 锁定" : ""}${block.location ? " · " + block.location : ""}`)
          );
          list.append(li);
        }
        card.append(list);
      } else {
        card.append(make("p", "planner-candidate-card__meta", `${proofLabel(candidate.proof)} · 未提供可执行安排`));
      }
      grid.append(card);
    });
    summaryNode.textContent = data.candidate_comparison && data.candidate_comparison.summary
      ? data.candidate_comparison.summary
      : "";
    stressNode.replaceChildren();
    if (stress && Array.isArray(stress.scenarios)) {
      stressNode.append(make("h4", "", "压力测试（逐项重新求解，不是成功概率）"));
      const list = make("div", "planner-stress-list");
      for (const item of stress.scenarios) {
        const tone = item.feasible === true ? "ok" : item.feasible === false ? "bad" : "unknown";
        const chip = make("div", "planner-stress-item planner-stress-item--" + tone);
        const label = item.feasible === true
          ? `可行${item.finish_local ? " · " + item.finish_local : ""}${item.optimal ? "" : "（未证最早）"}`
          : item.feasible === false ? "排不下" : "未算完";
        chip.append(make("strong", "", item.label), make("span", "", label));
        chip.title = item.message || "";
        list.append(chip);
      }
      stressNode.append(list);
      if (stress.summary) stressNode.append(make("p", "muted", stress.summary));
    }
  }

  function ensureM2Editor() {
    if (!backendSupportsM2() || m2EditorReady || $("planner-m2-editor")) return;
    const host = $("planner-setup");
    if (!host) return;
    const wrap = make("div", "planner-m2-editor");
    wrap.id = "planner-m2-editor";
    const details = document.createElement("details");
    details.id = "planner-m2-details";
    details.className = "planner-m2-block";
    details.open = true;
    details.append(make("summary", "planner-rules-only", "任务、资源与通勤设置"));
    const overview=make("section","planner-calendar-items");
    overview.id="course-week";
    details.append(overview);
    details.append(make("p", "muted planner-rules-only", "全部只在本页作为临时假设；不写正式库、不生成重复任务、不改官方时间。留空字段表示沿用当前只读映射。"));
    const top = make("div", "planner-m2-top");
    const term = m2Input("date", draft.m2.term_start || "");
    term.id = "planner-m2-term";
    const exam = m2Input("text", draft.m2.exam_weeks.join(", "), "例如 2026-12-29, 2026-12-30");
    exam.id = "planner-m2-exam";
    top.append(m2Field("学期第 1 周起始日（单双周/周次范围必填）", term), m2Field("考试周（填任意一天，逗号分隔）", exam));
    const settings=make("details","planner-calendar-items course-settings");
    const settingsLabel=make("summary","","学期与考试周设置");
    settings.append(settingsLabel,top);details.append(settings);
    term.addEventListener("change", () => {
      draft.m2.term_start = term.value || "";
      saveDraft();
      schedulePreview(350);
    });
    exam.addEventListener("change", () => {
      draft.m2.exam_weeks = exam.value.split(/[,，\s]+/).map((text) => text.trim()).filter((text) => /^\d{4}-\d{2}-\d{2}$/.test(text));
      saveDraft();
      schedulePreview(350);
    });

    const sections = make("div", "planner-m2-columns");
    const left = make("section", "planner-m2-section");
    const toolbar=make("div","course-head");
    const total=make("span","muted");total.id="course-total";
    const search=make("input","course-search");search.type="search";search.id="course-search";
    search.placeholder="搜索课程、教师或地点";search.setAttribute("aria-label",search.placeholder);
    search.oninput=filterCourses;
    toolbar.append(make("h3","","全部课程"),total,search);
    left.append(toolbar,make("p","course-help","按星期和上课时间排列。点击课程可编辑，具体上课日期以周次和调课设置为准。"));
    const rules = make("div", "planner-m2-rows"); rules.id = "planner-m2-rules";
    const columns=make("div","course-summary course-labels");
    for(const label of ["上课时间","课程 / 教师","地点","上课周次",""])columns.append(make("span","",label));
    left.append(columns,rules);
    toolbar.append(makeButton("btn btn-outline btn-compact", "＋ 添加周课表规则", () => {
      draft.m2.weekly_classes.push({ id: plannerUid("rule"), title: "新课表规则", weekday: 1, start: "19:00", end: "20:00", weeks: "all", skip_exam_weeks: false, location: "", resources: [], week_list: [], week_text: "", teachers: [], source: "" });
      search.value="";
      saveDraft(); renderM2Rules(); renderM2Exceptions(); schedulePreview(0);
      const added=byId("planner-m2-rules").querySelector('[data-course-index="'+(draft.m2.weekly_classes.length-1)+'"]');
      if(added){added.open=true;added.querySelector("input").select();added.scrollIntoView({block:"center"})}
    }));
    left.append(make("h4", "course-subtitle", "停课、改时与补课"));
    const exceptions = make("div", "planner-m2-rows"); exceptions.id = "planner-m2-exceptions";
    left.append(exceptions);
    left.append(makeButton("btn btn-outline btn-compact", "＋ 添加课表例外", () => {
      draft.m2.timetable_exceptions.push({ kind: "cancel", date: (context && context.horizon && context.horizon.start) || localToday(), rule_id: draft.m2.weekly_classes[0] ? draft.m2.weekly_classes[0].id : "", title: "", start: "", end: "", location: "" });
      saveDraft(); renderM2Exceptions(); schedulePreview(0);
    }));
    const right = make("section", "planner-m2-section");
    right.append(make("h4", "", "资源（独占，最多 1 项同时使用）"));
    const resources = make("div", "planner-m2-rows"); resources.id = "planner-m2-resources";
    right.append(resources);
    right.append(makeButton("btn btn-outline btn-compact", "＋ 添加资源", () => {
      draft.m2.resources.push({ id: plannerUid("res"), name: "新资源", kind: "equipment" });
      saveDraft(); renderM2Resources(); renderM2ResourceWindows(); renderM2TaskRows({ tasks: m2CurrentCatalog() }, true); schedulePreview(0);
    }));
    right.append(make("h4", "", "资源可用时段（留空该资源=可用时间均可申请）"));
    const rw = make("div", "planner-m2-rows"); rw.id = "planner-m2-resource-windows";
    right.append(rw);
    right.append(makeButton("btn btn-outline btn-compact", "＋ 添加资源可用时段", () => {
      draft.m2.resource_windows.push({ resource_id: draft.m2.resources[0] ? draft.m2.resources[0].id : "", date: realDate(), start: "19:00", end: "20:00" });
      saveDraft(); renderM2ResourceWindows(); schedulePreview(0);
    }));
    const travel = make("div", "planner-m2-rows");
    travel.id = "planner-m2-travel";
    right.prepend(travel);
    left.classList.add("planner-calendar-items");
    right.classList.add("planner-resources");
    sections.append(left, right);
    details.append(sections);

    const taskSection = make("section", "planner-m2-section");
    taskSection.append(make("h4", "", "工时补录 / 可分块 / 依赖 / 地点 / 资源"));
    taskSection.append(make("p", "muted", "每项留空=沿用只读映射的估时与默认规则；填写后只作用于本次预览。总估时=全部工作（含锁定块）；可拆段数包含锁定段。"));
    const taskRows = make("div", "planner-m2-rows"); taskRows.id = "planner-m2-task-rules";
    taskSection.append(taskRows);
    taskSection.classList.add("planner-rules-only");
    details.append(taskSection);

    const lockSection = make("section", "planner-m2-section");
    lockSection.append(make("h4", "", "锁定已有工作块（不可移动，从总估时中只扣一次）"));
    const lockRows = make("div", "planner-m2-rows"); lockRows.id = "planner-m2-locks";
    lockSection.append(lockRows);
    lockSection.append(makeButton("btn btn-outline btn-compact", "＋ 锁定一块工作", () => {
      const first = m2CurrentCatalog()[0];
      const estimated = Number(first && (first.remaining_minutes !== undefined ? first.remaining_minutes : (first.estimated_minutes !== undefined ? first.estimated_minutes : first.estimate_minutes)));
      const duration = Number.isFinite(estimated) && estimated > 0 ? Math.min(30, Math.max(1, estimated)) : 30;
      draft.m2.locked_blocks.push({ task_id: first ? first.task_id : "", date: realDate(), start: "19:00", end: clockText(19 * 60 + duration) });
      saveDraft(); renderM2Locks(); schedulePreview(0);
    }));
    lockSection.classList.add("planner-rules-only");
    details.append(lockSection);

    const aiSection = make("section", "planner-m2-section planner-m2-ai planner-calendar-items");
    aiSection.append(make("h4", "", "AI 智能识别课表（可用原始文件）"));
    aiSection.append(make("p", "muted", "上传原始课表 PDF / TXT / CSV / XLSX / DOCX / ICS（≤5MB）。会提取文件文字发送给当前配置的模型，生成标准周课表规则；只有后半学期的课会按“第10–16周”之类的精确周次保留，不会擅自改成全学期。先预览核对，再点“加入本次临时课表”才写入浏览器本地草稿；不写正式库。"));
    const aiFile = document.createElement("input");
    aiFile.type = "file"; aiFile.id = "planner-m2-ai-file";
    aiFile.accept = ".pdf,.txt,.md,.csv,.tsv,.json,.ics,.xlsx,.docx";
    aiFile.setAttribute("aria-label", "选择任意课表原始文件交给 AI 识别");
    const aiStatus = make("p", "planner-source__meta"); aiStatus.id = "planner-m2-ai-status";
    aiFile.addEventListener("change", async () => {
      const chosen = aiFile.files && aiFile.files[0];
      if (!chosen) return;
      try {
        if (chosen.size > 5 * 1024 * 1024) {
          setStickyBanner({ kind: "error", message: "AI 课表文件超过 5MB 上限，未导入。" });
          aiFile.value = ""; return;
        }
        aiStatus.textContent = "正在提取文件文字并让 AI 识别课表…（可能需要几十秒，请勿关闭页面）";
        aiFile.disabled = true;
        const data = await readFileBase64(chosen);
        const response = await fetch("/api/planner/timetable/ai", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: chosen.name, data }),
        });
        let result = null;
        try { result = await response.json(); } catch (_) { /* non-JSON error */ }
        if (!response.ok || !result || !result.ok) throw new Error((result && result.error) || ("HTTP " + response.status));
        pdfPreview = result;
        pdfConfirmPending = false;
        setStickyBanner(null);
        const termInput = $("planner-m2-term");
        if (result.term_start && termInput && !termInput.value) termInput.value = result.term_start;
        if (termInput && termInput.value) draft.m2.term_start = termInput.value;
        const count = result.counts && result.counts.rules ? result.counts.rules : (result.weekly_classes || []).length;
        aiStatus.textContent = "AI 识别完成：" + count + " 条周课表规则（" + chosen.name + "）。"
          + (result.term_start ? "第1周起始日建议 " + result.term_start + "，请核对。" : "未确认第1周起始日，请在上方填写。")
          + "确认下方预览后点“加入本次临时课表”。";
        renderM2PdfPanel();
      } catch (error) {
        aiFile.value = "";
        aiStatus.textContent = "";
        setStickyBanner({ kind: "error", message: "AI 课表识别失败：" + (error && error.message ? error.message : "未知错误") });
      } finally {
        aiFile.disabled = false;
      }
    });
    aiSection.append(aiFile, aiStatus);
    details.append(aiSection);

    const pdfSection = make("section", "planner-m2-section planner-m2-pdf planner-calendar-items");
    pdfSection.append(make("h4", "", "本地 PDF 课表导入（本科学生课表）"));
    pdfSection.append(make("p", "muted", "选择教务系统开放下载的课表 PDF。只在本机解析并预览；点“加入本次临时课表”后才进入当前草稿，不写正式库、不改官方时间。PDF只有节次，默认钟点按默认本科作息填入，请核对。"));
    const pdfFile = document.createElement("input");
    pdfFile.type = "file"; pdfFile.id = "planner-m2-pdf-file"; pdfFile.accept = ".pdf,application/pdf";
    pdfFile.setAttribute("aria-label", "选择课表 PDF");
    pdfFile.addEventListener("change", async () => {
      const chosen = pdfFile.files && pdfFile.files[0];
      if (!chosen) return;
      try {
        if (chosen.size > 5 * 1024 * 1024) {
          setStickyBanner({ kind: "error", message: "课表 PDF 超过 5MB 上限，未导入。" });
          pdfFile.value = "";
          return;
        }
        const data = await readFileBase64(chosen);
        const response = await fetch("/api/planner/timetable/pdf", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: chosen.name, data }),
        });
        let result = null;
        try { result = await response.json(); } catch (_) { /* non-JSON error */ }
        if (!response.ok || !result || !result.ok) {
          throw new Error((result && result.error) || ("HTTP " + response.status));
        }
        pdfPreview = result;
        pdfConfirmPending = false;
        setStickyBanner(null);
        renderM2PdfPanel();
      } catch (error) {
        pdfFile.value = "";
        setStickyBanner({ kind: "error", message: "课表 PDF 导入失败：" + (error && error.message ? error.message : "未知错误") });
      }
    });
    pdfSection.append(pdfFile);
    const pdfButtons = make("div", "planner-m2-inline");
    const pdfAdd = makeButton("btn btn-outline btn-compact", "加入本次临时课表", () => addPdfTimetable());
    pdfAdd.id = "planner-m2-pdf-add";
    const pdfRemove = makeButton("btn btn-quiet btn-compact", "移除全部导入课表", () => removePdfTimetable());
    pdfRemove.id = "planner-m2-pdf-remove";
    pdfButtons.append(pdfAdd, pdfRemove);
    pdfSection.append(pdfButtons);
    const pdfStatus = make("div", "planner-m2-ics-status"); pdfStatus.id = "planner-m2-pdf-status";
    const pdfResult = make("div", "planner-m2-ics-result planner-m2-pdf-result"); pdfResult.id = "planner-m2-pdf-result";
    pdfSection.append(pdfStatus, pdfResult);
    details.append(pdfSection);

    const icsSection = make("section", "planner-m2-section planner-m2-ics");
    icsSection.append(make("h4", "", "本地 ICS 预览导入（只在本机解析，按 UID + 发生时间去重）"));
    const file = document.createElement("input");
    file.type = "file"; file.id = "planner-m2-ics-file"; file.accept = ".ics,text/calendar";
    file.addEventListener("change", async () => {
      const chosen = file.files && file.files[0];
      if (!chosen) return;
      try {
        const text = await chosen.text();
        if (text.length > 58000) {
          setStickyBanner({ kind: "error", message: "ICS 文本超过本机 API 64KB 请求上限，未导入；请拆分文件或减少事件。" });
          return;
        }
        draft.m2.ics_text = text;
        draft.m2.ics_include = false;
        saveDraft();
        triggerPreview();
      } catch (error) {
        setStickyBanner({ kind: "error", message: "读取本地 ICS 文件失败：" + (error && error.message ? error.message : "未知错误") });
      }
    });
    icsSection.append(file);
    const icsButtons = make("div", "planner-m2-inline");
    const toggle = makeButton("btn btn-outline btn-compact", "加入本次临时课表", () => {
      if (!draft.m2.ics_text) return;
      draft.m2.ics_include = !draft.m2.ics_include;
      saveDraft(); triggerPreview();
    });
    toggle.id = "planner-m2-ics-toggle";
    const clear = makeButton("btn btn-quiet btn-compact", "移除 ICS", () => {
      draft.m2.ics_text = ""; draft.m2.ics_include = false; saveDraft();
      const input = $("planner-m2-ics-file"); if (input) input.value = "";
      triggerPreview();
    });
    clear.id = "planner-m2-ics-clear";
    icsButtons.append(toggle, clear);
    icsSection.append(icsButtons);
    const icsStatus = make("div", "planner-m2-ics-status"); icsStatus.id = "planner-m2-ics-status";
    const icsResult = make("div", "planner-m2-ics-result"); icsResult.id = "planner-m2-ics-result";
    icsSection.append(icsStatus, icsResult);
    details.append(icsSection);
    wrap.append(details);
    host.after(wrap);
    m2EditorReady = true;
    renderCourseWeek(null);
    renderM2PdfPanel();
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const value = String(reader.result || "");
        const comma = value.indexOf(",");
        resolve(comma >= 0 ? value.slice(comma + 1) : value);
      };
      reader.onerror = () => reject(reader.error || new Error("读取文件失败"));
      reader.readAsDataURL(file);
    });
  }

  function m2WeekListText(weeks) {
    const list = Array.isArray(weeks)
      ? Array.from(new Set(weeks.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 60))).sort((a, b) => a - b)
      : [];
    if (!list.length) return "";
    const runs = [];
    let start = list[0]; let previous = list[0];
    for (const week of list.slice(1)) {
      if (week === previous + 1) { previous = week; continue; }
      runs.push(start === previous ? String(start) : `${start}–${previous}`);
      start = previous = week;
    }
    runs.push(start === previous ? String(start) : `${start}–${previous}`);
    return runs.join("、") + "周";
  }

  function pdfWeekdayText(rule) {
    const weekday = Number(rule && rule.weekday);
    return weekday >= 1 && weekday <= 7 ? "周" + "一二三四五六日"[weekday - 1] : "";
  }

  function pdfRuleWeekLabel(rule) {
    if (rule && Array.isArray(rule.week_list) && rule.week_list.length) return m2WeekListText(rule.week_list);
    const key = rule && rule.weeks;
    if (key === "odd") return "单周";
    if (key === "even") return "双周";
    if (key === "all") return "每周";
    return String(key || "");
  }

  function pdfRuleCore(rule) {
    const source = rule && typeof rule === "object" ? rule : {};
    const weeksList = Array.isArray(source.week_list)
      ? Array.from(new Set(source.week_list.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 60))).sort((a, b) => a - b)
      : [];
    const teachers = Array.isArray(source.teachers) ? source.teachers.map((name) => String(name || "").trim()).filter(Boolean) : [];
    return {
      title: String(source.title || "").trim(),
      weekday: Number(source.weekday) || 0,
      start: String(source.start || ""),
      end: String(source.end || ""),
      weeks: weeksList.length ? weeksList : String(source.weeks || "all"),
      location: String(source.location || "").replace(/\s+/g, ""),
      teachers: teachers.slice().sort().join("|"),
    };
  }

  function pdfRuleSignature(rule) {
    return canonicalJson(pdfRuleCore(rule));
  }

  function pdfChangedFields(existing, incoming) {
    const left = pdfRuleCore(existing);
    const right = pdfRuleCore(incoming);
    const fields = [];
    if (left.title !== right.title) fields.push({ label: "名称", old: left.title || "（空）", next: right.title || "（空）" });
    if (left.weekday !== right.weekday || left.start !== right.start || left.end !== right.end) {
      fields.push({
        label: "时间",
        old: `${pdfWeekdayText(existing)} ${existing.start || "--:--"}–${existing.end || "--:--"}`,
        next: `${pdfWeekdayText(incoming)} ${incoming.start || "--:--"}–${incoming.end || "--:--"}`,
      });
    }
    if (canonicalJson(left.weeks) !== canonicalJson(right.weeks)) {
      fields.push({ label: "周次", old: pdfRuleWeekLabel(existing) || "（空）", next: pdfRuleWeekLabel(incoming) || "（空）" });
    }
    if (left.location !== right.location) fields.push({ label: "教室", old: existing.location || "（空）", next: incoming.location || "（空）" });
    if (left.teachers !== right.teachers) {
      fields.push({
        label: "教师",
        old: (existing.teachers || []).join("、") || "（空）",
        next: (incoming.teachers || []).join("、") || "（空）",
      });
    }
    return fields;
  }

  function pdfRuleSummary(rule) {
    const when = [pdfWeekdayText(rule), `${rule.start || "--:--"}–${rule.end || "--:--"}`].filter(Boolean).join(" ");
    return [rule.title || "（未命名）", when, pdfRuleWeekLabel(rule), rule.location || "未填地点"].filter(Boolean).join(" · ");
  }

  function pdfPairScore(existing, incoming) {
    const left = pdfRuleCore(existing);
    const right = pdfRuleCore(incoming);
    let score = 0;
    if (left.weekday === right.weekday) score += 3;
    const leftWeeks = Array.isArray(left.weeks) ? left.weeks : [];
    const rightWeeks = Array.isArray(right.weeks) ? right.weeks : [];
    const union = new Set([...leftWeeks, ...rightWeeks]);
    if (union.size) {
      const overlap = leftWeeks.filter((week) => rightWeeks.includes(week)).length;
      score += (overlap / union.size) * 4;
    }
    if (left.start === right.start && left.end === right.end) score += 3;
    else if (left.start === right.start || left.end === right.end) score += 1;
    if (left.location && left.location === right.location) score += 4;
    if (left.teachers && left.teachers === right.teachers) score += 1;
    return score;
  }

  // Compare the uploaded PDF with the PDF-sourced rules in the draft.
  // - non-PDF (手填) rules are never candidates for update/removal;
  // - PDF rules the user edited (manual_override) are kept as-is;
  // - remaining PDF rules match by id first, then by title + similarity so a
  //   moved weekday/time/classroom is reported as a change, not add+remove.
  function diffPdfTimetable(rules, previewRules) {
    const incoming = (Array.isArray(previewRules) ? previewRules : [])
      .filter((raw) => raw && typeof raw === "object" && raw.id)
      .map((raw) => {
        const clean = normalizeM2({ weekly_classes: [raw] }).weekly_classes[0];
        clean.source = "pdf";
        clean.manual_override = false;
        return clean;
      });
    const existingPdf = [];
    for (const rule of (Array.isArray(rules) ? rules : [])) {
      if (rule && typeof rule === "object" && rule.source === "pdf") existingPdf.push(rule);
    }
    const syncable = existingPdf.filter((rule) => !rule.manual_override);
    const lockedRules = existingPdf.filter((rule) => rule.manual_override);
    const usedIncoming = new Set();
    const usedExisting = new Set();
    const changed = [];
    const unchanged = [];
    const added = [];
    const removed = [];
    const syncById = new Map(syncable.map((rule) => [rule.id, rule]));
    const lockedById = new Map(lockedRules.map((rule) => [rule.id, rule]));
    incoming.forEach((rule, index) => {
      const existing = syncById.get(rule.id);
      if (existing && !usedExisting.has(existing)) {
        usedIncoming.add(index);
        usedExisting.add(existing);
        if (pdfRuleSignature(existing) === pdfRuleSignature(rule)) unchanged.push({ existing, incoming: rule });
        else changed.push({ existing, incoming: rule, fields: pdfChangedFields(existing, rule), idChanged: false });
        return;
      }
      if (lockedById.has(rule.id)) usedIncoming.add(index);
    });
    const incomingByTitle = new Map();
    incoming.forEach((rule, index) => {
      if (usedIncoming.has(index)) return;
      const title = pdfRuleCore(rule).title;
      if (!incomingByTitle.has(title)) incomingByTitle.set(title, []);
      incomingByTitle.get(title).push({ rule, index });
    });
    const existingByTitle = new Map();
    for (const rule of syncable) {
      if (usedExisting.has(rule)) continue;
      const title = pdfRuleCore(rule).title;
      if (!existingByTitle.has(title)) existingByTitle.set(title, []);
      existingByTitle.get(title).push(rule);
    }
    const pairedIncoming = new Set();
    const pairedExisting = new Set();
    for (const [title, incomingGroup] of incomingByTitle) {
      const existingGroup = existingByTitle.get(title) || [];
      if (!existingGroup.length) continue;
      const candidates = [];
      incomingGroup.forEach((item, ii) => existingGroup.forEach((existing, ei) => {
        candidates.push({ item, existing, score: pdfPairScore(existing, item.rule), ii, ei });
      }));
      candidates.sort((a, b) => b.score - a.score || a.ii - b.ii || a.ei - b.ei);
      for (const candidate of candidates) {
        if (candidate.score <= 0) continue;
        if (pairedIncoming.has(candidate.item.index) || pairedExisting.has(candidate.existing)) continue;
        pairedIncoming.add(candidate.item.index);
        pairedExisting.add(candidate.existing);
        if (pdfRuleSignature(candidate.existing) === pdfRuleSignature(candidate.item.rule)) {
          unchanged.push({ existing: candidate.existing, incoming: candidate.item.rule });
        } else {
          changed.push({
            existing: candidate.existing,
            incoming: candidate.item.rule,
            fields: pdfChangedFields(candidate.existing, candidate.item.rule),
            idChanged: candidate.existing.id !== candidate.item.rule.id,
          });
        }
      }
    }
    incoming.forEach((rule, index) => {
      if (!usedIncoming.has(index) && !pairedIncoming.has(index)) added.push(rule);
    });
    for (const rule of syncable) {
      if (!usedExisting.has(rule) && !pairedExisting.has(rule)) removed.push(rule);
    }
    return {
      added, removed, changed, unchanged,
      protectedRules: lockedRules, protectedCount: lockedRules.length,
      actionable: added.length + removed.length + changed.length,
    };
  }

  function pdfRuleMergedWithExisting(existing, incoming) {
    const base = normalizeM2({ weekly_classes: [incoming] }).weekly_classes[0];
    return {
      ...base,
      id: incoming.id,
      source: "pdf",
      manual_override: false,
      skip_exam_weeks: Boolean(existing.skip_exam_weeks),
      resources: Array.isArray(existing.resources) ? existing.resources.slice() : [],
    };
  }

  // Pure application of a diff: manual rules pass through untouched, removed
  // PDF rules lose their exceptions, moved rules remap exception rule_id.
  function applyPdfTimetableDiff(rules, exceptions, diff) {
    const changes = new Map(diff.changed.map((change) => [change.existing.id, change.incoming]));
    const removedIds = new Set(diff.removed.map((rule) => rule.id));
    const idMap = new Map();
    const nextRules = [];
    for (const rule of rules) {
      if (!rule || rule.source !== "pdf") { nextRules.push(rule); continue; }
      const incoming = changes.get(rule.id);
      if (incoming) {
        const updated = pdfRuleMergedWithExisting(rule, incoming);
        nextRules.push(updated);
        idMap.set(rule.id, updated.id);
        continue;
      }
      if (removedIds.has(rule.id)) continue;
      nextRules.push(rule);
    }
    for (const incoming of diff.added) {
      const copy = normalizeM2({ weekly_classes: [incoming] }).weekly_classes[0];
      copy.source = "pdf";
      copy.manual_override = false;
      if (nextRules.some((rule) => rule.id === copy.id)) copy.id = plannerUid("rule");
      nextRules.push(copy);
    }
    const nextExceptions = (Array.isArray(exceptions) ? exceptions : [])
      .filter((item) => !removedIds.has(item.rule_id))
      .map((item) => {
        if (idMap.has(item.rule_id) && idMap.get(item.rule_id) !== item.rule_id) return { ...item, rule_id: idMap.get(item.rule_id) };
        return item;
      });
    return { weekly_classes: nextRules, timetable_exceptions: nextExceptions };
  }

  function currentPdfDiff() {
    const previewRules = pdfPreview && Array.isArray(pdfPreview.weekly_classes) ? pdfPreview.weekly_classes : [];
    return diffPdfTimetable(draft.m2.weekly_classes, previewRules);
  }

  function commitPdfDiff(diff) {
    const result = applyPdfTimetableDiff(draft.m2.weekly_classes, draft.m2.timetable_exceptions, diff);
    draft.m2.weekly_classes = result.weekly_classes;
    draft.m2.timetable_exceptions = result.timetable_exceptions;
    pdfConfirmPending = false;
    saveDraft();
    renderM2Rules();
    renderM2Exceptions();
    renderM2PdfPanel();
    schedulePreview(0);
  }

  function addPdfTimetable() {
    if (!pdfPreview || !Array.isArray(pdfPreview.weekly_classes)) return;
    const termInput = $("planner-m2-term");
    if (termInput && /^\d{4}-\d{2}-\d{2}$/.test(termInput.value || "")) draft.m2.term_start = termInput.value;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.m2.term_start || "")) {
      setStickyBanner({ kind: "error", message: "请先在上方填写学期第 1 周起始日（例如 2026-08-31），再点“加入本次临时课表”。" });
      return;
    }
    const diff = currentPdfDiff();
    const hasPdfRules = draft.m2.weekly_classes.some((rule) => rule.source === "pdf");
    if (hasPdfRules && diff.actionable > 0) {
      pdfConfirmPending = true;
      renderM2PdfPanel();
      return;
    }
    if (hasPdfRules || diff.actionable === 0) {
      pdfConfirmPending = false;
      renderM2PdfPanel();
      return;
    }
    commitPdfDiff(diff);
  }

  function confirmPdfTimetableUpdate() {
    if (!pdfPreview || !Array.isArray(pdfPreview.weekly_classes)) return;
    const diff = currentPdfDiff();
    if (!diff.actionable) {
      pdfConfirmPending = false;
      renderM2PdfPanel();
      return;
    }
    commitPdfDiff(diff);
  }

  function cancelPdfTimetableUpdate() {
    pdfConfirmPending = false;
    renderM2PdfPanel();
  }

  function removePdfTimetable() {
    const removedIds = new Set(draft.m2.weekly_classes.filter((rule) => rule.source === "pdf").map((rule) => rule.id));
    if (!removedIds.size) return;
    draft.m2.weekly_classes = draft.m2.weekly_classes.filter((rule) => !removedIds.has(rule.id));
    draft.m2.timetable_exceptions = draft.m2.timetable_exceptions.filter((item) => !removedIds.has(item.rule_id));
    pdfConfirmPending = false;
    saveDraft();
    renderM2Rules();
    renderM2Exceptions();
    renderM2PdfPanel();
    schedulePreview(0);
  }

  function renderM2PdfPanel() {
    const status = $("planner-m2-pdf-status");
    if (!status) return;
    const result = $("planner-m2-pdf-result");
    const add = $("planner-m2-pdf-add");
    const remove = $("planner-m2-pdf-remove");
    const pdfRules = draft.m2.weekly_classes.filter((rule) => rule.source === "pdf");
    const previewRules = pdfPreview && Array.isArray(pdfPreview.weekly_classes) ? pdfPreview.weekly_classes : [];
    const diff = pdfPreview ? currentPdfDiff() : null;
    status.replaceChildren();
    let addDisabled = true;
    let addText = "加入本次临时课表";
    if (!pdfPreview) {
      if (pdfRules.length) {
        status.append(make("strong", "", `已有 ${pdfRules.length} 条导入的课表规则 · `));
        status.append(make("span", "", "重新选择同一份课表可预览并按内容比对。"));
      } else {
        status.append(make("span", "", "尚未选择课表文件。可用上方 AI 智能识别，或课表 PDF / ICS 预览。"));
      }
    } else if (!pdfRules.length) {
      const counts = pdfPreview.counts || {};
      status.append(make("strong", "", "仅预览，尚未加入 · "));
      status.append(make("span", "", `${pdfPreview.filename || "课表.pdf"} · ${counts.offerings || 0} 个排课 / ${counts.rules || 0} 条规则`));
      addDisabled = !previewRules.length;
    } else if (diff.actionable > 0) {
      const counts = pdfPreview.counts || {};
      status.append(make("strong", "", "发现课表差异，确认后更新 · "));
      status.append(make("span", "", `${pdfPreview.filename || "课表.pdf"} · 新增 ${diff.added.length} / 删除 ${diff.removed.length} / 修改 ${diff.changed.length} · 不变 ${diff.unchanged.length}${diff.protectedCount ? ` · 手改保留 ${diff.protectedCount}` : ""} · 共 ${counts.rules || 0} 条规则`));
      addDisabled = false;
      addText = `比对并确认更新（＋${diff.added.length} / －${diff.removed.length} / ～${diff.changed.length}）`;
    } else {
      const counts = pdfPreview.counts || {};
        status.append(make("strong", "", `已加入导入课表，内容一致${diff.protectedCount ? `（手改保留 ${diff.protectedCount} 条不覆盖）` : ""} · `));
      status.append(make("span", "", `${pdfPreview.filename || "课表.pdf"} · ${counts.offerings || 0} 个排课 / ${counts.rules || 0} 条规则`));
      addText = "已加入本次临时课表";
    }
    if (add) {
      add.disabled = addDisabled;
      add.textContent = addText;
    }
    if (remove) {
      remove.disabled = pdfRules.length === 0;
      remove.textContent = pdfRules.length ? `移除全部导入课表（${pdfRules.length}）` : "移除全部导入课表";
    }
    if (!result) return;
    result.replaceChildren();
    if (!pdfPreview) return;
    const term = pdfPreview.term || {};
    const termBits = [term.title, term.college, term.major, term.class_name].filter(Boolean);
    if (termBits.length) result.append(make("p", "planner-m2-pdf-meta", "识别：" + termBits.join(" · ")));
    const counts = pdfPreview.counts || {};
    if (pdfPreview.source === "ai-raw-file") {
      result.append(make("p", "planner-source__meta", `AI 已提取 ${counts.offerings || 0} 个排课候选 → ${counts.rules || 0} 条周课表规则，待核对 ${counts.warnings || 0}。`));
    } else {
      result.append(make("p", "planner-source__meta", `解析 ${counts.pages || 0} 页：${counts.offerings || 0} 个排课 → ${counts.rules || 0} 条周课表规则，待核对 ${counts.warnings || 0}。`));
    }
    if (diff && (diff.actionable > 0 || diff.protectedCount > 0)) {
      const diffBox = make("div", "planner-m2-pdf-diff");
      diffBox.id = "planner-m2-pdf-diff";
      diffBox.append(make("p", "planner-source__meta", `内容比对：新增 ${diff.added.length} 条、删除 ${diff.removed.length} 条、修改 ${diff.changed.length} 条、不变 ${diff.unchanged.length} 条${diff.protectedCount ? `、手改保留 ${diff.protectedCount} 条` : ""}。`));
      const diffList = make("ul", "planner-m2-pdf-diff-list");
      for (const rule of diff.added) diffList.append(make("li", "", "＋ 新增：" + pdfRuleSummary(rule)));
      for (const rule of diff.removed) diffList.append(make("li", "", "－ 删除：" + pdfRuleSummary(rule)));
      for (const change of diff.changed) {
        const details = change.fields.map((field) => `${field.label}：${field.old} → ${field.next}`).join("；");
        diffList.append(make("li", "", `～ 修改：${change.incoming.title || "（未命名）"} · ${details}`));
      }
      if (diff.protectedCount) {
        diffList.append(make("li", "", `已手改保留 ${diff.protectedCount} 条：不会自动覆盖；如需按新版导入更新，请先删除该条手改规则再重新导入。`));
      }
      diffBox.append(diffList);
      result.append(diffBox);
    }
    const list = make("ul", "planner-m2-pdf-rules");
    for (const rule of previewRules) {
      const weekdayLabel = rule.weekday_label || ("周" + "一二三四五六日"[Number(rule.weekday) - 1]);
      const pieces = [
        `${weekdayLabel} ${rule.start}–${rule.end}`,
        rule.title || "",
        rule.period_label || "",
        rule.week_text || m2WeekListText(rule.week_list),
        rule.location || "",
        Array.isArray(rule.teachers) && rule.teachers.length ? rule.teachers.join("、") : "",
      ];
      list.append(make("li", "", pieces.filter(Boolean).join(" · ")));
    }
    result.append(list);
    if (pdfConfirmPending && diff && diff.actionable > 0) {
      const confirmBox = make("div", "planner-m2-pdf-confirm");
      confirmBox.id = "planner-m2-pdf-confirm-box";
      confirmBox.style.display = "flex";
      confirmBox.style.flexWrap = "wrap";
      confirmBox.style.alignItems = "center";
      confirmBox.style.gap = "8px";
      confirmBox.append(make("p", "", "确认后按上方差异更新本次临时课表：新增的加入、删除的移除、修改的更新为导入的新内容；手填课程和已手改规则保留。只改浏览器草稿，不写正式库。"));
      const confirm = makeButton("btn btn-primary btn-compact", "确认更新本次临时课表", () => confirmPdfTimetableUpdate());
      confirm.id = "planner-m2-pdf-confirm";
      const cancel = makeButton("btn btn-quiet btn-compact", "取消", () => cancelPdfTimetableUpdate());
      cancel.id = "planner-m2-pdf-cancel";
      confirmBox.append(confirm, cancel);
      result.append(confirmBox);
    }
    const warnings = Array.isArray(pdfPreview.warnings) ? pdfPreview.warnings : [];
    if (warnings.length) {
      const warningList = make("ul", "planner-m2-ics-unsupported");
      for (const warning of warnings) warningList.append(make("li", "", "待核对：" + warning));
      result.append(warningList);
    }
    const bells = Array.isArray(pdfPreview.bell_schedule) ? pdfPreview.bell_schedule : [];
    if (bells.length >= 2) {
      const pairs = [];
      for (let index = 0; index + 1 < bells.length; index += 2) {
        pairs.push(`${bells[index].period}-${bells[index + 1].period}节 ${bells[index].start}–${bells[index + 1].end}`);
      }
      const bellLabel = pdfPreview.source === "ai-raw-file" ? "AI 换算所用默认作息（如原本只有节次，请核对）" : "默认钟点（默认本科，请核对）";
      result.append(make("p", "planner-m2-pdf-bell", bellLabel + "：" + pairs.join(" · ") + "。导入后可在每条规则的开始/结束输入框修改实际时间。"));
    }
  }

  function renderCourseWeek(data) {
    const host=$("course-week");
    if(!host)return;
    const events=(data?.busy||[]).filter(b=>["course","timetable_exception","ics"].includes(b.kind))
      .sort((a,b)=>a.start.localeCompare(b.start));
    host.replaceChildren();
    const head=make("div","course-head");
    head.append(make("h3","","未来七天"),make("span","muted",data ? "课程与日历占用 · "+events.length+" 项" : "正在读取课表…"));
    host.append(head);
    if(!data)return;
    const grid=make("div","course-days");
    for(let day=realDate(),i=0;i<7;i++,day=addIsoDay(day)){
      const items=events.filter(b=>isoDate(b.start)<=day && (isoDate(b.end)>day || (isoDate(b.end)===day && isoClock(b.end)!=="00:00")));
      const cell=make("div","course-day"+(i===0?" is-now":"")+(items.length?" has-class":""));
      const dayTitle=make("div","course-date",i===0?"今天":displayDate(day).split(" ")[1]);
      dayTitle.append(make("span","",day.slice(5).replace("-","/")));
      cell.append(dayTitle);
      if(!items.length)cell.append(make("div","course-empty",data?"无课表占用":"…"));
      for(const b of items){
        const item=make("div","course-slot");
        const start=isoDate(b.start)<day?"00:00":isoClock(b.start);
        const end=isoDate(b.end)>day?"24:00":isoClock(b.end);
        item.append(make("b","",start+"–"+end),make("strong","",b.title),
          make("span","",b.location || "未填地点"));
        cell.append(item);
      }
      grid.append(cell);
    }
    host.append(grid);
  }

  function courseSummary(summary,rule) {
    const info=make("span","course-name",rule.title || "未命名课程");
    if(rule.teachers?.length)info.append(make("small","",rule.teachers.join("、")));
    const time=make("span","course-time",pdfWeekdayText(rule));
    time.append(make("b","",(rule.start||"--:--")+"–"+(rule.end||"--:--")));
    const weeks=make("span","course-weeks",pdfRuleWeekLabel(rule));
    if(rule.skip_exam_weeks)weeks.append(make("small","","考试周停课"));
    summary.replaceChildren(time,info,make("span","course-place",rule.location||"未填地点"),weeks,make("span","course-chevron","⌄"));
  }

  function filterCourses(){
    const query=byId("course-search").value.trim().toLowerCase();
    let count=0;
    for(const el of byId("planner-m2-rules").querySelectorAll(".course-card")){
      el.hidden=!el.querySelector("summary").textContent.toLowerCase().includes(query);
      if(!el.hidden)count++;
    }
    byId("course-total").textContent=query?count+" 条匹配":count+" 条排课";
  }

  function renderM2Rules() {
    const container = $("planner-m2-rules");
    if (!container) return;
    container.replaceChildren();
    const rows = draft.m2.weekly_classes;
    byId("course-total").textContent=rows.length+" 条排课";
    if (!rows.length) {
      container.append(make("p", "planner-no-missing", "还没有周课表规则。可用下方“添加周课表规则”手填，或导入 PDF / ICS 预览。"));
      return;
    }
    const sorted=rows.map((rule,index)=>({rule,index})).sort((a,b)=>
      a.rule.weekday-b.rule.weekday || a.rule.start.localeCompare(b.rule.start));
    sorted.forEach(({rule,index}) => {
      const card=make("details","course-card");
      card.dataset.courseIndex=index;
      const summary=make("summary","course-summary");
      courseSummary(summary,rule);
      const row = make("div", "planner-m2-row planner-m2-rule-row");
      const title = m2Input("text", rule.title, "名称"); title.setAttribute("aria-label", "课表名称"); bindM2Field(title, "weekly_classes", index, "title", "string");
      const weekday = m2Select([["1", "周一"], ["2", "周二"], ["3", "周三"], ["4", "周四"], ["5", "周五"], ["6", "周六"], ["7", "周日"]], rule.weekday); weekday.setAttribute("aria-label", "星期"); bindM2Field(weekday, "weekly_classes", index, "weekday", "int");
      const start = m2Input("time", rule.start); start.setAttribute("aria-label", "开始时间"); bindM2Field(start, "weekly_classes", index, "start", "string");
      const end = m2Input("time", rule.end); end.setAttribute("aria-label", "结束时间"); bindM2Field(end, "weekly_classes", index, "end", "string");
      const exactWeeks = Array.isArray(rule.week_list) && rule.week_list.length > 0;
      const weeks = m2Select(exactWeeks ? [["all", "精确周次"]] : [["all", "每周"], ["odd", "单周"], ["even", "双周"]], exactWeeks ? "all" : rule.weeks); weeks.setAttribute("aria-label", "周次"); bindM2Field(weeks, "weekly_classes", index, "weeks", "string");
      if (exactWeeks) { weeks.disabled = true; weeks.title = "导入的精确周次；需改动请删除规则后重新导入"; }
      const skipLabel = make("label", "planner-m2-check");
      const skip = document.createElement("input"); skip.type = "checkbox"; skip.checked = Boolean(rule.skip_exam_weeks); skip.setAttribute("aria-label", "考试周停课");
      bindM2Field(skip, "weekly_classes", index, "skip_exam_weeks", "bool");
      skipLabel.append(skip, make("span", "", "考试周停"));
      const loc = m2Input("text", rule.location, "地点（通勤用）"); loc.setAttribute("list","travel-places"); loc.setAttribute("aria-label", "课表地点"); bindM2Field(loc, "weekly_classes", index, "location", "string");
      const res = m2Input("text", (rule.resources || []).join(", "), "资源 id（逗号）"); res.setAttribute("aria-label", "课表资源"); bindM2Field(res, "weekly_classes", index, "resources", "list");
      const remove = makeButton("planner-remove-window", "删除", () => {
        draft.m2.weekly_classes.splice(index, 1);
        saveDraft(); renderM2Rules(); renderM2Exceptions(); renderM2PdfPanel(); schedulePreview(0);
      });
      remove.setAttribute("aria-label", "删除课表规则");
      row.append(m2Field("名称", title), m2Field("星期", weekday), m2Field("开始", start), m2Field("结束", end), m2Field("周次", weeks), skipLabel, m2Field("地点", loc), m2Field("资源", res), remove);
      if (exactWeeks) row.append(make("span", "planner-m2-exact-weeks", "精确周次：" + (rule.week_text || m2WeekListText(rule.week_list))));
      row.addEventListener("input",()=>courseSummary(summary,rule));
      row.addEventListener("change",()=>{courseSummary(summary,rule);renderM2Exceptions()});
      card.addEventListener("toggle",()=>{
        if(!card.open && card.isConnected){
          const items=Array.from(container.children);
          const ordered=items.slice().sort((a,b)=>{
            const x=rows[a.dataset.courseIndex],y=rows[b.dataset.courseIndex];
            return x.weekday-y.weekday || x.start.localeCompare(y.start);
          });
          if(ordered.some((el,i)=>el!==items[i])) container.append(...ordered);
          filterCourses();
        }
      });
      card.append(summary,row);container.append(card);
    });
    filterCourses();
  }

  function renderM2Exceptions() {
    const container = $("planner-m2-exceptions");
    if (!container) return;
    container.replaceChildren();
    const rules = draft.m2.weekly_classes;
    if (!draft.m2.timetable_exceptions.length) {
      container.append(make("p", "planner-no-missing", "例外用于停课、改时、或调休补课（取消原安排 + 补一节）。"));
      return;
    }
    draft.m2.timetable_exceptions.forEach((item, index) => {
      const row = make("div", "planner-m2-row planner-m2-exception-row");
      const kind = m2Select([["cancel", "停课"], ["override", "改时"], ["add", "调休补课"]], item.kind); kind.setAttribute("aria-label", "例外类型"); bindM2Field(kind, "timetable_exceptions", index, "kind", "string");
      const date = m2Input("date", item.date); date.setAttribute("aria-label", "例外日期"); bindM2Field(date, "timetable_exceptions", index, "date", "string");
      const ruleOptions = [["", "（补课无需）"]].concat(rules.map((r) => [r.id, r.title || r.id]));
      const rule = m2Select(ruleOptions, item.rule_id); rule.setAttribute("aria-label", "对应课表规则"); bindM2Field(rule, "timetable_exceptions", index, "rule_id", "string");
      const title = m2Input("text", item.title, "补课名称"); title.setAttribute("aria-label", "补课名称"); bindM2Field(title, "timetable_exceptions", index, "title", "string");
      const start = m2Input("time", item.start); start.setAttribute("aria-label", "例外开始"); bindM2Field(start, "timetable_exceptions", index, "start", "string");
      const end = m2Input("time", item.end); end.setAttribute("aria-label", "例外结束"); bindM2Field(end, "timetable_exceptions", index, "end", "string");
      const loc = m2Input("text", item.location, "地点"); loc.setAttribute("list","travel-places"); loc.setAttribute("aria-label", "例外地点"); bindM2Field(loc, "timetable_exceptions", index, "location", "string");
      const remove = makeButton("planner-remove-window", "删除", () => {
        draft.m2.timetable_exceptions.splice(index, 1); saveDraft(); renderM2Exceptions(); schedulePreview(0);
      });
      remove.setAttribute("aria-label", "删除课表例外");
      row.append(m2Field("类型", kind), m2Field("日期", date), m2Field("对应规则", rule), m2Field("补课名称", title), m2Field("开始", start), m2Field("结束", end), m2Field("地点", loc), remove);
      container.append(row);
    });
  }

  function renderM2Resources() {
    const container = $("planner-m2-resources");
    if (!container) return;
    container.replaceChildren();
    if (!draft.m2.resources.length) {
      container.append(make("p", "planner-no-missing", "暂无资源约束。"));
      return;
    }
    draft.m2.resources.forEach((resource, index) => {
      const row = make("div", "planner-m2-row planner-m2-resource-row");
      row.append(make("code", "planner-m2-id", resource.id));
      const name = m2Input("text", resource.name, "资源名称"); name.setAttribute("aria-label", "资源名称"); bindM2Field(name, "resources", index, "name", "string");
      const kind = m2Select([["place", "场地"], ["equipment", "设备"]], resource.kind); kind.setAttribute("aria-label", "资源类型"); bindM2Field(kind, "resources", index, "kind", "string");
      const remove = makeButton("planner-remove-window", "删除", () => {
        const rid = resource.id;
        draft.m2.resources.splice(index, 1);
        draft.m2.resource_windows = draft.m2.resource_windows.filter((w) => w.resource_id !== rid);
        for (const rule of Object.values(draft.m2.task_rules)) {
          if (Array.isArray(rule.resources)) rule.resources = rule.resources.filter((x) => x !== rid);
        }
        saveDraft(); renderM2Resources(); renderM2ResourceWindows(); renderM2TaskRows({ tasks: m2CurrentCatalog() }, true); schedulePreview(0);
      });
      remove.setAttribute("aria-label", "删除资源");
      row.append(m2Field("名称", name), m2Field("类型", kind), remove);
      container.append(row);
    });
  }

  function renderM2ResourceWindows() {
    const container = $("planner-m2-resource-windows");
    if (!container) return;
    container.replaceChildren();
    const resources = draft.m2.resources;
    if (!draft.m2.resource_windows.length) {
      container.append(make("p", "planner-no-missing", "未列资源时段时，资源在任一所选可用时段均可申请（仍为独占）。"));
      return;
    }
    draft.m2.resource_windows.forEach((item, index) => {
      const row = make("div", "planner-m2-row planner-m2-resource-window-row");
      const options = resources.length ? resources.map((r) => [r.id, r.name || r.id]) : [["", "（先添加资源）"]];
      const resource = m2Select(options, item.resource_id); resource.setAttribute("aria-label", "资源可用时段对应资源"); bindM2Field(resource, "resource_windows", index, "resource_id", "string");
      const date = m2Input("date", item.date); date.setAttribute("aria-label", "资源可用日期"); bindM2Field(date, "resource_windows", index, "date", "string");
      const start = m2Input("time", item.start); start.setAttribute("aria-label", "资源可用开始"); bindM2Field(start, "resource_windows", index, "start", "string");
      const end = m2Input("time", item.end); end.setAttribute("aria-label", "资源可用结束"); bindM2Field(end, "resource_windows", index, "end", "string");
      const remove = makeButton("planner-remove-window", "删除", () => {
        draft.m2.resource_windows.splice(index, 1); saveDraft(); renderM2ResourceWindows(); schedulePreview(0);
      });
      remove.setAttribute("aria-label", "删除资源可用时段");
      row.append(m2Field("资源", resource), m2Field("日期", date), m2Field("开始", start), m2Field("结束", end), remove);
      container.append(row);
    });
  }

  // Direct observations remain authoritative. The shortest walk through known
  // edges is an estimate only for pairs without an observation.
  function routeGraph(edges) {
    const out = new Map();
    for (const row of edges) {
      const a = row.from.trim(), b = row.to.trim();
      if (!a || !b || !Number.isInteger(row.minutes) || row.minutes < 0 || row.minutes > 240) continue;
      if (!out.has(a)) out.set(a, new Map());
      if (!out.has(b)) out.set(b, new Map());
      out.get(a).set(b, row.minutes);
    }
    function routes(start) {
      const best = new Map([[start, 0]]), prev = new Map(), queue = new Set([start]);
      while (queue.size) {
        let node;
        for (const k of queue) if (node === undefined || best.get(k) < best.get(node)) node = k;
        queue.delete(node);
        for (const [dest, minutes] of out.get(node) || []) {
          const total = best.get(node) + minutes;
          if (best.has(dest) && best.get(dest) <= total) continue;
          best.set(dest, total);
          prev.set(dest, node);
          queue.add(dest);
        }
      }
      return end => {
        if (end === start) return { minutes: 0, path: [start] };
        const direct = out.get(start)?.get(end);
        if (direct !== undefined) return { minutes: direct, path: [start, end] };
        if (!best.has(end)) return null;
        const path = [end];
        while (path[0] !== start) path.unshift(prev.get(path[0]));
        return { minutes: best.get(end), path };
      };
    }
    return { out, routes };
  }

  // During a rolling upgrade the old local process accepts only explicit pairs.
  // Supply temporary estimates for relevant endpoints, never save them to the draft.
  function previewTravel(m) {
    const edges = m.travel_times.filter(t => t.from.trim() && t.to.trim())
      .map(t => ({ from: t.from.trim(), to: t.to.trim(), minutes: Math.round(t.minutes) }));
    if (context?.travel_routing === "direct_then_shortest" || !edges.length) return edges;
    const graph = routeGraph(edges);
    const active = new Set([...m.weekly_classes, ...m.timetable_exceptions,
      ...Object.values(m.task_rules), ...(context?.busy || []), ...(currentResult?.busy || [])]
      .map(t => String(t?.location || "").trim()).filter(t => graph.out.has(t)));
    if (m.ics_include && m.ics_text) for (const k of graph.out.keys()) active.add(k);
    for (const from of active) {
      let lookup;
      for (const to of active) {
        if (from === to || graph.out.get(from).has(to)) continue;
        lookup ||= graph.routes(from);
        const trip = lookup(to);
        if (trip && trip.minutes <= 240) edges.push({ from, to, minutes: trip.minutes });
      }
    }
    return edges;
  }

  const travelView = { origin: "", target: "", page: 0, rooms: false };
  function renderM2Travel() {
    const box = $("planner-m2-travel");
    if (!box) return;
    box.replaceChildren();
    const m = draft.m2, rows = m.travel_times, v = travelView;
    const graph = routeGraph(rows);
    const names = new Set([...graph.out.keys(), HOME_LOCATION]);
    for (const t of [...m.weekly_classes, ...m.timetable_exceptions, ...Object.values(m.task_rules)]) {
      const name = String(t?.location || "").trim();
      if (name) names.add(name);
    }
    const all = [...names].sort((a,b) => a.localeCompare(b, "zh-CN"));
    const list = make("datalist"); list.id = "travel-places";
    for (const name of all) list.append(new Option(name, name));
    box.append(list);
    if (!names.has(v.origin)) {
      v.origin = all.reduce((a,b) => (graph.out.get(b)?.size || 0) > (graph.out.get(a)?.size || 0) ? b : a, all[0] || "");
      v.page = 0;
    }
    const origin = v.origin;
    const lookup = graph.routes(origin);
    const others = all.filter(n => n !== origin);
    // Collapse reciprocal zero-minute rooms in the overview only. Exact room
    // names and any asymmetric measurements remain available in both pickers.
    const group = name => {
      const peers = [name];
      for (const [to,w] of graph.out.get(name) || []) {
        if (w === 0 && graph.out.get(to)?.get(name) === 0) peers.push(to);
      }
      return peers.sort((a,b) => a.length - b.length || a.localeCompare(b, "zh-CN"))[0];
    };
    const centerGroup = group(origin);
    const shown = others.filter(n => v.rooms || (group(n) === n && centerGroup !== n))
      .sort((a,b) => (lookup(a)?.minutes ?? Infinity) - (lookup(b)?.minutes ?? Infinity));
    const network = shown.length ? shown : others;
    if (!others.includes(v.target)) v.target = network[0] || "";
    const target = v.target, trip = target && lookup(target);
    const pageSize = 10;
    const pages = Math.max(1, Math.ceil(network.length / pageSize));
    if (v.page < 0) v.page = Math.max(0,Math.floor(network.indexOf(target)/pageSize));
    v.page = Math.min(v.page, pages - 1);
    const choose = (a,b) => {
      v.origin = a; v.target = b;
      v.page = -1;
      renderM2Travel();
    };
    const head = make("div","route-head");
    head.append(make("strong","", "步行路网"), make("span","",all.length + " 个地点 · " + rows.length + " 条有向记录"));
    const add = makeButton("btn btn-primary btn-compact","＋ 新地点 / 路线", () => editor("",origin));
    add.title = "添加通勤地点对";
    head.append(add);
    if (rows.length) {
      const clearAll = makeButton("btn btn-quiet btn-compact", "清空全部路线", () => {
        if (!window.confirm(`清空全部 ${rows.length} 条路线记录？地点名称仍会从课表和任务地点保留，但所有通勤时间将变为未连通。`)) return;
        commit([], "", origin);
      });
      clearAll.id = "route-clear-all";
      clearAll.title = "清空全部步行路线记录";
      head.append(clearAll);
    }
    box.append(head);
    const pickers = make("div","route-pickers");
    const fromPick = m2Select(all.map(n => [n,n]),origin);
    const toPick = m2Select(others.map(n => [n,n]),target);
    fromPick.onchange = () => choose(fromPick.value, "");
    toPick.onchange = () => choose(origin,toPick.value);
    const swap = makeButton("btn btn-outline btn-compact","⇄", () => choose(target,origin));
    swap.setAttribute("aria-label","交换起点和终点");
    swap.disabled = !target;
    pickers.append(m2Field("从这里出发",fromPick),swap,m2Field("查看目的地",toPick));
    if (origin) box.append(pickers);
    const detail = make("div","route-detail");
    const edit = make("div","route-editor");
    edit.hidden = true;
    if (target) {
      const inferred = trip && trip.path.length > 2;
      const title = !trip ? "未连通" : (inferred ? "约 " : "") + trip.minutes + " 分钟";
      detail.append(make("strong","",title),make("span","",trip ? trip.path.join(" → ") : origin + " → " + target));
      detail.append(makeButton("btn btn-outline btn-compact", trip && !inferred ? "编辑路线" : "补充直达", () => editor(origin,target)));
      if (trip && trip.path.length === 2) {
        const deleteDirection = makeButton("btn btn-quiet btn-compact", "删除此方向", () => {
          const old = rows.find(t => t.from.trim() === origin && t.to.trim() === target);
          if (!old) return;
          if (!window.confirm("删除 " + origin + " → " + target + " 的记录？返程保留，若存在绕行路线将改用估算。")) return;
          commit(rows.filter(t => t !== old), origin, target);
        });
        deleteDirection.id = "route-delete-direction";
        detail.append(deleteDirection);
      }
      box.append(detail);
    }
    if (trip && trip.minutes > 240 && !context?.travel_routing)
      box.append(make("span","route-note","此中转超过旧服务的 240 分钟上限，更新服务后才能参与排程。"));
    box.append(edit);
    function commit(next,a,b) {
      m.travel_times = next;
      const status = saveDraft();
      if (status === "error") {
        m.travel_times = rows;
        window.alert("路线未保存。请检查浏览器本地存储空间或刷新后重试。");
        return;
      }
      choose(a,b);
      refreshPlaces();
      if (status === "conflict" || status === "memory") {
        box.prepend(make("strong","route-note",status === "conflict" ? "另一个页面的草稿已更新。路线暂未保存，请在顶部处理冲突。" : "本地存储不可用，路线仅在此页面有效。"));
      }
      schedulePreview(0);
    }
    function editor(a,b) {
      edit.hidden = false;
      edit.replaceChildren();
      const src = m2Input("text",a,"输入新地点或选择已有地点");
      const dst = m2Input("text",b,"选择附近地点");
      for (const input of [src,dst]) input.setAttribute("list",list.id);
      const edge = (x,y) => rows.find(t => t.from.trim() === x && t.to.trim() === y);
      const minutes = m2Number(graph.out.get(a)?.get(b) ?? "", "0–240",0,240);
      const both = m2Input("checkbox","","");
      const label = make("label","route-check");
      label.append(both," 同时添加返程（相同分钟）");
      const msg = make("span","route-note");
      const buttons = make("div","route-buttons");
      const deletePlace = makeButton("btn btn-quiet btn-compact","删除该地点全部路线",()=>{
        const x = src.value.trim();
        const involved = rows.filter(t => t.from.trim() === x || t.to.trim() === x);
        if (!x || !involved.length) return;
        if (!window.confirm(`删除地点「${x}」的全部 ${involved.length} 条路线？其它地点之间的路线保留。`)) return;
        commit(rows.filter(t => t.from.trim() !== x && t.to.trim() !== x), "", origin === x ? "" : origin);
      });
      deletePlace.id = "route-delete-place";
      deletePlace.hidden = true;
      const save = makeButton("btn btn-primary btn-compact","保存路线", () => {
        const x = src.value.trim(), y = dst.value.trim(), w = minutes.valueAsNumber;
        if (!x || !y || x === y) { msg.textContent = "请选择两个不同的地点。"; return; }
        if (!Number.isInteger(w) || w < 0 || w > 240) { msg.textContent = "请填 0 至 240 的整数分钟。"; return; }
        const old = edge(x,y);
        if (old && old.minutes !== w && !window.confirm(x + " → " + y + " 已有 " + old.minutes + " 分钟，改为 " + w + " 分钟？")) return;
        const next = rows.filter(t => t !== old);
        next.push({from:x,to:y,minutes:w});
        if (both.checked && !edge(y,x)) next.push({from:y,to:x,minutes:w});
        commit(next,x,y);
      });
      const remove = makeButton("btn btn-outline btn-compact","删除此方向", () => {
        const x = src.value.trim(), y = dst.value.trim(), old = edge(x,y);
        if (old && window.confirm("删除 " + x + " → " + y + " 的记录？返程保留，若存在绕行路线将改用估算。"))
          commit(rows.filter(t => t !== old),x,y);
      });
      function update() {
        const x = src.value.trim(), y = dst.value.trim();
        const old = edge(x,y), back = edge(y,x);
        const involved = rows.filter(t => t.from.trim() === x || t.to.trim() === x);
        minutes.value = old?.minutes ?? "";
        remove.hidden = !old;
        deletePlace.hidden = !x || !involved.length;
        deletePlace.textContent = "删除该地点全部路线" + (involved.length ? `（${involved.length}）` : "");
        both.disabled = Boolean(back);
        both.checked = !back && !old;
        msg.textContent = back ? "返程已有 " + back.minutes + " 分钟，保持原值。" : "双向步行只填一次。单行或返程耗时不同请取消勾选。";
      }
      src.onchange = dst.onchange = update;
      update();
      buttons.append(save,makeButton("btn btn-outline btn-compact","取消", () => {edit.hidden=true;}),remove,deletePlace);
      edit.append(m2Field("出发地",src),m2Field("到达地",dst),m2Field("步行分钟",minutes),label,msg,buttons);
      (a && b ? minutes : src).focus();
    }
    if (network.length) {
      const pane = make("div","route-web");
      const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
      svg.setAttribute("viewBox","0 0 100 100");
      svg.setAttribute("preserveAspectRatio","none");
      svg.setAttribute("aria-hidden","true");
      pane.append(svg);
      const slice = network.slice(v.page*pageSize, (v.page+1)*pageSize);
      const points = [];
      slice.forEach((n,i) => {
        const right = i % 2;
        const count = Math.ceil((slice.length - right) / 2);
        const y = count === 1 ? 50 : 10 + 80 * Math.floor(i/2)/(count-1);
        const x = 50 + (right ? 1 : -1) * (34 - 11 * Math.pow((y-50)/40,2));
        const route = lookup(n);
        const kind = !route ? "gap" : route.path.length > 2 ? "via" : "known";
        const path = document.createElementNS(svg.namespaceURI,"line");
        for (const [key,val] of Object.entries({x1:50,y1:50,x2:x,y2:y})) path.setAttribute(key,String(val));
        path.setAttribute("class",kind + (n === target ? " focus" : ""));
        svg.append(path);
        points.push([x,y]);
        const button = makeButton("route-node " + kind,"",() => choose(origin,n));
        button.style.left = x+"%"; button.style.top = y+"%";
        const time = route ? (kind==="via" ? "约 " : "") + route.minutes + " 分钟" : "未连通";
        button.append(make("span","",n),make("b","",time));
        button.title = route ? route.path.join(" → ") + " · " + time : n + " · 还缺一条连通路线";
        button.setAttribute("aria-pressed",String(n===target));
        pane.append(button);
      });
      if (points.length > 2) {
        points.sort(([x,y],[a,b]) => Math.atan2(y-50,x-50)-Math.atan2(b-50,a-50));
        for (const r of [.42,.76,1]) {
          const ring = document.createElementNS(svg.namespaceURI,"polygon");
          ring.setAttribute("points",points.map(([x,y])=>[50+(x-50)*r,50+(y-50)*r].join(",")).join(" "));
          svg.prepend(ring);
        }
      }
      const hub = make("div","route-hub");
      hub.append(make("small","","出发地"),make("strong","",origin));
      hub.title = origin;
      pane.append(hub);
      box.append(pane);
      const nav = make("div","route-buttons");
      nav.append(make("span","route-note","实线 已录入　虚线 经由估算　灰色 缺路线"));
      if (others.length > shown.length || v.rooms) {
        nav.append(makeButton("btn btn-outline btn-compact", v.rooms ? "合并同楼" : "展开同楼", () => {
          v.rooms = !v.rooms; v.page = 0; renderM2Travel();
        }));
      }
      if (pages>1) {
        for (const [text,delta] of [["上一页",-1],["下一页",1]]) {
          const page = makeButton("btn btn-outline btn-compact",text,()=>{v.page+=delta; renderM2Travel();});
          page.disabled = v.page+delta < 0 || v.page+delta >= pages;
          if (delta===1) nav.append(make("span","", (v.page+1)+" / "+pages));
          nav.append(page);
        }
      }
      box.append(nav);
    }
    box.append(make("p","route-note","点选节点查看路线，⇄ 切换方向。新地点只需连接一个已有地点。优先使用已录时间，缺失时按已知路径合计，实际可能有更近的路。图中距离不代表地理位置。"));
    if (!rows.length) editor("",origin);
  }

  function renderM2Locks() {
    const container = $("planner-m2-locks");
    if (!container) return;
    container.replaceChildren();
    if (!draft.m2.locked_blocks.length) {
      container.append(make("p", "planner-no-missing", "暂无锁定工作块；固定事件与保留的个人计划自动不可移动。"));
      return;
    }
    const catalog = m2CurrentCatalog();
    draft.m2.locked_blocks.forEach((item, index) => {
      const row = make("div", "planner-m2-row planner-m2-lock-row");
      const taskOptions = catalog.length ? catalog.map((t) => [t.task_id, t.title || t.task_id]) : [["", "（暂无可选任务）"]];
      const task = m2Select(taskOptions, item.task_id); task.setAttribute("aria-label", "锁定任务"); bindM2Field(task, "locked_blocks", index, "task_id", "string");
      const date = m2Input("date", item.date); date.setAttribute("aria-label", "锁定日期"); bindM2Field(date, "locked_blocks", index, "date", "string");
      const start = m2Input("time", item.start); start.setAttribute("aria-label", "锁定开始"); bindM2Field(start, "locked_blocks", index, "start", "string");
      const end = m2Input("time", item.end); end.setAttribute("aria-label", "锁定结束"); bindM2Field(end, "locked_blocks", index, "end", "string");
      const remove = makeButton("planner-remove-window", "删除", () => {
        draft.m2.locked_blocks.splice(index, 1); saveDraft(); renderM2Locks(); schedulePreview(0);
      });
      remove.setAttribute("aria-label", "删除锁定工作块");
      row.append(m2Field("任务", task), m2Field("日期", date), m2Field("开始", start), m2Field("结束", end), remove);
      container.append(row);
    });
  }

  // One draft for both the task cards and the planner. Defaults are computed
  // when submitting a preview, never materialized as edits to every task.
  const HOME_LOCATION = "西山一号学生宿舍";
  let openPlaces = new Map();
  function locationNames() {
    const m = draft.m2;
    const names = new Set([HOME_LOCATION]);
    const add = value => { if (typeof value === "string" && value.trim()) names.add(value.trim()); };
    for (const edge of m.travel_times) { add(edge.from); add(edge.to); }
    for (const t of [...m.weekly_classes, ...m.timetable_exceptions, ...Object.values(m.task_rules)]) add(t?.location);
    for (const name of openPlaces.values()) add(name);
    return [...names].sort((a,b) => a.localeCompare(b,"zh-CN"));
  }

  function fallbackPlace(id, source) {
    return (source && draft.m2.task_rules[source]?.location?.trim()) ||
      openPlaces.get(id) || openPlaces.get(source) || HOME_LOCATION;
  }

  function locationRules() {
    const rules = JSON.parse(JSON.stringify(draft.m2.task_rules));
    const include = (id, source) => {
      if (!id || rules[id]?.location?.trim()) return;
      rules[id] = { ...rules[id], location: fallbackPlace(id,source) };
    };
    for (const id of openPlaces.keys()) include(id);
    for (const list of [context?.included_tasks, context?.events, context?.coverage?.missing, context?.coverage?.protected_plans]) {
      for (const item of list || []) include(item.task_id,item.source_task_id);
    }
    return rules;
  }

  function fillPlace(node,names) {
    const id = node.dataset.placeTask;
    const selected = draft.m2.task_rules[id]?.location?.trim() || "";
    const fallback = fallbackPlace(id,node.dataset.placeSource);
    const options = [new Option("默认 · " + fallback,"")];
    for (const name of names) {
      if (name !== fallback || selected === name || node.dataset.placeSource) options.push(new Option(name,name));
    }
    if (selected && !names.includes(selected)) options.push(new Option(selected,selected));
    node.replaceChildren(...options);
    node.value = selected;
    node.title = "任务排程 · " + (selected || fallback) + "（保存在本浏览器）";
  }

  function refreshPlaces() {
    const names = locationNames();
    for (const node of document.querySelectorAll("select[data-place-task]")) fillPlace(node,names);
  }

  function placeSelect(id,title,source,notify) {
    const node = make("select","task-place-select");
    node.dataset.placeTask = id;
    if (source) node.dataset.placeSource = source;
    node.setAttribute("aria-label","任务地点 · " + title);
    fillPlace(node,locationNames());
    node.onchange = () => {
      const value = node.value;
      syncDraftFromStorage();
      const rules = draft.m2.task_rules;
      const before = rules[id];
      const next = {...before};
      if (value) next.location = value;
      else delete next.location;
      if (Object.keys(next).length) rules[id] = next;
      else delete rules[id];
      const status = saveDraft();
      if (status === "error") {
        if (before) rules[id] = before;
        else delete rules[id];
      }
      refreshPlaces();
      if (status === "error" || status === "conflict" || status === "memory") {
        const message = status === "conflict" ? "地点未保存，请在任务排程顶部处理草稿冲突" :
          status === "memory" ? "本地存储不可用，地点仅在当前页面有效" : "保存地点失败，已保留原选择";
        if (notify) notify(message,{error:true});
        else setStatus(message,true);
        return;
      }
      window.dispatchEvent(new Event("planner-place-change"));
      if (notify) notify("沙盘地点已更新为 " + (value || fallbackPlace(id,source)));
      if (dialogOpen() && draft.mode === "real") schedulePreview(120);
      else window.PlannerActions?.invalidate();
    };
    return node;
  }

  window.PlannerLocations = {
    select: placeSelect,
    location(id) {
      return draft.m2.task_rules[id]?.location?.trim() || fallbackPlace(id);
    },
    setTasks(tasks) {
      const key = JSON.stringify(tasks.map(t => [t.id,t.user_status,t.updated_at,t.review_confirmed,t.snoozed_until,t.deadline?.at,t.event_start?.at]));
      const changed = lastTasksKey !== null && key !== lastTasksKey;
      lastTasksKey = key;
      if (changed && dialogOpen() && draft.mode === "real") {
        queueMicrotask(() => { if (dialogOpen() && draft.mode === "real") recompareFresh({ background:true }); });
      }
      openPlaces = new Map();
      for (const task of tasks) {
        if (task.user_status !== "open") continue;
        const segment = task.plan?.segments?.find(s => !s.result && s.location?.trim());
        openPlaces.set(task.id,segment?.location?.trim() || "");
      }
    },
  };
  window.dispatchEvent?.(new Event("planner-locations-ready"));

  function updateTaskRule(taskId, field, rawValue, kind) {
    const rules = draft.m2.task_rules;
    if (!rules[taskId]) rules[taskId] = {};
    const rule = rules[taskId];
    if (kind === "bool-select") {
      if (rawValue === "") delete rule[field];
      else rule[field] = rawValue === "true";
    } else if (kind === "int") {
      if (rawValue === "") delete rule[field];
      else {
        const n = Number(rawValue);
        if (Number.isInteger(n) && n >= 0) rule[field] = n;
      }
    } else if (kind === "list") {
      const values = rawValue.split(/[,，]/).map((text) => text.trim()).filter(Boolean);
      if (values.length) rule[field] = values;
      else delete rule[field];
    } else if (kind === "location") {
      const text = rawValue.trim();
      if (text) rule[field] = text; else delete rule[field];
    }
    if (Object.keys(rule).length === 0) delete rules[taskId];
    saveDraft();
    schedulePreview(420);
  }

  function renderM2TaskRows(data, force) {
    if (draft.mode !== "real" || !backendSupportsM2()) return;
    const container = $("planner-m2-task-rules");
    if (!container) return;
    const catalog = m2CatalogFromData(data);
    m2Catalog = catalog;
    const signature = catalog.map((task) => `${task.task_id}|${task.title || ""}`).join("##");
    if (!force && signature === m2TaskSignature && container.childElementCount > 0) return;
    m2TaskSignature = signature;
    container.replaceChildren();
    if (!catalog.length) {
      container.append(make("p", "planner-no-missing", "当前没有可补录的必做事项。"));
      return;
    }
    for (const task of catalog) {
      const rule = draft.m2.task_rules[task.task_id] || {};
      const details = document.createElement("details");
      details.className = "planner-m2-task-row";
      const summary = document.createElement("summary");
      summary.textContent = `${task.title || task.task_id}${task.virtual ? " · 虚拟重复" : ""} · ${task.task_id}`;
      details.append(summary);
      const grid = make("div", "planner-m2-task-fields");
      const est = m2Number(rule.estimated_minutes, task.estimated_minutes !== undefined && task.estimated_minutes !== null ? "当前 " + task.estimated_minutes : "总估时，如 60", 0, 10080);
      est.setAttribute("aria-label", "总估时（分钟）");
      est.addEventListener("input", () => updateTaskRule(task.task_id, "estimated_minutes", est.value, "int"));
      const min = m2Number(rule.min_chunk_minutes, "最短段", 1, 1440); min.setAttribute("aria-label", "最短段分钟");
      min.addEventListener("input", () => updateTaskRule(task.task_id, "min_chunk_minutes", min.value, "int"));
      const max = m2Number(rule.max_chunk_minutes, "最长段", 1, 1440); max.setAttribute("aria-label", "最长段分钟");
      max.addEventListener("input", () => updateTaskRule(task.task_id, "max_chunk_minutes", max.value, "int"));
      const count = m2Number(rule.max_chunks, "最多段数", 1, 24); count.setAttribute("aria-label", "最多段数");
      count.addEventListener("input", () => updateTaskRule(task.task_id, "max_chunks", count.value, "int"));
      const split = m2Select([["", "继承"], ["true", "可拆"], ["false", "不可拆"]], rule.splittable === undefined ? "" : String(rule.splittable)); split.setAttribute("aria-label", "是否可拆");
      split.addEventListener("change", () => updateTaskRule(task.task_id, "splittable", split.value, "bool-select"));
      const dep = m2Input("text", (rule.depends_on || []).join(", "), "前置任务 id（逗号）"); dep.setAttribute("aria-label", "前置依赖");
      dep.addEventListener("input", () => updateTaskRule(task.task_id, "depends_on", dep.value, "list"));
      const loc = placeSelect(task.task_id,task.title || task.task_id,task.source_task_id);
      const res = m2Input("text", (rule.resources || []).join(", "), "资源 id（逗号）"); res.setAttribute("aria-label", "任务资源");
      res.addEventListener("input", () => updateTaskRule(task.task_id, "resources", res.value, "list"));
      grid.append(m2Field("总估时", est), m2Field("最短段", min), m2Field("最长段", max), m2Field("最多段", count), m2Field("可拆", split), m2Field("依赖", dep), m2Field("地点", loc), m2Field("资源", res));
      details.append(grid);
      container.append(details);
    }
  }

  function renderM2IcsPanel(data) {
    if (!backendSupportsM2()) return;
    const status = $("planner-m2-ics-status");
    const result = $("planner-m2-ics-result");
    const toggle = $("planner-m2-ics-toggle");
    if (!status || !result) return;
    const m = draft.m2;
    const ics = data && data.m2 && data.m2.ics ? data.m2.ics : null;
    status.replaceChildren();
    if (!m.ics_text) {
      status.append(make("span", "", "尚未选择本地 ICS 文件。支持常见单次日程与 DAILY/WEEKLY 子集；不支持项会进入待核对。"));
    } else {
      status.append(make("strong", "", m.ics_include ? "已加入本次临时课表 · " : "仅预览，尚未加入 · "));
      status.append(make("span", "", "只在当前浏览器内存与草稿中，不写回正式库。"));
    }
    if (toggle) {
      toggle.disabled = !m.ics_text;
      toggle.textContent = m.ics_include ? "暂不纳入 ICS" : "加入本次临时课表";
    }
    result.replaceChildren();
    if (!ics) return;
    const counts = ics.counts || {};
    result.append(make("p", "planner-source__meta", `解析 ${counts.vevents || 0} 个 VEVENT，七天窗口内 ${counts.occurrences_in_window || 0} 条，去重 ${ics.duplicates_removed || 0}，取消 ${ics.cancelled_occurrences || 0}，待核对 ${counts.unsupported || 0}。`));
    const events = Array.isArray(ics.events) ? ics.events : [];
    if (events.length) {
      const list = make("ul", "planner-m2-ics-events");
      for (const event of events) {
        list.append(make("li", "", `${displayDeadline(event.start)}–${isoClock(event.end)} ${event.title}${event.location ? " · " + event.location : ""}`));
      }
      result.append(list);
    }
    const unsupported = Array.isArray(ics.unsupported) ? ics.unsupported : [];
    if (unsupported.length) {
      const list = make("ul", "planner-m2-ics-unsupported");
      for (const item of unsupported.slice(0, 6)) {
        list.append(make("li", "", `待核对：${item.title || item.uid || "未命名"} · ${item.message || item.reason}`));
      }
      result.append(list);
    }
  }

  function renderM2Editor(force) {
    if (draft.mode !== "real") return;
    if (!backendSupportsM2()) {
      const existing = $("planner-m2-editor");
      if (existing) existing.hidden = true;
      return;
    }
    ensureM2Editor();
    if (!m2EditorReady) return;
    const kicker = document.querySelector(".planner-head .kicker");
    if (kicker) kicker.textContent = "未来七天";
    const editor = $("planner-m2-editor");
    if (editor) editor.hidden = false;
    if (force) {
      const term = $("planner-m2-term"); if (term) term.value = draft.m2.term_start || "";
      const exam = $("planner-m2-exam"); if (exam) exam.value = draft.m2.exam_weeks.join(", ");
      renderM2Rules();
      renderM2Resources();
      renderM2ResourceWindows();
      renderM2Travel();
      renderM2Exceptions();
      renderM2Locks();
    }
    const source = currentResult && currentResult.mode === "real" ? currentResult : context;
    renderM2TaskRows(source, Boolean(force));
    renderM2IcsPanel(currentResult && currentResult.mode === "real" ? currentResult : null);
    renderM2PdfPanel();
  }

  function markRecomputing(message) {
    if ($("av-progress")) $("av-progress").textContent=message;
    if ($("course-week") && draft.mode==="real") {
      const status=$("course-week").querySelector(".course-head span");
      if(status)status.textContent=message;
    }
    shell.dataset.recomputing = "true";
    byId("planner-verdict").dataset.tone = "muted";
    byId("planner-verdict-headline").textContent = message;
    byId("planner-verdict-reason").textContent = "";
    byId("planner-repair").hidden = true;
    byId("planner-quick-actions").replaceChildren();
    byId("planner-generated").textContent = "";
    if ($("planner-week-risk")) $("planner-week-risk").hidden = true;
  }

  function renderWeekRisk(data) {
    let box = $("planner-week-risk");
    if (!box) {
      box = make("section","week-risk");
      box.id = "planner-week-risk";
      byId("planner-repair").after(box);
    }
    box.replaceChildren();
    box.hidden = !data.today || (data.today.status === "free" && !data.week_risks?.length
      && !data.conflicts?.length && !data.preparation?.some(r => r.left > 0) && !coverageSummary(data).included
      && !coverageSummary(data).pending && !coverageSummary(data).unknown);
    if (box.hidden) return;
    const explanation = data.explanation || {};
    const risks = data.week_risks || [];
    const ok = data.status === "feasible" && data.data_complete;
    box.dataset.ok = String(ok);
    const heading = ok ? "当前方案可行" : risks.length ? "有排程风险" :
      data.status === "infeasible" ? "整周有冲突" : "需要核对";
    box.append(make("strong","","未来七天 · " + heading));
    if (risks.length) {
      const extra = make("details","");
      extra.append(make("summary","", "再看 " + (risks.length - 2) + " 项"));
      risks.forEach((r,i) => {
        const row = make("p","","");
        row.append(make("b","",r.date.slice(5).replace("-","/")+"　"+r.title),make("span","",r.detail));
        (i < 2 ? box : extra).append(row);
      });
      if (risks.length > 2) box.append(extra);
    } else if (!ok) {
      box.append(make("p","",data.conflicts?.[0]?.message || explanation.reason ||
        "暂时无法定位到具体日期，请查看方案分析。"));
    }
    const prep = data.preparation?.find(r => r.left > 0);
    const minutes = prep?.parts?.filter(p=>p.at.slice(0,10)===realDate()).reduce((a,p)=>a+p.minutes,0);
    if (minutes) box.append(make("p","","可选的提前准备 · " + prep.title + "，今天建议 " + minutes + " 分钟"));
    const early = (data.proposal?.blocks || []).filter(b =>
      b.start?.slice(0,10) === realDate() && !data.today.blocks?.some(t=>t.task_id === b.task_id));
    if (early.length) box.append(make("p","","整周方案另建议今天提前做：" +
      [...new Set(early.map(b=>b.title))].join("、") + "。采用前请核对时间。"));
  }

  function renderResult(data) {
    delete shell.dataset.recomputing;
    byId("av-progress").textContent="";
    currentResult = data;
    if (data.mode === "sample" && data.scenario) sampleMeta = data.scenario;
    const explanation = data.today || data.explanation || {};
    renderWeekRisk(data);
    const verdict = $("planner-verdict");
    verdict.dataset.tone = explanation.tone || "muted";
    byId("planner-verdict-headline").textContent = explanation.headline || "已完成只读试算";
    byId("planner-verdict-reason").textContent = explanation.reason || "";
    const repair = $("planner-repair");
    repair.hidden = !explanation.repair_note;
    repair.textContent = explanation.repair_note || "";
    byId("planner-generated").textContent = "";
    setStatus("正在预览，确认后才会保存。", false);
    renderStrip();
    renderSampleTabs();
    renderTimeline(data);
    const heading = document.querySelector(".planner-timeline-panel h3");
    if (heading) heading.textContent = data.today ? "未来七天 · 方案对比" : "双时间轴";
    renderWhy(data);
    renderSources(data);
    if (data.today) {
      const quick = byId("planner-quick-actions");
      quick.replaceChildren();
      const later = data.today.suggestion?.at;
      if (later) {
        quick.append(makeButton("btn btn-primary btn-compact", "延后到 " + later + " 结束", () => setStopClock(later,0)));
      }
      if (data.today.blocks?.length) {
        const schedule = make("details","today-only-plan");
        schedule.append(make("summary","","查看今日必做安排"));
        for (const b of data.today.blocks) schedule.append(make("p","",isoClock(b.start)+"–"+isoClock(b.end)+"　"+b.title));
        quick.append(schedule);
      }
      byId("planner-see-analysis").textContent = "查看七天方案分析";
      setStatus("",false);
    } else renderQuickActions(data);
    const prep = !data.today && data.preparation?.find(r => r.left > 0);
    if (prep) {
      repair.hidden = true;
      const today = prep.parts.filter(p => p.at.slice(0,10) === realDate());
      const minutes = today.reduce((s,p)=>s+p.minutes,0);
      verdict.dataset.tone = prep.fingerprint ? "ok" : "muted";
      byId("planner-verdict-headline").textContent = minutes
        ? "今天建议准备 " + minutes + " 分钟" : "今天没有可安排的准备时段";
      byId("planner-verdict-reason").textContent = prep.title + (minutes
        ? " · " + isoClock(today[0].at) + " 开始" : " · 可调整空闲时间再试算");
      const first = effectiveAvailability().filter(w => w[0] === realDate()).map(w => w[1]).sort()[0];
      const next = (Math.floor(parseClock(isoClock(data.now))/15)+1)*15;
      const start = prep.start.slice(0,10) <= realDate() && next < 1440
        ? clockText(Math.max(next,prep.start.slice(0,10)===realDate() ? parseClock(prep.start.slice(11,16)) : 0)) : "";
      if (first && start && start < first && start >= isoClock(data.now)) {
          byId("planner-quick-actions").append(makeButton("btn btn-outline btn-compact", "今天从 " + start + " 开始试排", () => {
            draft.availability = effectiveAvailability();
            draft.availability.find(w => w[0] === realDate() && w[1] === first)[1] = start;
            markAvailabilityFilled();
            saveDraft(); renderWindows(); updateTimeControls(); schedulePreview(0);
        }));
      }
    }
    if (data.mode === "real" && data.coverage?.unknown) {
      byId("planner-edit-time").textContent = "调整可用时间 · " + data.coverage.unknown + " 项待补";
    } else byId("planner-edit-time").textContent = "调整可用时间";
    renderCandidatePanel(data);
    renderMissingControls(data, false);
    if (data.mode === "real") {
      renderWeekAvailability();
      renderCourseWeek(data);
      renderTaskSummaries(data);
      renderM2TaskRows(data, false);
      renderM2IcsPanel(data);
      renderM2PdfPanel();
      const setup = $("planner-setup");
      if (setup && data.coverage && data.coverage.unknown > 0 && !setup.dataset.autoOpened) {
        setup.open = true;
        setup.dataset.autoOpened = "1";
      }
    }
    if (!stickyBanner) renderBanner();
  }

  function errorMessageFromPayload(data, fallback) {
    if (!data) return fallback;
    if (Array.isArray(data.errors) && data.errors.length) {
      return data.errors.slice(0, 2).map((item) => item.message || item.field).join("；");
    }
    return data.error || fallback;
  }

  function handlePreviewFailure(response, data) {
    markRecomputing("当前没有有效试算");
    if (response.status === 409 && data && data.status === "stale_context") {
      setStaleBanner();
      setStatus("有新通知或任务变化；旧方案和草稿没有重置。请点「重新比较」。", false);
      return;
    }
    const message = errorMessageFromPayload(data, `预览请求失败（HTTP ${response.status}）`);
    setStickyBanner({ kind: "error", message: "这次预览没有完成：" + message + "。已保留草稿。", buttonText:"重新比较", onClick:recompareFresh });
    setStatus("预览失败：" + message, true);
  }

  function localDateTimeIso(dateText, timeText) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateText || "") || parseClock(timeText) === null) return null;
    return `${dateText}T${timeText}:00+08:00`;
  }

  function buildM2Payload() {
    if (!backendSupportsM2()) return {};
    const m = draft.m2;
    const resolvedRules = locationRules();
    const locks = [];
    for (const item of m.locked_blocks) {
      const start = localDateTimeIso(item.date, item.start);
      const end = localDateTimeIso(item.date, item.end);
      if (item.task_id && start && end) locks.push({ task_id: item.task_id, start, end });
    }
    const payload = {
      compare_candidates: true,
      stress: true,
      exam_weeks: m.exam_weeks.slice(),
      weekly_classes: m.weekly_classes.map((rule) => ({
        id: rule.id, title: rule.title, weekday: rule.weekday, start: rule.start, end: rule.end,
        weeks: rule.weeks, skip_exam_weeks: Boolean(rule.skip_exam_weeks),
        location: rule.location || "", resources: Array.isArray(rule.resources) ? rule.resources.slice() : [],
        ...(Array.isArray(rule.week_list) && rule.week_list.length
          ? { week_list: rule.week_list.slice() } : {}),
      })),
      timetable_exceptions: m.timetable_exceptions.map((item) => ({
        kind: item.kind, date: item.date, rule_id: item.rule_id, title: item.title,
        start: item.start, end: item.end, location: item.location,
      })),
      resources: m.resources.map((resource) => ({ id: resource.id, name: resource.name, kind: resource.kind })),
      resource_windows: m.resource_windows.map((item) => ({
        resource_id: item.resource_id, date: item.date, start: item.start, end: item.end,
      })),
      travel_times: previewTravel({ ...m, task_rules: resolvedRules }),
      task_rules: resolvedRules,
      locked_blocks: locks,
    };
    if (m.term_start) payload.term_start = m.term_start;
    if (m.ics_text) {
      payload.ics_text = m.ics_text;
      payload.ics_include = Boolean(m.ics_include);
    }
    return payload;
  }

  async function triggerPreview(retry = true) {
    if (!enabled) return;
    if (refreshing && draft.mode === "real") return;
    window.PlannerActions?.invalidate();
    if (draft.mode === "real" && !context) {
      setStatus("正在读取任务…", false);
      return;
    }
    const seq = ++previewSeq;
    if (previewController) previewController.abort();
    previewController = typeof AbortController === "function" ? new AbortController() : null;
    let payload;
    if (draft.mode === "sample") {
      payload = {
        mode: "sample",
        scenario: draft.scenario,
        strategy: "earliest_finish",
        request_id: "planner-" + seq,
        stop: draft.stop,
        compare_candidates: backendSupportsM2(),
        stress: backendSupportsM2(),
      };
    } else {
      const availability = effectiveAvailability();
      if (!availabilityIsComplete(availability)) {
        markRecomputing("请先补齐可用时段");
        setStatus("临时可用时段还没填完整，补齐后再试算。", true);
        return;
      }
      payload = {
        mode: "real",
        strategy: "earliest_finish",
        input_revision: context.input_revision,
        request_id: "planner-" + seq,
        days: 7,
        prep_weeks: draft.weeks,
        changes: [{ op: "stop_work", date: realDate(), at: draft.stop }],
        availability,
        durations: draft.durations,
        ...buildM2Payload(),
      };
    }
    markRecomputing("正在试算…");
    setStatus("正在只读试算…", false);
    try {
      const submitted = JSON.stringify(payload);
      const response = await fetch("/api/planner/preview", {
        method: "POST",
        cache: "no-store",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: submitted,
        signal: previewController ? previewController.signal : undefined,
      });
      let data = null;
      try {
        data = await response.json();
      } catch (_) {
        data = null;
      }
      if (seq !== previewSeq) return;
      if (!response.ok) {
        if (retry && payload.mode === "real" && response.status === 409 && data?.status === "stale_context") {
          return recompareFresh({retry:false, background:true});
        }
        handlePreviewFailure(response, data);
        return;
      }
      if (!data || !data.ok) {
        handlePreviewFailure(response, data);
        return;
      }
      if (stickyBanner && stickyBanner.kind === "error") {
        stickyBanner = null;
      }
      renderResult(data);
      if (!pendingContext) window.PlannerActions?.render(data, JSON.parse(submitted));
    } catch (error) {
      if (error && error.name === "AbortError") return;
      if (seq !== previewSeq) return;
      markRecomputing("当前没有有效试算");
      const message = error && error.message ? error.message : "网络请求失败";
      setStickyBanner({ kind: "error", message: "这次预览没有完成：" + message + "。已保留草稿。", buttonText:"重新比较", onClick:recompareFresh });
      setStatus("预览失败：" + message, true);
    }
  }

  async function recompareFresh({ retry = true, background = false, snapshot = null } = {}) {
    if (!enabled) return;
    const ticket = ++contextLoadSeq;
    ++previewSeq;
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = null;
    previewController?.abort();
    window.PlannerActions?.invalidate();
    refreshing = true;
    currentResult = null;
    pendingContext = null;
    stickyBanner = null;
    renderBanner();
    markRecomputing("正在更新任务…");
    setStatus("正在重新读取最新快照…", false);
    try {
      const data = snapshot || await fetchContext();
      if (ticket !== contextLoadSeq) return;
      context = data;
      updateEntry(data);
      if (!dialogOpen() || draft.mode !== "real") return;
      missingSignature = "";
      syncModeUI();
      if (!background) renderSetup(true);
      else renderMissingControls(data,false);
      refreshing = false;
      await triggerPreview(retry);
    } catch (error) {
      if (ticket !== contextLoadSeq || draft.mode !== "real") return;
      markRecomputing("暂时无法读取最新任务");
      setStatus("任务更新失败，草稿已保留。", true);
      setStickyBanner({kind:"error", message:"重新读取失败：" + error.message, buttonText:"重新比较", onClick:recompareFresh});
    } finally {
      if (ticket === contextLoadSeq) refreshing = false;
    }
  }

  async function refreshContextInBackground() {
    if (!enabled) return;
    if (backgroundInFlight || refreshing || !context) return;
    const ticket = contextLoadSeq;
    backgroundInFlight = true;
    try {
      const data = await fetchContext();
      if (ticket !== contextLoadSeq) return;
      updateEntry(data);
      if (data.input_revision !== context.input_revision && dialogOpen() && draft.mode === "real") {
        await recompareFresh({background:true, snapshot:data});
      } else {
        context = data;
      }
    } catch (_) {
      // A failed background poll does not clear a working draft.
    } finally {
      backgroundInFlight = false;
    }
  }

  async function openPlanner(mode) {
    if (!enabled) return;
    const dialog = $("planner-dialog");
    if (!dialog) return;
    if (!dialog.hidden && draft.mode === mode) return;
    // An unmodified tab rebases onto the stored draft before it opens or
    // changes anything; a modified tab keeps its edits and surfaces conflicts.
    syncDraftFromStorage();
    if (mode === "sample" || mode === "real") draft.mode = mode;
    showPage("home");
    saveDraft();
    window.dispatchEvent(new Event("notice-open-planner"));
    stickyBanner = pendingContext ? stickyBanner : null;
    syncModeUI();
    if (draft.mode === "sample") {
      triggerPreview();
      return;
    }
    await recompareFresh();
  }

  function leavePlanner() {
    refreshPlaces();
    syncDraftFromStorage();
    saveDraft();
  }

  function resetCurrentMode() {
    if (draft.mode === "real" && !window.confirm("将清空本机的可用时段、估时、课表与资源草稿，已保存的计划和进度保留。继续吗？")) return;
    if (draft.mode === "sample") {
      draft.scenario = "base";
      draft.stop = DEFAULT_STOP;
    } else {
      draft.stop = DEFAULT_STOP;
      draft.stopDate = null;
        draft.weeks = 1;
        draft.availability = null;
        draft.availability_filled_until = "";
        draft.durations = {};
      draft.m2 = normalizeM2(null);
      refreshPlaces();
      m2TaskSignature = "";
      m2Catalog = [];
      missingSignature = "";
    }
    saveDraft();
    syncModeUI();
    if (draft.mode === "real") renderSetup(true);
    setStatus("已恢复当前模式的默认草稿。", false);
    schedulePreview(0);
  }

  function bindEvents() {
    byId("run-weeks").addEventListener("change", event => {
      draft.weeks = Number(event.target.value);
      saveDraft(); schedulePreview(0);
    });
    byId("planner-pages").addEventListener("click", event => {
      const tab = event.target.closest("[data-tab]");
      if (tab) showPage(tab.dataset.tab);
    });
    byId("planner-edit-time").addEventListener("click", () => showPage("time"));
    byId("planner-see-analysis").addEventListener("click", () => showPage("analysis"));
    for (const id of ["open-planner", "planner-entry-open"]) {
      const node = $(id);
      if (node) node.addEventListener("click", () => openPlanner("real"));
    }
    const entrySample = $("planner-entry-sample");
    if (entrySample) entrySample.addEventListener("click", () => openPlanner("sample"));
    window.addEventListener("notice-leave-planner", leavePlanner);
    byId("planner-mode-real").addEventListener("click", () => {
      if (draft.mode === "real") return;
      draft.mode = "real";
      showPage("home");
      saveDraft();
      stickyBanner = null;
      syncModeUI();
      recompareFresh();
    });
    byId("planner-mode-sample").addEventListener("click", () => {
      if (draft.mode === "sample") return;
      draft.mode = "sample";
      showPage("home");
      saveDraft();
      stickyBanner = null;
      syncModeUI();
      triggerPreview();
    });
    byId("planner-extend-tonight").addEventListener("click", () => {
      const rows = effectiveAvailability(), last = lastWindow(rows);
      if (draft.mode !== "real" || !last || last[2] >= draft.stop) return;
        last[2] = draft.stop;
        draft.availability = rows;
        markAvailabilityFilled();
        saveDraft(); renderWindows(); updateTimeControls(); schedulePreview(0);
    });
    byId("planner-stop-range").addEventListener("keydown", event => {
      const direction = { ArrowLeft:-1, ArrowDown:-1, ArrowRight:1, ArrowUp:1 }[event.key];
      if (!direction || draft.mode !== "real") return;
      event.preventDefault();
      setStopClock(clockText(nextStopMinute(Number(event.target.value), direction, sliderBounds)),110);
    });
    byId("planner-stop-range").addEventListener("input", (event) => {
      const value = Number(event.target.value);
      if (Number.isFinite(value)) setStopClock(clockText(value), 110);
    });
    byId("planner-stop-time").addEventListener("input", (event) => {
      if (parseClock(event.target.value) === null) return;
      draft.stop = event.target.value;
      saveDraft();
      byId("planner-stop-display").textContent = draft.stop;
      byId("planner-stop-range").value = String(parseClock(draft.stop));
      byId("planner-stop-range").setAttribute("aria-valuetext", draft.stop);
      showStopGap();
      schedulePreview(220);
    });
    byId("planner-stop-time").addEventListener("change", (event) => {
      if (parseClock(event.target.value) === null) return;
      setStopClock(event.target.value, 0);
    });
    byId("planner-stop-date").addEventListener("change", (event) => {
      if (draft.mode === "sample") return;
      // Kept as a harmless no-op for browsers that dispatch change on a
      // disabled date input: the solver service only accepts tonight's date.
      if (event.target.value !== realDate()) updateTimeControls();
    });
    const windows = byId("planner-windows");
    byId("av-default").onclick=()=>commitDay(standardDay());
    byId("av-rest").onclick=()=>{
      if(daySpans(dayBefore(editDay)).some(([a,b])=>a>b && b!=="00:00") &&
        !window.confirm("全天休息会将前一天跨夜的时段截到午夜，继续吗？"))return;
      commitDay([]);
    };
    byId("av-lunch").onclick=()=>commitDay(reserveLunch(daySpans(editDay)));
    windows.addEventListener("change", syncWindowsFromControls);
    byId("planner-add-window").addEventListener("click", addWindow);
    byId("planner-reset-windows").addEventListener("click", resetWindows);
    const missing = byId("planner-missing");
    missing.addEventListener("input", (event) => {
      const input = event.target;
      if (!input || !input.dataset || !input.dataset.taskId) return;
      const taskId = input.dataset.taskId;
      if (input.value === "") {
        delete draft.durations[taskId];
      } else {
        const value = Number(input.value);
        if (!Number.isInteger(value) || value < 1 || value > 1440) {
          input.closest(".planner-missing-item").querySelector("p").textContent="请输入 1–1440 的整数，仍按上次有效值试算。";
          return;
        }
        draft.durations[taskId] = value;
      }
      input.closest(".planner-missing-item").querySelector("p").textContent="正在重新计算占用…";
      saveDraft();
      schedulePreview(380);
    });
    byId("planner-reset").addEventListener("click", resetCurrentMode);
    const evidence = $("planner-evidence");
    if (evidence) {
      evidence.addEventListener("toggle", () => {
        if (evidence.open) evidence.dataset.autoOpened = "1";
      });
    }
    window.addEventListener("focus", refreshIfVisible);
    window.addEventListener("storage", (event) => {
      if (!enabled || (event.key !== null && event.key !== STORE_KEY)) return;
      syncDraftFromStorage();
    });
    document.addEventListener("visibilitychange", refreshIfVisible);
  }

  function refreshIfVisible() {
    if (!enabled || document.hidden) return;
    syncDraftFromStorage();
    refreshContextInBackground();
  }

  // Insert the top-bar trigger only when planner.js actually loads.  The
  // still-running old server (until a controlled restart) does not serve the
  // new asset allow-list, so a static dead button must never appear there.
  function ensureTopOpenButton() {
    if ($("open-planner")) return;
    const right = document.querySelector(".topbar__right");
    if (!right) return;
    const button = makeButton("btn btn-outline btn-compact", "任务排程", () => openPlanner("real"));
    button.id = "open-planner";
    button.title = "试走未来七天，确认后可保存个人计划";
    const settings = $("open-settings");
    if (settings && settings.parentNode === right) right.insertBefore(button, settings);
    else right.append(button);
  }

  function init() {
    if (!$("planner-dialog") || !$("planner-entry")) return;
    ensureTopOpenButton();
    window.addEventListener("notice-planner-visibility", syncVisibility);
    syncVisibility();
  }

  function syncVisibility() {
    const visible = $("open-planner")?.hidden === false;
    if (enabled === visible) return;
    enabled = visible;
    if (!enabled) {
      // Late context or preview responses must not revive the hidden planner.
      ++contextLoadSeq;
      ++previewSeq;
      clearInterval(refreshInterval);
      clearTimeout(previewTimer);
      previewTimer = null;
      previewController?.abort();
      refreshing = false;
      context = pendingContext = currentResult = null;
      window.PlannerActions?.invalidate();
      $("planner-entry").hidden = true;
      return;
    }
    if (!bound) {
      bindEvents();
      bound = true;
    }
    syncDraftFromStorage();
    syncModeUI();
    updateTimeControls();
    refreshInterval = setInterval(refreshIfVisible, 30000);
    // Initial read-only entry summary. Failure leaves the entry hidden rather
    // than showing a guessed conclusion.
    (async () => {
      const seq = ++contextLoadSeq;
      try {
        const data = await fetchContext();
        if (seq !== contextLoadSeq) return;
        context = data;
        pendingContext = null;
        updateEntry(data);
      } catch (error) {
        if (seq === contextLoadSeq) entryError(error.message);
      }
    })();
  }

  // Test seam for the dependency-free Node regression tests (never enabled by
  // the page itself).  The browser E2E drives the real DOM and does not use it.
  if (typeof globalThis !== "undefined" && globalThis.__PLANNER_TEST_API__) {
    globalThis.PlannerDraftTestApi = {
      normalizeDraft, normalizeM2, canonicalJson, threeWayMerge, readDraftStorage, createDraftKeeper,
      diffPdfTimetable, applyPdfTimetableDiff, pdfRuleCore, pdfChangedFields, m2WeekListText,
      extendAvailabilityWithDailyDefaults, upgradeLegacyDailyPlaceholder, avStats, reserveLunch,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
