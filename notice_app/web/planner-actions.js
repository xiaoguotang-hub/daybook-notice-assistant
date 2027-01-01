/* Explicit M3 mutations are kept separate from the read-only preview client. */
(() => {
  "use strict";
  const panel = document.getElementById("planner-adopt");
  const prep = document.getElementById("planner-prep");
  const ledger = document.getElementById("planner-history");
  const feedback = document.getElementById("planner-feedback");
  let busy = false;
  let refresh;
  let real = false;
  function node(tag, text, style) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (style) el.className = style;
    return el;
  }
  function button(text, click, primary = false) {
    const el = node("button", text, "btn btn-compact " + (primary ? "btn-primary" : "btn-quiet"));
    el.type = "button";
    el.addEventListener("click", click);
    return el;
  }
  function shortTime(iso) { return iso.slice(5, 16).replace("T", " "); }
  function report(message, retry) {
    feedback.replaceChildren(node("span", message));
    if (retry) feedback.append(button("刷新核对", refresh));
    feedback.hidden = !real;
    if (real) feedback.scrollIntoView({ block: "nearest" });
  }
  function invalidate() {
    window.PlannerTools?.invalidate();
    prep.hidden = true;
    prep.replaceChildren();
    panel.hidden = true;
    panel.replaceChildren();
  }
  async function send(undo, body) {
    if (busy || !real) return;
    busy = true;
    invalidate();
    ledger.hidden = true;
    report(undo ? "正在撤销…" : "正在重新验算并保存…");
    try {
      const res = await fetch(undo ? "/api/planner/undo" : "/api/planner/apply", {
        method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ ...body, confirm: true }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        report(data.error || "未能确认，请重新试算", true);
        return;
      }
      report((data.undone ? "已撤销 " : "已安排 ") + data.tasks + " 项任务，共 " + data.segments + " 个工作段。官方时间未改变。");
      window.dispatchEvent(new Event("planner-changed"));
    } catch (_) {
      report("没有收到完整回执，请刷新核对个人计划和采用记录。", true);
    } finally {
      busy = false;
      await refresh();
    }
  }
  function syncMode(mode, context, recompare) {
    real = mode === "real";
    refresh = recompare;
    invalidate();
    ledger.hidden = true;
    ledger.replaceChildren();
    feedback.hidden = !real || !feedback.textContent;
    if (!real || busy || !context?.adoptions?.length) return;
    ledger.hidden = false;
    ledger.append(node("summary", "最近采用的个人计划 · 查看与撤销"));
    for (const a of context.adoptions) {
      const row = node("div", "", "planner-action-row");
      row.append(node("span", shortTime(a.at) + " 采用 · " + a.titles.join("、")));
      if (a.undoable) {
        const b = button("撤销本次", () => {
          b.replaceWith(node("span", "恢复这 " + a.tasks + " 项的原计划？"),
            button("确认撤销", () => send(true, { action_id: a.id }), true),
            button("取消", syncHistory));
        });
        function syncHistory() {
          row.replaceChildren(row.firstChild, b);
          b.focus();
        }
        row.append(b);
      } else row.append(node("small", "已开始或有后续修改，不能整批撤销", "muted"));
      ledger.append(row);
    }
  }
  function duration(n) {
    return (n >= 60 ? Math.floor(n/60) + " 小时" : "") +
      (n % 60 || n === 0 ? " " + n%60 + " 分钟" : "");
  }
  function timetable(parts, title) {
    const group = node("details","","prep-list");
    group.append(node("summary",title + " · " + parts.length + " 段"));
    const days = new Map();
    for (const part of parts) {
      const date = part.at.slice(5,10);
      if (!days.has(date)) days.set(date,[]);
      const end = new Date(Date.parse(part.at) + (480+part.minutes)*60000).toISOString().slice(11,16);
      days.get(date).push(part.at.slice(11,16) + "–" + end);
    }
    for (const [day, spans] of days) {
      const row = node("div");
      row.append(node("strong",day),node("span",spans.join("　")));
      group.append(row);
    }
    return group;
  }
  async function updatePrep(body) {
    if (busy || !real) return;
    busy = true;
    invalidate();
    ledger.hidden = true;
    report("正在核对计划…");
    try {
      const res = await fetch("/api/planner/preparation", {
        method:"POST", cache:"no-store", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...body,confirm:true}),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        report(data.error || "请刷新核对准备进度",true);
        return;
      }
      report({schedule:"已保存准备分段。提醒沿用你的设置，正式时间未改变。",
        progress:"已记录累计进度，下方已按剩余时间重新试排。",
        undo:"已撤销上一次准备计划操作。",
        credit_mode:body.mode==="counted"
          ? "已计入总复习目标：只计关联后完成的每日准备，每次只计一次。"
          : "已改为独立准备，不计入总复习目标。",
        credit:"已把这次每日准备的实际分钟计入总复习进度。"}[body.operation]);
      window.dispatchEvent(new Event("planner-changed"));
    } catch (_) {
      report("没有收到完整回执，请刷新核对进度。",true);
    } finally {
      busy = false;
      await refresh();
    }
  }
  function renderPreparation(data,preview) {
    const rows = data.preparation || [];
    if (!rows.length) return;
    prep.hidden = false;
    for (const item of rows) {
      const card = node("article","","prep-project");
      const request = {task_id:item.id,input_revision:data.input_revision};
      const header = node("div","","prep-title");
      header.append(node("h3",item.title),node("strong",Math.floor(item.done*100/item.total) + "%"));
      const meter = node("progress");
      meter.max = item.total;
      meter.value = item.done;
      meter.setAttribute("aria-label","累计准备进度");
      const target = item.date_only || item.until.slice(11,16)==="00:00"
        ? item.until.slice(5,10) + " 前完成准备" : shortTime(item.until) + " 前完成准备";
      card.append(header,node("p",target + (item.date_only ? " · 原通知仅给出日期，预留当天" : ""),"muted"),
        meter,node("div","已准备 " + item.done + " / " + item.total + " 分钟　还需 " + duration(item.left),"prep-total"));
      const credits = Array.isArray(item.credit_sources) ? item.credit_sources : [];
      if (credits.length) {
        const creditBox = node("div","","prep-credit");
        for (const source of credits) {
          const line = node("div","","prep-log");
          const label = (source.title || "每日准备") + " · 每次约 " + source.estimate_minutes + " 分钟";
          if (source.mode === "counted") {
            line.append(node("span",label + " · 已计入总目标（已计入 " + source.credited + " 分钟）"));
            line.append(button("改为独立（不计入）", () => updatePrep({...request,operation:"credit_mode",source_key:source.key,mode:"separate"})));
          } else if (source.mode === "separate") {
            line.append(node("span",label + " · 独立准备，未计入总目标"));
            line.append(button("计入总目标", () => updatePrep({...request,operation:"credit_mode",source_key:source.key,mode:"counted"})));
          } else {
            line.append(node("span",label + " · 是否计入总复习目标 " + item.total + " 分钟？请明确选择："));
            line.append(button("计入总目标", () => updatePrep({...request,operation:"credit_mode",source_key:source.key,mode:"counted"}),true));
            line.append(button("保持独立（不计入）", () => updatePrep({...request,operation:"credit_mode",source_key:source.key,mode:"separate"})));
          }
          creditBox.append(line);
        }
        creditBox.append(node("p","计入后，完成该次每日准备会把实际分钟记入总目标，每次只计一次；可恢复待办撤销，也可只记录部分分钟。未选择时两套进度独立，已有的完成记录不会自动合并。","muted"));
        card.append(creditBox);
      }
      const progress = node("div","","prep-log");
      const input = node("input");
      input.type = "number";
      input.min = "1"; input.max = String(item.left); input.step = "1";
      const current = item.saved.find(p => p.at.slice(0,10) === data.now.slice(0,10));
      input.placeholder = "分钟"; input.value = String(Math.min(current?.minutes || 30,item.left));
      input.setAttribute("aria-label","本次完成分钟数");
      const log = button("记录进度", () => {
        if (!input.reportValidity() || !input.value) return;
        updatePrep({...request,operation:"progress",done:item.done+Number(input.value)});
      },true);
      input.required = true;
      if (item.left) progress.append(node("span","本次完成"),input,node("span","分钟"),log);
      if (item.undoable) progress.append(button("撤销上次", () => {
        if (window.confirm("撤销「" + item.title + "」上一次进度或排程操作？")) {
          updatePrep({...request,operation:"undo"});
        }
      }));
      card.append(progress);
      if (item.changed) card.append(node("p","正式时间已变，请重新核对准备安排。","prep-warning"));
      if (item.elapsed) card.append(node("p",item.elapsed+" 段已过，未自动扣减进度。完成后请补记分钟数。","prep-warning"));
      if (item.collisions) card.append(node("p",item.collisions+" 段不在本次可用时间内，可核对后替换。","prep-warning"));
      if (item.saved.length) card.append(timetable(item.saved,"已保存的准备时间"));
      if (item.parts.length) {
        const totals = new Map();
        for (const p of item.parts) {
          const key = p.at.slice(0,10);
          totals.set(key,(totals.get(key)||0)+p.minutes);
        }
        const chart = node("div","","prep-week");
        const span = item.span || 7;
        const last = item.parts.at(-1).at.slice(0,10);
        const visible = Math.min(span, 7*Math.ceil((Date.parse(last)-Date.parse(data.now.slice(0,10))+86400000)/604800000));
        const dates = Array.from({length:visible},(_,i)=>new Date(Date.parse(data.now.slice(0,10)+"T00:00:00Z")+i*86400000).toISOString().slice(0,10));
        for (const [i,date] of dates.entries()) {
          const mins = totals.get(date) || 0;
          const day = node("div","",mins ? "has-hours" : "");
          day.append(node("small",i ? date.slice(5).replace("-","/") : "今天"),node("b",mins ? String(mins) : "—"));
          chart.append(day);
        }
        card.append(node("strong",(span===7 ? "七天" : span/7 + " 周") + "试排 · " + duration(item.left-item.shortfall) + "（每天分钟数）","prep-heading"),chart);
        if (span>7) card.append(node("p","首周可用时间按星期重复，已避开已知日程。七天外的新增待办可能影响安排。","muted"));
        if (item.shortfall) card.append(node("p",item.later
          ? "本轮后还剩 " + item.shortfall + " 分钟，后 " + item.later + " 天平均需 " + Math.ceil(item.shortfall/item.later) + " 分钟。后续时段尚未安排。"
          : "仍有 " + item.shortfall + " 分钟没有排下。","muted"));
        const same = !item.changed && item.saved.length===item.parts.length &&
          item.parts.every((p,i) => item.saved[i].at===p.at && item.saved[i].minutes===p.minutes);
        if (!same) card.append(timetable(item.parts,"核对具体时段"));
        if (item.skipped_days) card.append(node("p","已避开缺少时长的活动当天，可在「可用时间」补齐。","muted"));
        if (item.pending) card.append(node("p","另有 " + item.pending + " 条待核对通知未纳入试算。","muted"));
        if (item.fingerprint && !same) {
          const action = node("div","","prep-log");
          const confirm = button(item.scheduled ? "确认替换分段" : "确认安排", () => {
            if (!box.checked || !confirm.isConnected) return;
            updatePrep({...request,operation:"schedule",preview,fingerprint:item.fingerprint});
          },true);
          const label = node("label");
          const box = node("input"); box.type="checkbox";
          label.append(box,(span>7 ? "确认重复首周可用时间，" : "")+(item.pending ? "接受未核对通知可能冲突，" : "") +
            (item.scheduled ? "按试排替换原准备时段" : "按试排分段提醒，替代原单次提醒"));
          confirm.disabled = true;
          box.addEventListener("change",()=>{ confirm.disabled = !box.checked; });
          action.append(label,confirm);
          card.append(action);
        } else if (same) card.append(node("p","已保存当前安排。","muted"));
      }
      if (item.reason) card.append(node("p",item.reason,"muted"));
      prep.append(card);
    }
  }
  function render(data, preview) {
    invalidate();
    if (!real || busy || data.mode !== "real" || !data.adoption) return;
    window.PlannerTools?.render(data,preview);
    renderPreparation(data,preview);
    const { choices, reason } = data.adoption;
    if (!choices.length && !prep.hidden && !data.coverage?.included) return;
    if (!choices.length && data.today?.status === "free" && !data.coverage?.included
        && !data.coverage?.overdue && !data.coverage?.unknown && !data.coverage?.pending
        && !data.conflicts?.length && !data.week_risks?.length) return;
    panel.hidden = false;
    panel.append(node("h3", "安排到我的个人计划"));
    if (!choices.length) {
      panel.append(node("p", reason || "当前没有可新增的工作段", "muted"));
      return;
    }
    const tabs = node("div", "", "planner-action-row");
    const detail = node("div");
    if (data.coverage?.overdue) {
      panel.append(node("p", "另有 " + data.coverage.overdue + " 项已逾期，未纳入本轮安排。", "muted"));
    }
    panel.append(tabs, detail);
    function choose(choice) {
      for (const [i, el] of Array.from(tabs.children).entries()) {
        el.setAttribute("aria-pressed", String(choices[i] === choice));
      }
      const list = node("ol", "", "planner-parts");
      const parts = choice.entries.flatMap(e => e.parts.map(p => ({ ...p, title:e.title })));
      parts.sort((a,b) => a.at.localeCompare(b.at));
      for (const part of parts) {
        const row = node("li");
        row.append(node("time", shortTime(part.at) + " · " + part.minutes + " 分钟"),
          node("span", part.title + (part.location ? " · " + part.location : "")));
        list.append(row);
      }
      const action = node("div", "", "planner-action-row");
      const check = node("input");
      check.type = "checkbox";
      const label = node("label");
      label.append(check, " 我已核对可用时段、课表与估时，确认按上方时间提醒");
      const save = button("采用方案", () => {
        if (check.checked && save.isConnected) send(false, {
          action_id: window.crypto.randomUUID(), fingerprint: choice.fingerprint, preview,
        });
      }, true);
      save.disabled = true;
      check.addEventListener("change", () => { save.disabled = !check.checked; });
      action.append(label, save);
      detail.replaceChildren(node("p", "新增 " + choice.entries.length + " 项个人计划，共 " + parts.length +
        " 段。保留已有计划、正式时间和暂缓设置。虚拟重复项不写入。", "muted"), list, action,
        node("small", "首段开始前可在上方记录中整批撤销，期间任一任务有变动会停止撤销。", "muted"));
    }
    choices.forEach(c => tabs.append(button(c.label, () => choose(c))));
    choose(choices[0]);
  }
  window.PlannerActions = { syncMode, render, invalidate };
})();
