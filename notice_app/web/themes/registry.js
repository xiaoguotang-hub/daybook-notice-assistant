(() => {
  "use strict";
  const STORAGE_KEY = "notice-assistant.theme";
  const DEFAULT_THEME = "rhine";
  const THEMES = [
    { id: "rhine", name: "莱茵", note: "大格月历 · 每日安排" },
    { id: "orbit", name: "轨道", note: "深色环历 · 每日任务量" },
    { id: "folio", name: "月刊", note: "纸质月历 · 山峦日出" },
    { id: "blue", name: "蓝图", note: "一周分时 · 周月切换" },
    { id: "garden", name: "界园", note: "粉青山水 · 今日行程" },
    { id: "tide", name: "潮汐", note: "荧光图形 · 待确认与简报" },
    { id: "farwave", name: "远岸", note: "复古彩带 · 七日负荷" },
  ];
  // Count a task once per visible period. Its last unfinished entry keeps it open.
  function taskStats(entries) {
    const tasks = new Map();
    for (const {task, done} of entries) {
      tasks.set(task.id, Boolean(done) && (tasks.get(task.id) ?? true));
    }
    return {total:tasks.size, done:[...tasks.values()].filter(Boolean).length};
  }
  const views = new Map(), homes = new Map();
  const normalize = id => THEMES.some(theme => theme.id === id) ? id : DEFAULT_THEME;
  const current = () => normalize(document.documentElement.dataset.theme);
  function apply(id, options) {
    const next = normalize(id);
    const changed = document.documentElement.dataset.theme !== next;
    document.documentElement.dataset.theme = next;
    if (options?.persist !== false) {
      try { localStorage.setItem(STORAGE_KEY, next); }
      catch { /* Session-only choice when the browser blocks storage. */ }
    }
    if (changed) window.dispatchEvent(new CustomEvent("notice-theme", {detail:next}));
    return next;
  }
  window.NoticeTheme = Object.freeze({
    STORAGE_KEY, DEFAULT_THEME, THEMES, current, apply, normalize,
    registerHome(id,renderer) {
      if (normalize(id)!==id || homes.has(id)) throw new Error("Invalid overview module "+id);
      homes.set(id,renderer);
    },
    renderHome(root,context) {
      const view=homes.get(current());
      if (!view) throw new Error("Missing overview module "+current());
      view(root,context);
    },
    register(id, renderer) {
      if (normalize(id)!==id || views.has(id)) throw new Error("Invalid calendar module "+id);
      views.set(id,renderer);
    },
    render(root, context) {
      const view=views.get(current());
      if (!view) throw new Error("Missing calendar module "+current());
      view(root,{...context, taskStats});
    },
  });
  let saved;
  try { saved=localStorage.getItem(STORAGE_KEY); } catch {}
  apply(saved, {persist:false});
  window.addEventListener("storage",event=>{
    if (event.key===STORAGE_KEY) apply(event.newValue,{persist:false});
  });
})();
