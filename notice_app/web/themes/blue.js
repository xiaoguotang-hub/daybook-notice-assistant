/* 蓝图 · local civil dates only. Week numbers follow ISO 8601 (Monday first). */
(() => {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const icons = {
    prev: "M21 12H3m8-8-8 8 8 8",
    next: "M3 12h18m-8-8 8 8-8 8",
    out: "M4 20 20 4M4 4h16v16",
    done: "m3 12 6 6L21 6",
    am: "M1 17h22M4 21h16M5 17a7 7 0 0 1 14 0M12 3v4M2 7l3 3m17-3-3 3",
    pm: "M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 0v4m0 16v4M0 12h4m16 0h4M3.5 3.5l3 3m11 11 3 3m0-17-3 3m-11 11-3 3",
    eve: "M19.5 16A9.7 9.7 0 0 1 8 3a9.6 9.6 0 1 0 11.5 13Z",
    date: "M3 5h18v16H3ZM3 10h18M7 2v6m10-6v6",
    star: "m12 1 4 7 7 4-7 4-4 7-4-7-7-4 7-4Z"
  };
  const enMonths = "JANUARY FEBRUARY MARCH APRIL MAY JUNE JULY AUGUST SEPTEMBER OCTOBER NOVEMBER DECEMBER".split(" ");
  const pad = value => String(value).padStart(2, "0");
  const dateOnly = date => new Date(date.getFullYear(), date.getMonth(), date.getDate(), 12);
  const add = (date, days) => new Date(date.getFullYear(), date.getMonth(), date.getDate() + days, 12);
  const monday = date => add(date, -(date.getDay() + 6) % 7);
  const short = date => pad(date.getMonth() + 1) + "." + pad(date.getDate());
  const weekday = date => "周" + "日一二三四五六"[date.getDay()];
  const full = date => date.getFullYear() + "年" + (date.getMonth() + 1) + "月" + date.getDate() + "日 " + weekday(date);
  const inRange = date => date.getFullYear() >= 1900 && date.getFullYear() <= 2199;
  const daysBetween = (a, b) => Math.round((b - a) / 86400000);
  const kindText = { due: "截止", event: "日程", plan: "计划", review: "待确认" };
  const undetermined = { due: "当天截止", event: "时间未定", plan: "当天计划", review: "待确认" };

  function shape(tag, attrs) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }

  function icon(name) {
    const svg = shape("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
    svg.append(shape("path", { d: icons[name], ...(name === "star" ? { fill: "currentColor", stroke: "none" } : {}) }));
    return svg;
  }

  // Sample a travelling wave on a shared grid so both thread directions meet exactly.
  const tau=2*Math.PI;
  function drawWave(canvas, light) {
    const c=canvas.getContext("2d");
    if(!c) return {};
    const compact=canvas.width<560;
    const cols=light||compact?90:180, rows=compact?28:light?42:62;
    const pitch=cols+1, count=pitch*(rows+1);
    const xs=new Float32Array(count), ys=new Float32Array(count);
    c.setTransform(canvas.width/1080,0,0,canvas.height/260,0,0);
    c.strokeStyle="#fff"; c.lineWidth=Math.max(.72,345/canvas.width);
    function draw(t) {
      const phase=t*tau/12, swell=Math.sin(t*tau/19);
      for(let i=0;i<=cols;i++){
        const u=i/cols, sin=Math.sin(tau*u);
        const roll=Math.sin(8.8*u-phase);
        const q=u+.034*(roll-Math.sin(8.8*u))+.012*swell;
        const y0=124-48*Math.cos(q*9.18-.6)-48*Math.sin(q*3.4);
        for(let j=0;j<=rows;j++){
          const v=j/rows,k=i+j*pitch;
          const y=y0+53*Math.sin(q*8.8-.16+2.5*v)+38*Math.cos(q*16+2*v)+170*(v-.4);
          xs[k]=-72+1240*u+(v-.45)*145*sin;
          ys[k]=141+(y-104)*.65+11*(roll-Math.sin(8.8*u))*(.42+v*.48)+5*swell*sin;
        }
      }
      c.clearRect(0,0,1080,260);
      for(let j=0;j<=rows;j++){
        c.beginPath(); c.globalAlpha=(.83-.51*j/rows)*(light?1.15:1);
        const start=j*pitch;
        for(let k=start;k<start+pitch;k++) c.lineTo(xs[k],ys[k]);
        c.stroke();
      }
      c.beginPath(); c.globalAlpha=.27;
      for(let i=0;i<=cols;i+=cols/(compact?45:90)){
        c.moveTo(xs[i],ys[i]);
        for(let k=i+pitch;k<count;k+=pitch) c.lineTo(xs[k],ys[k]);
      }
      c.stroke();
    }
    return {draw,reset:()=>drawWave(canvas,false).draw(0)};
  }
  function wave() {
    const canvas=document.createElement("canvas");
    canvas.width=2160;canvas.height=520;
    canvas.setAttribute("aria-hidden","true");
    drawWave(canvas,false).draw?.(0);
    return canvas;
  }
  window.NoticeMotion?.register(".bb-mesh canvas",drawWave);

  // Never use the timestamp for bucketing a date-only entry. Midnight with a
  // real 00:00 clock is distinct from an event with no specified start time.
  function slotOf(entry) {
    const clock = String(entry.clock || "").trim();
    if (!/^(?:[01]?\d|2[0-3]):[0-5]\d$/.test(clock)) return 0;
    const hour = parseInt(clock, 10);
    return hour < 12 ? 1 : hour < 18 ? 2 : 3;
  }

  NoticeTheme.register("blue", function renderBlue(root, ctx) {
    const { el, options } = ctx;
    const block = (name, ...children) => el("div", { class: "bb-" + name }, ...children);
    function button(name, label, action, ...children) {
      const node = el("button", { type: "button", class: "bb-" + name, title: label, "aria-label": label }, ...children);
      if (action) node.addEventListener("click", action);
      else node.disabled = true;
      return node;
    }

    const date = dateOnly(ctx.date), today = dateOnly(ctx.today);
    const year = date.getFullYear(), month = date.getMonth();
    const monthly = options.mode === "month";
    const start = monthly ? new Date(year, month, 1, 12) : monday(date);
    const end = monthly ? new Date(year, month + 1, 0, 12) : add(start, 6);
    const first = monday(start), last = add(monday(end), 6);
    const days = Array.from({ length: 1 + daysBetween(first, last) }, (_, i) => {
      const d = add(first, i);
      const enabled = inRange(d);
      const items = enabled ? ctx.entries(d) : [];
      const state = +d === +today ? " bb-active" : +d === +date ? " bb-selected" :
        d < today || d < start || d > end ? " bb-muted" : i % 7 >= 5 ? " bb-weekend" : "";
      return { d, enabled, items, state };
    });
    const visible = days.filter(day => day.d >= start && day.d <= end);
    const entries = visible.flatMap(day => day.items);
    const focus = visible.find(day => +day.d === +today)?.items.find(item => !item.done && slotOf(item));
    const shell = el("div", { class: "db-blue" });
    const name = full(date);
    const isoThursday = add(first, 3);
    const isoFirst = monday(new Date(isoThursday.getFullYear(), 0, 4, 12));
    const week = 1 + Math.round(daysBetween(isoFirst, first) / 7);
    const crossYear = start.getFullYear() !== end.getFullYear();
    const crossMonth = start.getMonth() !== end.getMonth();
    const yearLabel = monthly ? year : crossYear ? start.getFullYear() + " – " + end.getFullYear() : start.getFullYear();
    const hint = block("hint", yearLabel + " 年", el("i"), el("span", {}, monthly ? "MONTH " + pad(month + 1) : "WEEK " + pad(week)));
    const headline = el("span", { class: "bb-title" + (monthly ? " bb-long" : crossMonth ? " bb-cross" : "") },
      monthly ? enMonths[month] : [short(start), el("em", {}, "–"), crossMonth ? short(end) : pad(end.getDate())]);
    const mast = button("mast", "选择年月，当前定位 " + name, () => ctx.chooseMonth(), hint, headline);
    shell.append(block("hero", block("mesh", wave()), mast));

    function toggle(mode, title) {
      const b = button("toggle", title, () => {
        if ((mode === "month") === monthly) return;
        options.mode = mode;
        ctx.redraw();
      }, title);
      b.setAttribute("aria-pressed", String((mode === "month") === monthly));
      return b;
    }
    function arrow(delta) {
      const target = monthly ? new Date(year, month + delta, 1, 12) : add(date, delta * 7);
      const enabled = inRange(monthly ? target : add(start, delta < 0 ? -1 : 7));
      const shift = () => {
        if (monthly) ctx.shiftMonth(delta);
        else ctx.pick(inRange(target) ? target : new Date(2199, 11, 31, 12));
      };
      return button("icon", (delta < 0 ? "上一" : "下一") + (monthly ? "月" : "周"),
        enabled ? shift : null, icon(delta < 0 ? "prev" : "next"));
    }
    const period = block("period", toggle("week", "周视图"), toggle("month", "月视图"));
    const { total, done: completed } = ctx.taskStats(entries);
    const summary = block("summary", monthly ? "本月 " : "本周 ", el("b", {}, total), " 项　已完成 ",
      el("b", {}, completed), " 项");
    const controls = block("control", period, summary, block("step", arrow(-1),
      button("today", "回到今天", () => ctx.pick(today), "今天"), arrow(1)));
    const table = block(monthly ? "month" : "week");
    table.setAttribute("aria-label", monthly ? year + "年" + (month + 1) + "月" : full(start) + " 至 " + full(end));

    function taskButton(item, compact) {
      const { task, done, clock, category, kind, location, label } = item;
      const status = [task.starred && icon("star"), done && icon("done")];
      const kindName = kindText[kind] || "事项";
      const time = clock || undetermined[kind] || "时间未定";
      const secondary = kind === "event" ? category || kindName : kindName;
      const title = task.title || "未命名事项";
      const accessible = [label || [title, time, kindName].join(" · "), location].filter(Boolean).join(" · ");
      const state = done ? " bb-complete" : item === focus ? " bb-focus" : "";
      const itemNode = button((compact ? "strip" : "event") + state, accessible, () => ctx.openTask(task.id),
        compact ? [status, el("span", { class: "bb-compact-time" }, !clock ? time : kind === "event" ? time : kindName + " " + time)] :
          block("time", el("span", {}, time), status, !done && (clock || kind === "event") && el("small", {}, secondary)),
        el("span", { class: "bb-name" }, title),
        !compact && location && el("span", { class: "bb-loc" }, location));
      itemNode.dataset.tone = task.category || "";
      return itemNode;
    }
    function dayButton(day, isMonth) {
      const { d, enabled, items, state } = day;
      const label = full(d) + "，" + items.length + " 项";
      const node = button((isMonth ? "number" : "day") + state, "选择 "+label, enabled ? () => ctx.pick(d) : null,
        el("b", {}, pad(d.getDate())), !isMonth && el("span", {}, +d === +today ? "今天" : weekday(d)));
      if (+d === +today) node.setAttribute("aria-current", "date");
      return node;
    }
    const more = (d, count) => el("span", { class: "bb-more" }, "另有 " + count + " 项");
    const expandButton = day => button("expand", "展开 "+full(day.d)+" 当天全部事项",
      day.enabled ? () => ctx.openDay(day.d) : null, "展开");
    if (monthly) {
      for (const ch of "一二三四五六日") table.append(el("strong", {}, "周" + ch));
      for (const day of days) {
        const { d, items, state } = day;
        const limit = items.length > 3 ? 2 : 3;
        const cell = block("mday" + state, dayButton(day, true), items.slice(0, limit).map(item => taskButton(item, true)),
          items.length > limit && more(d, items.length - limit), expandButton(day));
        cell.addEventListener("click", event => { if (day.enabled && !event.target.closest("button")) ctx.pick(d); });
        table.append(cell);
      }
    } else {
      // Mobile switches to day-major order using CSS; source tabs stay chronological.
      const slots = entries.some(item => !slotOf(item)) ? [0, 1, 2, 3] : [1, 2, 3];
      table.append(block("corner"));
      for (const slot of slots) table.append(block("timehead" + (slot === 0 ? " bb-undated" : ""),
        icon(["date", "am", "pm", "eve"][slot]), el("span", {}, ["未定时", "上午", "下午", "晚上"][slot])));
      for (const day of days) {
        table.append(block("dayhead", dayButton(day, false), expandButton(day)));
        for (const slot of slots) {
          const items = day.items.filter(item => slotOf(item) === slot);
          const cls = "cell" + day.state + (items.length === 0 ? " bb-blank" : items.length > 1 ? " bb-dense" : "");
          const cell = block(cls, items.slice(0, 2).map(item => taskButton(item, false)),
            items.length > 2 && more(day.d, items.length - 2));
          cell.addEventListener("click", event => { if (day.enabled && !event.target.closest("button")) ctx.pick(day.d); });
          table.append(cell);
        }
      }
      if (slots.length === 4) table.classList.add("bb-four");
    }
    const deadlines = block("deadlines");
    for (const star of ctx.stars.slice(0, 2)) {
      const title = [star.task.title, star.clock, star.date].filter(Boolean).join(" · ");
      const limit = button("limit", title, () => ctx.openTask(star.task.id), el("span", {}, star.task.title),
        el("b", {}, star.clock), star.date && el("small", {}, star.date));
      deadlines.append(limit);
    }
    if (!ctx.stars.length) deadlines.append(el("span", { class: "bb-help" }, "在任务卡上标记重要事项后，可在这里查看倒计时。"));
    const footer = block("footer", block("label", icon("star"), "重要倒计时"), deadlines,
      ctx.stars.length > 0 && button("all", "查看全部星标事项", () => ctx.openStars(), "查看全部", icon("out")));
    shell.append(block("wrap", controls, table, footer));
    root.append(shell);
  });
})();
