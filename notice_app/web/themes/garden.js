// 界园 · 以农历作边注的月笺，安排与倒计时分列画轴两侧。
(() => {
  "use strict";
  const months = "一 二 三 四 五 六 七 八 九 十 十一 十二".split(" ");
  const weekdays = "一二三四五六日";
  const pad = n => String(n).padStart(2,"0");
  const sameDay = (a,b) => a.toDateString()===b.toDateString();
  // Chinese lunar month names are supplied by the browser, including leap months.
  let lunar;
  try {
    const format = new Intl.DateTimeFormat("zh-CN-u-ca-chinese",{month:"long",day:"numeric"});
    if (format.resolvedOptions().calendar==="chinese") lunar=format;
  } catch { /* Optional annotations on older runtimes. */ }
  function lunarLabel(date) {
    if (!lunar) return "";
    const parts = lunar.formatToParts(date);
    const n = Number(parts.find(p=>p.type==="day")?.value);
    if (n===1) return parts.find(p=>p.type==="month")?.value || "";
    if (!(n>=2 && n<=30)) return "";
    if (n%10===0) return ["","初十","二十","三十"][n/10];
    return "初十廿"[Math.floor(n/10)] + months[n%10-1];
  }

  NoticeTheme.register("garden", (root, ctx) => {
    const {el,date,today,options} = ctx;
    const year=date.getFullYear(), month=date.getMonth(), day=date.getDate();
    const at = n => new Date(year,month,n,12);
    const offset = (at(1).getDay()+6)%7;
    const count = new Date(year,month+1,0).getDate();
    const days = Array.from({length:count},(_,i)=>ctx.entries(at(i+1)));
    const entries=days[day-1];
    const categories=new Map(days.flat().map(item=>[item.task.category||"other",item.category||"其他"]));
    const key=year*12+month;
    if(options.month!==key || !categories.has(options.category)) {
      options.month=key;
      options.category="";
    }
    const include = entry => !options.category || options.category===(entry.task.category||"other");
    const box=(name,...nodes)=>el("div",{class:"gd-"+name},...nodes);
    const span=(name,...nodes)=>el("span",{class:"gd-"+name},...nodes);
    function button(name,action,label,...nodes) {
      const b=el("button",{class:"gd-"+name,type:"button","aria-label":label,title:label},...nodes);
      b.addEventListener("click",action);
      return b;
    }
    const open=()=>ctx.openDay(date);
    const label=(month+1)+"月"+day+"日";
    const agendaTitle=sameDay(today,date)?"今日安排":label+"安排";
    const agenda=box("agenda",button("section",open,agendaTitle+"，共"+entries.length+"项",
      agendaTitle,span("total",pad(entries.length)),span("jump","↗")));
    const kinds={event:"日程",plan:"计划",due:"截止",review:"待确认"};
    for(const {task,clock,kind,done,label:details} of entries.slice(0,2)) {
      agenda.append(button("row",()=>ctx.openTask(task.id),details,
        span("clock",clock||kinds[kind]||"待定"),span("title",done?el("s",{},task.title):task.title)));
    }
    if(!entries.length)agenda.append(box("blank","当日暂无安排"));
    if(entries.length>2)agenda.append(button("more",open,"展开当天全部安排","另有 "+(entries.length-2)+" 项 ›"));
    const stars=box("stars",button("section",()=>ctx.openStars(),"查看全部重要倒计时","重要倒计时",
      span("total",pad(ctx.stars.length)),span("jump","↗")));
    for(const {task,clock,date:when} of ctx.stars.slice(0,2)) {
      stars.append(button("row",()=>ctx.openTask(task.id),[task.title,when,clock].filter(Boolean).join(" · "),
        span("title",task.title),span("clock",clock||when)));
    }
    if(!ctx.stars.length)stars.append(box("blank","星标任务的倒计时会显示在这里"));
    if(ctx.stars.length>2)stars.append(button("more",()=>ctx.openStars(),"查看全部重要倒计时","另有 "+(ctx.stars.length-2)+" 项 ›"));

    const art=box("portrait",box("hills"),button("medallion",open,"查看"+label+"安排",
      span("daynumber",pad(day)),span("weekday","星期"+weekdays[(date.getDay()+6)%7])),
      box("petals",...Array.from({length:7},()=>el("i"))));
    const scroll=box("scroll",box("scene"),agenda,art,stars);
    scroll.dataset.date=String(+date);
    const monthButton=button("month",()=>ctx.chooseMonth(),year+"年"+(month+1)+"月，选择年月",
      span("year",String(year)),span("name",months[month]+"月"),span("caret","⌄"));
    const slips=box("slips");
    months.forEach((name,i)=>{
      const slip=button("slip",()=>ctx.shiftMonth(i-month),year+"年"+(i+1)+"月",name);
      slip.setAttribute("aria-pressed",String(i===month));
      slips.append(slip);
    });
    function move(delta,title) {
      const b=button("move",()=>ctx.shiftMonth(delta),title,delta===1?"→":"←");
      b.disabled=delta<0?year===1900&&month===0:year===2199&&month===11;
      return b;
    }
    const tools=box("tools",monthButton,slips,box("controls",move(-1,"上个月"),
      button("today",()=>{options.category="";ctx.pick(today)},"回到今天","今天"),move(1,"下个月")));
    const grid=box("calendar");
    for(const w of weekdays)grid.append(box("weekday-head","周"+w));
    const slots=Math.ceil((count+offset)/7)*7;
    for(let i=0;i<slots;i++) {
      const n=i-offset+1, d=at(n);
      if(n<1 || n>count) {
        grid.append(box("filler",String(d.getDate())));
        continue;
      }
      const items=days[n-1].filter(include);
      const current=sameDay(today,d), selected=n===day;
      const moon=lunarLabel(d);
      const desc=(month+1)+"月"+n+"日"+(moon?"，农历"+moon:"")+"，"+items.length+"项安排";
      const num=button("date",()=>ctx.pick(d),"选择 "+desc,
        span("number",String(n)),span("moon",current?"今天":moon));
      num.setAttribute("aria-pressed",String(selected));
      if(current)num.setAttribute("aria-current","date");
      const cell=box("cell",box("head",num,button("expand",()=>ctx.openDay(d),"展开 "+desc,"↗")));
      cell.classList.toggle("gd-selected",selected);
      for(const {task,label:details,done} of items.slice(0,2)) {
        cell.append(button("event",()=>ctx.openTask(task.id),details,
          span("dot",task.starred?"✦":"•"),span("title",done?el("s",{},task.title):task.title)));
      }
      if(items.length>2)cell.append(button("extra",()=>ctx.openDay(d),"查看 "+desc,"+"+(items.length-2)));
      grid.append(cell);
    }
    const filters=box("filters");
    for(const [id,name] of categories) {
      const active=id===options.category;
      const filter=button("filter",()=>{options.category=active?"":id;ctx.redraw()},
        (active?"取消筛选":"只看")+name,(active?"✓ ":"")+name);
      filter.setAttribute("aria-pressed",String(active));
      filters.append(filter);
    }
    const {total,done}=ctx.taskStats(days.flat().filter(include));
    const stats=box("stats",(options.category?"筛选结果 ":"本月 ")+total+" 项　·　已完成 "+done+" 项");
    root.append(el("div",{class:"db-garden"},scroll,tools,grid,box("footer",filters,stats)));
  });
  window.NoticeMotion?.register(".gd-scroll");
})();
