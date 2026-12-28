(() => {
  "use strict";
  const months = "January February March April May June July August September October November December".split(" ");
  const cnMonths = "一 二 三 四 五 六 七 八 九 十 十一 十二".split(" ");
  const codes = ["exam","work","meeting","review","activity","apply","job","research","class","group","life","other"];
  const paths = {
    arrow: "M2 12h20m-8-8 8 8-8 8",
    up: "M4 20 19 5H5m14 0v14",
    check: "M2 12 9 19 22 5",
    star: "M12 0C13 8 16 11 24 12C16 13 13 16 12 24C11 16 8 13 0 12C8 11 11 8 12 0Z"
  };
  const sameDay = (a,b) => a.getDate() === b.getDate() && a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear();
  const dateLabel = d => d.getFullYear() + "年" + (d.getMonth()+1) + "月" + d.getDate() + "日";
  function svg(tag, attrs, ...nodes) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name,value] of Object.entries(attrs)) node.setAttribute(name, value);
    node.append(...nodes);
    return node;
  }
  function icon(type) {
    return svg("svg", {viewBox:"0 0 24 24",class:"fo-icon fo-"+type,"aria-hidden":"true"},
      svg("path", { d:paths[type] }));
  }

  // Draw the seven ridges once. Subsequent renders clone the vector paths and change only the numeral.
  let poster;
  function landscape() {
    const scene = svg("svg",{viewBox:"0 0 440 396",class:"fo-print","aria-hidden":"true"},
      svg("defs",{},svg("filter",{id:"fo-ink-grain"},
        svg("feTurbulence",{type:"fractalNoise",baseFrequency:".54",numOctaves:3,stitchTiles:"stitch"}),
        svg("feColorMatrix",{type:"saturate",values:0}))),
      svg("rect",{class:"folio-sky",width:440,height:396,fill:"#eee9dc"}),
      ...Array.from({length:26},(_,i)=>svg("circle",{class:"folio-star",cx:10+i*119%420,cy:8+i*73%164,r:i%5?.55:1,fill:"#fff5dc"})),
      svg("circle",{class:"folio-sun",cx:225,cy:159,r:127,fill:"#d9472d"}),
      svg("text",{x:217,y:195,"text-anchor":"middle",fill:"#fff5dc"}));
    let seed = 987;
    const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    const noise = Array.from({length:500}, () => random() - .5);
    function n(x,k) {
      x = Math.abs(x) / k;
      const i = Math.floor(x);
      return noise[i%500]*(1-x+i) + noise[(i+1)%500]*(x-i);
    }
    let index=0;
    function layer(profile,fill,stroke,density,jitter,trees=0) {
      const offset = random()*200;
      const at = x => {
        const u = Math.min(profile.length-1.001,Math.max(0,(profile.length-1)*x/440)), i = Math.floor(u);
        return profile[i] + (profile[i+1]-profile[i])*(u-i) +
          (n(x+offset,22)*18+n(x+offset*1.7,9)*10+n(x+offset*2.4,3)*6+n(x+offset*1.35,1)*2.8)*jitter;
      };
      const path = k => Array.from({length:221},(_,i) => {
        const x = i*2, y = at(x+k*.47) + k*(1.75+1.2*Math.sin(x*.016+offset)) + n(x+k*3,12)*k*.24;
        return x + " " + y.toFixed(1);
      }).join("L");
      const ridge=svg("g",{class:"folio-terrain fo-ridge-"+(++index)});
      scene.append(ridge);
      ridge.append(svg("path",{d:"M"+path(0)+"V400H0Z",fill}));
      if (trees) {
        let forest = "";
        for (let x=0; x<442; x+=.65+random()*1.8) {
          const h = trees*(.1+random()**2)*(.7+n(x+70,12)), y = at(x)+3;
          forest += "M"+x.toFixed(1)+" "+y.toFixed(1)+"l1.2 -"+(3+h).toFixed(1)+"l1.7 "+(4+h).toFixed(1);
        }
        ridge.append(svg("path",{d:forest,fill,class:"fo-pines"}));
      }
      let lines = "";
      for (let i=2; i<=density; i+=2) lines += "M"+path(i);
      if (lines) ridge.append(svg("path",{fill:"none",stroke,opacity:".51","stroke-width":".72",d:lines}));
      if (index===2 || index===4) {
        const mist=index===2?"M50 234l85-7 125 5-67 4-64-2zM181 249l98-5 108 7-116-2z":"M-34 261l88-4 170 7-80 4zM142 286l70-5 130 7-85-1z";
        scene.append(svg("path",{class:"fo-mist fo-mist-"+index,d:mist,fill:"#fff4d6",opacity:0}));
      }
    }
    layer([210,222,241,214,203,228,247,255,237,221,207,214,186,192,170,193,192],"#c6bead","#fcf3dc",14,1);
    layer([207,184,199,226,218,233,246,250,264,269,254,239,248,232,213,225,193],"#a6a495","#f3e7d6",20,1);
    layer([227,225,251,254,245,260,274,271,263,252,250,232,237,214,218],"#767f76","#cbc3b4",30,.84,4);
    layer([236,249,244,263,269,287,298,302,299,296,309,318,334,346],"#ede9db","#f8f5e9",0,.5);
    layer([234,240,263,266,272,269,294,305,311,315,328,332,344,368],"#505c57","#a4a89d",28,.6,8);
    layer([342,359,363,371,356,342,319,307,288,274,274,257,241,224],"#273e3c","#66716b",34,.75,14);
    layer([255,267,292,309,311,334,345,361,355,366,375,386,392,408],"#112521","#495553",26,.62,17);
    for (const transform of ["translate(335 120) rotate(9) scale(.78)","translate(368 100) rotate(-7) scale(.58)",
        "translate(379 133) rotate(18) scale(.44)","translate(401 109) scale(.28)"]) {
      scene.append(svg("g",{class:"folio-bird"},svg("g",{transform},
        svg("path",{fill:"#222622",d:"M-15 -5Q-4 -5 0 1 Q4 -7 15 -8 Q5 -5 0 5 Q-5 -2 -15 -5Z"}))));
    }

    return scene;
  }

  window.NoticeMotion?.register(".fo-print");
  NoticeTheme.register("folio", function renderFolio(root, ctx) {
    const { el, date, today, options } = ctx;
    const year = date.getFullYear(), month = date.getMonth();
    const lead = (new Date(year,month,1,12).getDay()+6)%7;
    const rows = Math.ceil((lead+new Date(year,month+1,0,12).getDate())/7);
    const days = Array.from({length:rows*7}, (_,index) => {
      const day = new Date(year,month,index+1-lead,12);
      const valid = day.getFullYear() >= 1900 && day.getFullYear() <= 2199;
      return { day, valid, entries:valid ? ctx.entries(day) : [] };
    });
    const monthly = days.filter(item => item.day.getMonth() === month).flatMap(item => item.entries);
    const categories = new Map(monthly.map(e => [e.task.category || "other", e.category || "其他"]));
    if (!categories.has(options.category)) options.category = "";
    const filtered = entries => options.category ? entries.filter(e => (e.task.category || "other") === options.category) : entries;
    function button(name, label, act, ...children) {
      const node = el("button",{type:"button",class:"fo-"+name,"aria-label":label,title:label},children);
      node.addEventListener("click", act);
      return node;
    }
    const swatch = code => el("i",{class:"fo-dot fo-code-"+(codes.includes(code) ? code : "other"),"aria-hidden":"true"});
    const stamp = button("stamp","选择年月，当前 "+year+" 年 "+(month+1)+" 月",() => ctx.chooseMonth(),
      el("span",{class:"fo-en"},months[month]),
      el("span",{class:"fo-year"},el("b",{},year),cnMonths[month]+"月"));
    const prev = button("prev","上个月",() => ctx.shiftMonth(-1),icon("arrow"));
    const next = button("next","下个月",() => ctx.shiftMonth(1),icon("arrow"));
    prev.disabled = year === 1900 && month === 0;
    next.disabled = year === 2199 && month === 11;
    const mast = el("div",{class:"fo-mast"},stamp,el("div",{class:"fo-nav"},prev,
      button("today","回到今天",() => { options.category=""; ctx.pick(today); },"今天"),next));
    const week = el("div",{class:"fo-week"},["MON","TUE","WED","THU","FRI","SAT","SUN"].map((en,i) =>
      el("span",{},"周"+"一二三四五六日"[i],el("small",{"aria-hidden":"true"},en))));
    const grid = el("div",{class:"fo-days"});
    grid.style.gridTemplateRows = "repeat("+rows+",minmax(5.9em,1fr))";
    for (const {day,valid,entries} of days) {
      const picked = sameDay(date,day), current = sameDay(today,day), off = day.getMonth() !== month;
      const list = filtered(entries);
      const cell = el("div",{class:"fo-cell"+(off?" fo-off":"")+(picked?" fo-picked":"")});
      const num = button("num", "选择 "+dateLabel(day)+"，"+list.length+" 项",
        () => ctx.pick(day),day.getDate(),current && el("small",{},"今天"));
      num.disabled = !valid;
      num.setAttribute("aria-pressed",String(picked));
      if (current) num.setAttribute("aria-current","date");
      cell.append(num);
      const expand = button("expand", "展开"+dateLabel(day)+"当天全部事项", () => ctx.openDay(day), "展开");
      expand.disabled = !valid;
      cell.append(expand);
      const limit = list.length > 3 ? 2 : 3;
      for (const e of list.slice(0,limit)) {
        const text = (e.kind==="plan"?"计划 · ":e.kind==="review"?"待核 · ":"")+e.task.title;
        const tag = button("entry",e.label || text,() => ctx.openTask(e.task.id),
          e.task.starred ? icon("star") : swatch(e.task.category), el("span",{},text));
        if (e.done) tag.classList.add("fo-done");
        cell.append(tag);
      }
      if (list.length>limit) cell.append(el("span",{class:"fo-more"},"另有 "+(list.length-limit)+" 项"));
      cell.addEventListener("click",(event)=>{ if(valid && !event.target.closest("button")) ctx.pick(day); });
      grid.append(cell);
    }
    const legend = el("div",{class:"fo-legend","aria-label":"按类别筛选月历"});
    for (const code of codes.filter(c => categories.has(c)).concat([...categories.keys()].filter(c => !codes.includes(c)))) {
      const selected = options.category === code;
      const filter = button("filter",selected?"取消筛选":"只看"+categories.get(code),
        () => { options.category = selected ? "" : code; ctx.redraw(); },swatch(code),categories.get(code));
      filter.setAttribute("aria-pressed",String(selected));
      legend.append(filter);
    }
    const {total,done} = ctx.taskStats(filtered(monthly));
    const stats = el("div",{class:"fo-stat"},options.category?"筛选结果 ":"本月 ",el("b",{},total)," 项　/　已完成 ",
      el("b",{},done)," 项");
    const page = el("div",{class:"fo-page"},mast,week,grid,el("div",{class:"fo-foot"},legend,stats));

    poster ||= landscape();
    const print = poster.cloneNode(true);
    print.dataset.date=String(+date);
    const grain=svg("svg",{class:"fo-grain",viewBox:"0 0 440 396","aria-hidden":"true"},
      svg("rect",{width:440,height:396,opacity:".25",filter:"url(#fo-ink-grain)"}));
    print.querySelector("text").textContent = String(date.getDate()).padStart(2,"0");
    const label = "查看"+dateLabel(date)+"全部安排";
    const dayInfo = () => ctx.openDay(date);
    const art = button("art",label,dayInfo,print,grain,el("span",{class:"fo-vertical"},cnMonths[month]+"月"),
      el("span",{class:"fo-seal"},"日录"));
    const head = button("heading",label,dayInfo,
      el("strong",{},sameDay(date,today)?"今日安排":(month+1)+" 月 "+date.getDate()+" 日"),
      el("span",{},"星期"+"日一二三四五六"[date.getDay()]),icon("up"));
    const entries = days[lead+date.getDate()-1].entries;
    const agenda = el("div",{class:"fo-agenda"});
    for (const e of entries) {
      const desc = [({plan:"个人计划",due:"截止",review:"待核对"})[e.kind],e.location].filter(Boolean).join(" · ");
      const row = button("slot",e.label || e.task.title,() => ctx.openTask(e.task.id),
        el("span",{class:"fo-clock"},e.clock || "—"),
        el("span",{class:"fo-name"},e.task.title,desc && el("small",{},desc)),icon(e.done?"check":"up"));
      if (e.done) row.classList.add("fo-done");
      agenda.append(row);
    }
    if (!entries.length) agenda.append(el("p",{class:"fo-empty"},"当天暂无安排"));
    const aside = el("div",{class:"fo-aside"},art,head,agenda);
    if (ctx.stars.length) {
      const { task, clock, date:when } = ctx.stars[0];
      const title = [task.title,when,clock,"查看全部星标"].filter(Boolean).join(" · ");
      aside.append(el("div",{class:"fo-priority"},button("countdown",title,() => ctx.openStars(),
        icon("star"),el("span",{},task.title),el("b",{},clock || when || "查看星标"))));
    }
    root.append(el("div",{class:"db-folio"},page,aside));
  });
})();
