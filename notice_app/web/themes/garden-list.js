/* 界园 · The dates are shortcuts into the current page, never a second task list. */
(() => {
  "use strict";
  if (!document.addEventListener) return;
  const key = "notice-assistant.garden-list";
  const byId = id => document.getElementById(id);
  const element = (tag, text, name) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (name) node.className = name;
    return node;
  };
  let mode = "scroll", sections = [], painted = false;
  try { if (localStorage.getItem(key) === "index") mode = "index"; } catch { /* session only */ }

  let frame = 0;
  function followScroll() {
    if (frame || !painted || mode !== "scroll" || byId("desk-tasks").hidden) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const dates = byId("garden-dates");
      if (!dates.clientHeight || !sections.length) return;
      const y = Math.max(byId("task-filters").getBoundingClientRect().bottom,
        byId("bulk-bar").getBoundingClientRect().bottom, byId("main").getBoundingClientRect().top) + 30;
      // Dates are in document order, including the completed section.
      let start = 0, end = sections.length;
      while (start + 1 < end) {
        const mid = (start + end) >> 1;
        if (sections[mid].heading.getBoundingClientRect().top <= y) start = mid;
        else end = mid;
      }
      const link = sections[start].link;
      if (link.hasAttribute("aria-current")) return;
      dates.querySelector("[aria-current]")?.removeAttribute("aria-current");
      link.setAttribute("aria-current","location");
      if (dates.matches(":focus-within,:hover")) return;
      const top = link.getBoundingClientRect().top - dates.getBoundingClientRect().top;
      if (top < 0) dates.scrollTop += top;
      else if (top + link.offsetHeight > dates.clientHeight) dates.scrollTop += top + link.offsetHeight - dates.clientHeight;
    });
  }

  function apply(next) {
    mode = next;
    followScroll();
    byId("desk-tasks").dataset.gardenLayout = mode;
    for (const button of byId("garden-mode").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.layout === mode));
    }
  }

  function labels(value, done) {
    if (!Number.isFinite(value)) return { date:"", day:done ? "已完成" : "时间待定", short:"时间待定" };
    const date = new Date(value), now = new Date(), tomorrow = new Date();
    tomorrow.setDate(now.getDate()+1);
    const sameYear = date.getFullYear() === now.getFullYear();
    const weekday = "周" + "日一二三四五六"[date.getDay()];
    const day = date.toDateString() === now.toDateString() ? "今天"
      : date.toDateString() === tomorrow.toDateString() ? "明天" : weekday;
    const monthDay = (date.getMonth()+1) + "月" + date.getDate() + "日";
    return { date:(sameYear ? "" : date.getFullYear()+"年") + monthDay, day,
      short:(sameYear ? "" : date.getFullYear()+".") + (date.getMonth()+1) + "." + String(date.getDate()).padStart(2,"0") };
  }

  function index(tasks, timeOf) {
    const garden = window.NoticeTheme.current() === "garden";
    if (!garden && !painted) return;
    const dates = byId("garden-dates");
    const position = dates.scrollTop;
    for (const section of sections) section.heading.remove();
    sections = [];
    dates.replaceChildren();
    painted = garden;
    if (!garden) return;
    const byTask = new Map(tasks.map(task => [task.id,task]));
    const fragment = document.createDocumentFragment();
    for (const card of byId("task-list").querySelectorAll(":scope > .task-card")) {
      const task = byTask.get(card.dataset.taskId);
      if (!task) continue;
      const value = timeOf(task);
      const done = task.user_status === "done";
      const group = (done ? "done" : "open") + new Date(value).toDateString();
      let section = sections[sections.length-1];
      if (!section || section.group !== group) {
        const {date,day,short} = labels(value, done);
        const heading = element("h2", "", "garden-day");
        heading.tabIndex = -1;
        heading.id = "garden-day-" + sections.length;
        const count = element("small");
        heading.append(element("b",day),element("span",date),element("i"),count);
        card.before(heading);
        const link = element("button");
        link.type = "button";
        link.setAttribute("aria-controls",heading.id);
        const number = element("small");
        link.append(element("span",short),element("b",done?"已完成":date?day:""),number);
        fragment.append(link);
        section = {heading, group, done, count, number, link, size:0};
        sections.push(section);
      }
      section.size++;
    }
    for (const {count,number,size,done} of sections) {
      number.textContent = size + " 项";
      count.textContent = (done ? "已完成 " : "") + number.textContent;
    }
    dates.append(fragment);
    dates.scrollTop = position;
    followScroll();
  }

  window.GardenList = {index};
  document.addEventListener("DOMContentLoaded",()=>{
    const picker = byId("garden-mode");
    if (!picker) return;
    apply(mode);
    byId("main").addEventListener("scroll",followScroll,{passive:true});
    const desk = byId("desk-tasks");
    const measure = new ResizeObserver(() => {
      if (!painted || desk.hidden) return;
      const filters = byId("task-filters").offsetHeight;
      desk.style.setProperty("--garden-toolbar", filters + "px");
      desk.style.setProperty("--garden-offset", filters + byId("bulk-bar").offsetHeight + 6 + "px");
      followScroll();
    });
    measure.observe(byId("task-filters"));
    measure.observe(byId("bulk-bar"));
    picker.addEventListener("click", event => {
      const button = event.target.closest("button[data-layout]");
      if (!button || mode === button.dataset.layout) return;
      apply(button.dataset.layout);
      try { localStorage.setItem(key,mode); } catch { /* session only */ }
      byId("main").scrollTop = 0;
    });
    byId("garden-dates").addEventListener("click",event => {
      const button = event.target.closest("button[aria-controls]");
      if (!button) return;
      const heading = byId(button.getAttribute("aria-controls"));
      if (!heading) return;
      heading.focus({preventScroll:true});
      heading.scrollIntoView({block:"start",behavior:window.NoticeMotion?.settings().mode === "full" ? "smooth" : "instant"});
    });
  },{once:true});
})();
