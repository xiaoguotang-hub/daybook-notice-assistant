// Rhine calendar. This view reads the same dated entries as the task list.
(() => {
function renderLedger(root, ctx) {
  "use strict";
  const {el, date, today, options} = ctx;
  const year = date.getFullYear(), month = date.getMonth(), day = date.getDate();
  const months = "JANUARY FEBRUARY MARCH APRIL MAY JUNE JULY AUGUST SEPTEMBER OCTOBER NOVEMBER DECEMBER".split(" ");
  const weeks = "MONDAY TUESDAY WEDNESDAY THURSDAY FRIDAY SATURDAY SUNDAY".split(" ");
  const pad = n => String(n).padStart(2, "0");
  const sameDate = (a,b) => a.getFullYear()===b.getFullYear() && a.getMonth()===b.getMonth() && a.getDate()===b.getDate();
  const at = n => new Date(year, month, n, 12);
  const max = new Date(year, month+1, 0).getDate();
  const first = (at(1).getDay()+6)%7;
  const days = Array.from({length:max}, (_,i) => ctx.entries(at(i+1)));
  const tags = new Map();
  for (const list of days) for (const {task,category} of list) tags.set(task.category || "other", category || "其他");
  const key = year*12 + month;
  if (options.month !== key || !tags.has(options.category)) {
    options.month = key;
    options.category = "";
  }
  const filter = options.category;
  const visible = item => !filter || filter === (item.task.category || "other");
  const mark = () => el("i", {class:"rh-mark","aria-hidden":"true"});
  const text = (...children) => el("span",{},...children);
  const box = (name,...children) => el("div",{class:"rh-"+name},...children);
  function button(name, action, attrs, ...children) {
    const node = el("button",{type:"button",class:"rh-"+name,...attrs},...children);
    node.addEventListener("click",action);
    return node;
  }
  function svg(tag, attrs, ...children) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
    node.append(...children);
    return node;
  }
  const icons = {jump:"M5 19 18.5 5.5M6 5.5h12.5V18",prev:"M15.5 4.5 8 12l7.5 7.5",next:"M8.5 4.5 16 12l-7.5 7.5",done:"M4 12 9 17 20 6"};
  function icon(name) {
    return svg("svg",{"aria-hidden":"true",viewBox:"0 0 24 24",class:"rh-icon"},svg("path",{d:icons[name]}));
  }
  // Draw a faint double helix from a single stroke instead of loading a background image.
  function strand() {
    const lines = [];
    let a="", b="";
    for(let x=0; x<=640; x+=4){
      const y=40*Math.sin(x*Math.PI/134);
      a+=(x ? "L":"M")+x+" "+Math.round(48+y);
      b+=(x ? "L":"M")+x+" "+Math.round(48-y);
      if (x%16===0 && Math.abs(y)>12) lines.push("M"+x+" "+Math.round(48+y)+"V"+Math.round(48-y));
    }
    return svg("svg",{"aria-hidden":"true",viewBox:"0 0 640 96",class:"rh-strand",fill:"none",stroke:"currentColor"},
      svg("path",{d:a+b,"stroke-width":"6"}),svg("path",{d:lines.join(""),"stroke-width":"2.4"}));
  }

  const label = (month+1)+"月"+day+"日";
  const openSelected = () => ctx.openDay(date);
  const list = days[day-1];
  const plate = button("plate",openSelected,{"aria-label":"查看"+label+"安排",title:"查看当日安排"},
    text(months[month].slice(0,3)),el("b",{},pad(day)),el("small",{},weeks[(date.getDay()+6)%7]));
  const visual = box("visual",
    box("rays",...Array.from({length:4},()=>el("i"))),
    box("flares",...Array.from({length:6},()=>el("i"))),
    plate);
  visual.dataset.date=String(+date);
  const agenda = box("agenda",button("section",openSelected,{},
    el("strong",{},sameDate(date,today)?"今日安排":label+"安排"),
    el("small",{},pad(list.length)),icon("jump")));
  const rows = box("agenda-rows");
  const kinds = {due:"截止",event:"日程",plan:"计划",review:"待确认"};
  for (const item of list.slice(0,3)) {
    const {task,clock,done,kind,location} = item;
    const meta = [clock && kinds[kind],location].filter(Boolean).join(" · ");
    rows.append(button("agenda-item",()=>ctx.openTask(task.id),{title:item.label,"aria-label":item.label},
      el("span",{class:"rh-time"},clock || kinds[kind] || "待定"),
      text(done?el("s",{},task.title):task.title,meta && el("small",{},meta))));
  }
  if (!list.length) rows.append(box("blank","当天暂无安排"));
  if (list.length>3) rows.append(button("all",openSelected,{},"另有 "+(list.length-3)+" 条，查看全部"));
  agenda.append(rows);
  const pinned = box("important",button("section",()=>ctx.openStars(),{},mark(),el("strong",{},"重要倒计时"),icon("jump")));
  for(const {task,date:when,clock} of ctx.stars.slice(0,2)){
    const daysLeft = /^还有\s*(\d+)\s*天$/.exec(clock);
    const info = [task.title,when,clock].filter(Boolean).join(" · ");
    pinned.append(button("countdown",()=>ctx.openTask(task.id),{title:info,"aria-label":info},
      text(task.title,el("small",{},when)),
      el("b",{class:daysLeft?"rh-distance":""},daysLeft?"D−"+pad(daysLeft[1]):clock)));
  }
  if (!ctx.stars.length) pinned.append(box("blank","给任务加星标后，可在这里查看倒计时。"));
  if (ctx.stars.length>2) pinned.append(button("all",()=>ctx.openStars(),{},"查看全部 "+ctx.stars.length+" 项"));
  const side = el("aside",{"aria-label":"日期与重点事项",class:"rh-side"},visual,agenda,pinned);

  const stamp = button("stamp",()=>ctx.chooseMonth(),{title:"选择年月","aria-label":year+"年"+(month+1)+"月，选择年月"},
    el("strong",{},pad(month+1)),box("meta",el("b",{},year),text(months[month])));
  const dial = box("dial",months.map((_,i)=>button("point",()=>ctx.shiftMonth(i-month),
    {"aria-label":(i+1)+"月",title:(i+1)+"月","aria-pressed":String(i===month)})));
  function move(delta,name,title) {
    return button("move",()=>ctx.shiftMonth(delta),{"aria-label":title,title,
      disabled:(delta<0 && year===1900 && month===0)||(delta>0 && year===2199 && month===11)},icon(name));
  }
  const controls = box("controls",move(-1,"prev","上个月"),
    button("today",()=>{options.category="";ctx.pick(today)},{},"今天"),move(1,"next","下个月"));
  const heading = box("heading",strand(),stamp,box("months",dial,controls));
  const week = box("week",weeks.map((name,i)=>text("周"+"一二三四五六日"[i],el("small",{},name.slice(0,3)))));
  const grid = box("grid");
  const slots = Math.ceil((first+max)/7)*7;
  for(let i=0;i<slots;i++){
    const n=i-first+1, target=at(n);
    if(n<1 || n>max){
      grid.append(box("out",text(pad(target.getDate()))));
      continue;
    }
    const current = sameDate(target,today), selected = n===day;
    const items = days[n-1].filter(visible);
    const cell = box("day");
    cell.classList.toggle("rh-selected",selected);
    cell.classList.toggle("rh-past",!current && target<today);
    const description = (month+1)+"月"+n+"日，"+(filter ? tags.get(filter) : "")+items.length+"条安排";
    const selectDay = () => ctx.pick(target);
    const num = button("num",selectDay,{"aria-pressed":String(selected),"aria-label":"选择 "+description,
      "aria-current":current?"date":null,title:description},pad(n),
      current && text("今天"));
    cell.append(num);
    cell.append(button("expand",()=>ctx.openDay(target),{"aria-label":"展开 "+description,
      title:"展开当天全部事项"},"展开"));
    const limit = items.length>3 ? 2 : 3;
    for(const {task,done,label,kind} of items.slice(0,limit)){
      const entry = button("entry",()=>ctx.openTask(task.id),{title:label,"aria-label":label,
        "data-rh-color":task.category||"other","data-rh-kind":kind},
        task.starred && mark(),text(task.title),done && icon("done"));
      if(done)entry.classList.add("rh-done");
      cell.append(entry);
    }
    if(items.length>limit) cell.append(el("span",{class:"rh-more"},"另有 "+(items.length-limit)+" 条"));
    cell.addEventListener("click",(event)=>{ if(!event.target.closest("button")) ctx.pick(target); });
    grid.append(cell);
  }
  const legend = box("legend");
  legend.setAttribute("role","group");
  legend.setAttribute("aria-label","按分类筛选月历");
  for(const [id,category] of tags){
    legend.append(button("filter",()=>{
      options.category=filter===id?"":id;
      ctx.redraw();
    },{"data-rh-color":id,"aria-pressed":String(id===filter),title:filter===id?"取消分类筛选":"只看"+category},
      el("i",{"aria-hidden":"true"}),category));
  }
  if(filter)legend.append(button("clear",()=>{options.category="";ctx.redraw()},{},"清除筛选"));
  const {total,done} = ctx.taskStats(days.flat().filter(visible));
  const stats = box("stats",text(filter?"筛选结果 ":"本月 ",el("b",{},total)," 项　/　已完成 ",el("b",{},done)," 项"),el("i"));
  const board = box("board",heading,week,grid,box("bottom",legend,stats));
  root.append(el("div",{class:"db-rhine db-"+NoticeTheme.current()},side,board));
}
NoticeTheme.register("rhine", renderLedger);
NoticeTheme.register("garden", renderLedger);
NoticeTheme.register("tide", renderLedger);
NoticeTheme.register("farwave", renderLedger);
})();

window.NoticeMotion?.register(".rh-visual");
