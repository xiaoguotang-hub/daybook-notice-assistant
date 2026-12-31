/* 远岸 · weekly tuner. The scale reflects unfinished entries, not estimated hours. */
(() => {
  "use strict";
  const pad = n => String(n).padStart(2, "0");
  const add = (d, offset) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + offset, 12);
  const inRange = d => d.getFullYear() >= 1900 && d.getFullYear() <= 2199;
  const short = d => pad(d.getMonth() + 1) + "." + pad(d.getDate());
  const weekday = d => "周" + "日一二三四五六"[d.getDay()];
  const full = d => d.getFullYear() + "年" + (d.getMonth() + 1) + "月" + d.getDate() + "日 " + weekday(d);

  function svg(name, attrs) {
    const n = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attrs)) n.setAttribute(key, value);
    return n;
  }
  function horizon() {
    const art = svg("svg", {viewBox:"0 0 740 240", preserveAspectRatio:"xMaxYMid slice", "aria-hidden":"true"});
    const sunset = svg("g", {class:"fw-sun"});
    sunset.append(svg("circle",{cx:491, cy:115, r:95, fill:"#ffbf28"}));
    for (let i=0;i<11;i++) {
      sunset.append(svg("rect", {x:380,y:91+i*10,width:222,height:1+i*.6,fill:"#17182c"}));
    }
    art.append(sunset);
    for (const [x,y,s] of [[98,93,11],[117,72,5],[314,42,7],[649,114,13],[674,99,5]]) {
      art.append(svg("path", {d:"M-1 0 Q0 -.08 0 -1 Q.08 0 1 0 Q0 .08 0 1 Q-.08 0 -1 0Z",
        transform:"translate("+x+" "+y+") scale("+s+")", fill:"#f6ecd6", class:"fw-spark"}));
    }
    ["#56c5d2","#10715e","#ffbf28","#f34c2e"].forEach((color,i) => {
      // Follow a single centreline so the four edges stay parallel around each bend.
      const ribbon=svg("path", {
        d:"M-40 276 C125 276 100 108 232 108 S373 182 485 182 S634 186 797 -28",
        fill:"none", stroke:color, "stroke-width":20, pathLength:1,
        transform:"translate(0 "+(i*22-34)+")", class:"fw-ribbon"
      });
      ribbon.style.setProperty("--fw-lag", (i*105)+"ms");
      art.append(ribbon);
    });
    return art;
  }
  window.NoticeMotion?.register(".fw-art");

  NoticeTheme.register("farwave", (root,ctx) => {
    const {el} = ctx;
    const block = (name,...kids) => el("div", {class:"fw-"+name}, ...kids);
    const txt = (tag,value) => el(tag, {}, String(value));
    function btn(name, title, action, ...kids) {
      const b = el("button", {type:"button", class:"fw-"+name, title, "aria-label":title}, ...kids);
      if (action) b.addEventListener("click", action);
      else b.disabled = true;
      return b;
    }
    const date = add(ctx.date,0), today = add(ctx.today,0);
    const index = (date.getDay()+6)%7;
    const first = add(date,-index), last = add(first,6);
    const days = Array.from({length:7}, (_,i) => {
      const d=add(first,i), items=inRange(d) ? ctx.entries(d) : [];
      return {d,items,pending:items.filter(item=>!item.done).length};
    });
    const peak = Math.max(1,...days.map(d=>d.pending));
    const {total,done}=ctx.taskStats(days.flatMap(d=>d.items));
    const shell = el("div",{class:"db-farwave"});
    const mast = btn("date","选择年月，当前定位 "+full(date),ctx.chooseMonth,
      block("station","FARWAVE　/　远岸电台"),txt("b",short(date)),
      block("year",date.getFullYear()+" 年　"+weekday(date)+"　↗"));
    const art=block("art",horizon());
    shell.append(block("sleeve",mast,art));

    function move(delta) {
      const target = add(date,delta*7);
      const canMove = inRange(delta < 0 ? add(first,-1) : add(last,1));
      return btn(delta<0?"prev":"next", delta<0?"上一周":"下一周",
        canMove ? ()=>ctx.pick(inRange(target)?target:new Date(2199,11,31,12)) : null,delta<0?"←":"→");
    }
    const range = block("range", txt("strong",short(first)+" — "+short(last)),
      txt("span","本周 "+total+" 项　已完成 "+done+" 项"));
    shell.append(block("nav",range,block("actions",move(-1),
      btn("today","回到今天",()=>ctx.pick(today),"今天"),move(1))));

    const dial=block("dial");
    for(const {d,items,pending} of days) {
      const level = block("level");
      const lit = Math.round(8*pending/peak);
      for(let i=0;i<8;i++) level.append(el("i",{class:i<lit?"fw-lit":""}));
      const state = pending ? pending+" 项" : items.length ? "已完成" : "空闲";
      const node=btn("day", "选择 "+full(d)+"，"+items.length+" 项，未完成 "+pending+" 项",
        inRange(d)?()=>ctx.pick(d):null, txt("small",+d===+today?"今天":weekday(d)),
        txt("b",pad(d.getDate())),level, txt("span",inRange(d)?state:"—"));
      node.setAttribute("aria-pressed", String(+d===+date));
      if (+d===+today) node.setAttribute("aria-current","date");
      dial.append(node);
    }
    const scale=svg("svg",{viewBox:"0 0 140 10",preserveAspectRatio:"none",class:"fw-scale","aria-hidden":"true"});
    for(let i=0;i<=140;i++) {
      scale.append(svg("line",{x1:i,x2:i,y1:0,y2:i%10?5:10,"stroke-width":i%10?1:2}));
    }
    dial.append(scale);
    const needle=block("needle");
    needle.style.left=(100*(index+.5)/7)+"%";
    needle.setAttribute("aria-hidden","true");
    dial.append(needle);
    shell.append(dial);

    const active=days[index].items;
    const agenda=block("agenda",btn("expand","展开 "+full(date)+" 当天全部事项",()=>ctx.openDay(date),
      txt("strong",+today===+date?"今日安排":short(date)+" 安排"),txt("span","展开全部　↗")));
    for(const item of active.slice(0,4)) {
      const kind={due:"截止",event:"日程",plan:"计划",review:"待确认"}[item.kind]||"事项";
      const label=item.label||item.task.title;
      const row=btn("entry",label,()=>ctx.openTask(item.task.id),
        txt("b", item.clock || kind),txt("span",item.task.title||"未命名事项"),
        txt("small",item.done?"已完成":item.location||(item.clock?kind:item.category||"")));
      if(item.done) row.classList.add("fw-done");
      agenda.append(row);
    }
    if(!active.length) agenda.append(block("empty","这一天暂无安排"));
    if(active.length>4) agenda.append(btn("more","展开当天全部事项",()=>ctx.openDay(date),"另有 "+(active.length-4)+" 项　↗"));
    const deadlines=block("deadlines",btn("all","查看全部星标事项",()=>ctx.openStars(),
      txt("strong","重要倒计时"),txt("span","查看全部　↗")));
    for(const {task,clock,date:due} of ctx.stars.slice(0,3)) {
      deadlines.append(btn("star",[task.title,clock,due].filter(Boolean).join(" · "),()=>ctx.openTask(task.id),
        txt("b",clock),txt("span",task.title||"未命名事项")));
    }
    if(!ctx.stars.length) deadlines.append(block("empty","星标事项会显示在这里"));
    shell.append(block("lists",agenda,deadlines));
    root.append(shell);
  });
})();
