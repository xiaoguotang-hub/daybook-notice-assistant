/* 蓝图 · daily broadside */
(() => {
  "use strict";
  const pad = n => String(n).padStart(2, "0");
  const weekdays = "SUNDAY MONDAY TUESDAY WEDNESDAY THURSDAY FRIDAY SATURDAY".split(" ");
  function svg(tag, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  }
  function icon(star = false) {
    const symbol = svg("svg", {viewBox:"0 0 24 24", "aria-hidden":"true", fill:"none"});
    symbol.append(svg("path", star
      ? {d:"M12 0Q13 10 24 12Q13 13 12 24Q10 13 0 12Q11 10 12 0", fill:"currentColor"}
      : {d:"M4 20 20 4M4 4h16v16", stroke:"currentColor", "stroke-width":"2"}));
    return symbol;
  }

  // Rotate each elliptical section about its own moving centre. The guide grid stays still.
  function wire(canvas,light) {
    const c=canvas.getContext("2d");
    if(!c) return {};
    const {sin,cos,PI}=Math;
    const count=Math.min(light?82:116,Math.max(52,Math.round(canvas.width/5)));
    c.setTransform(canvas.width/740,0,0,canvas.height/340,0,0);
    c.strokeStyle="#fff"; c.lineWidth=Math.max(.85,290/canvas.width);
    function draw(t) {
      const phase=t*PI/12, drift=t*2*PI/37;
      c.clearRect(0,0,740,340);
      for(let i=0;i<=count;i++){
        const u=i/count, a=2*PI*u, taper=sin(PI*u);
        const turn=(sin(phase-a)-sin(-a))*.22;
        const x=146+463*u+13*taper*sin(phase);
        const y=159-55*sin(1.15*a-3.3+.39*sin(phase))+9*sin(drift)*sin(a);
        const angle=(23+195*u)*PI/180+turn+.13*sin(drift);
        const rx=124+11*cos(2*a)+6*taper*sin(drift);
        const ry=34+13*sin(a+phase)+6*sin(drift)*taper;
        c.beginPath();
        // Ease the envelope away from the frame at the extremes of the twist.
        const h=Math.hypot(rx*sin(angle),ry*cos(angle));
        const margin=3*(Math.log1p(Math.exp((6-y+h)/3))-Math.log1p(Math.exp((y+h-334)/3)));
        c.ellipse(x,y+margin,rx,ry,angle,0,PI*2);
        c.globalAlpha=.81-.18*sin(a);
        c.stroke();
      }
    }
    return {draw,reset:()=>wire(canvas,false).draw(0)};
  }
  function drawRibbon() {
    const canvas=document.createElement("canvas");
    canvas.className="hb-ribbon";
    canvas.width=1480; canvas.height=680;
    canvas.setAttribute("aria-hidden","true");
    wire(canvas,false).draw?.(0);
    return canvas;
  }
  window.NoticeMotion?.register(".hb-ribbon",wire);

  NoticeTheme.registerHome("blue", function(root,ctx) {
    const {el,now,counts,stars,today}=ctx;
    const div=(cls,...kids)=>el("div",{class:"hb-"+cls},...kids);
    const span=(...kids)=>el("span",{},...kids);
    const btn=(cls,label,action,...kids)=>{
      const b=el("button",{type:"button",class:"hb-"+cls,"aria-label":label,title:label},...kids);
      b.addEventListener("click",action);
      return b;
    };
    const shell=el("div",{class:"home-blue"});
    const week="星期"+"日一二三四五六"[now.getDay()];
    const iso=now.getFullYear()+"-"+pad(now.getMonth()+1)+"-"+pad(now.getDate());
    const jump=(label,n,run)=>btn("metric",label+" "+n+" 项",run,
      el("b",{},pad(n)),span(label),icon());
    const headline=btn("date",iso+" "+week+"，打开日历",ctx.openCalendar,
      div("stamp",now.getFullYear(),el("i"),weekdays[now.getDay()],span(week)),
      el("time",{dateTime:iso},pad(now.getMonth()+1)+"."+pad(now.getDate())));
    const mesh=div("mesh",drawRibbon(),el("i"),el("i"),el("i"),el("i"));
    mesh.setAttribute("aria-hidden","true");
    shell.append(div("hero",headline,mesh,div("metrics",
      jump("全部待办",counts.all,()=>ctx.openTab("all")),
      jump("待确认",counts.review,()=>ctx.openTab("review")),
      jump("未读简报",counts.unread,ctx.openBrief)
    )));

    const heading=(label,extra,link,action)=>div("head",
      el("h2",{},label, extra && el("small",{},extra)),
      btn("link",link,action,link,icon()));
    const agenda=div("agenda",heading("今日安排",pad(counts.today),"查看全部",()=>ctx.openTab("today")));
    const list=div("list");
    for(const item of today.slice(0,3)) {
      const meta=[item.category,item.location].filter(Boolean).join("　/　");
      list.append(btn("item",[item.time,item.title,meta].filter(Boolean).join(" · "),
        ()=>ctx.openTask(item.id),el("b",{},item.time),
        span(el("strong",{},item.starred && icon(true),item.title),meta && el("small",{},meta)),icon()));
    }
    if(!today.length)list.append(div("blank","今天暂无安排",
      btn("link","查看近七天任务",()=>ctx.openTab("week"),"查看近七天",icon())));
    agenda.append(list);

    const days=ctx.days.slice(0,7);
    const graph=div("graph",heading("任务负荷",null,"时间沙盘",ctx.openPlanner));
    if(days.length) {
      const axisMax=Math.max(240,Math.ceil(Math.max(...days.map(d=>d.minutes))/120)*120);
      const plot=div("plot");
      const bars=div("bars");
      for(const d of days) {
        const stamp=d.date.slice(5).replace("-",".");
        const label=[d.date,d.weekday,d.load,d.weather].filter(Boolean).join(" · ");
        const fill=el("i");
        fill.style.height=(100*d.minutes/axisMax)+"%";
        const load=d.load.split(" · ")[0];
        const concise=load.length>5 ? (d.minutes>0 ? Math.round(d.minutes/6)/10+"h" : "待估时") : load;
        const column=btn("day",label+"，查看负荷明细",()=>ctx.openCapacity(d.date),
          el("b",{},concise),div("track",fill),
          span(d.date===iso?"今天":d.weekday),el("small",{},stamp));
        if(d.date===iso)column.setAttribute("aria-current","date");
        bars.append(column);
      }
      plot.append(div("axis",span(axisMax/60+"h"),span(axisMax/120+"h"),span("0")),bars);
      graph.append(plot);
    } else graph.append(div("blank","暂无负荷数据"));
    shell.append(div("body",agenda,graph));

    const strip=div("stars",btn("star-link","查看全部重大事项",ctx.openStars,
      icon(true),span("重要倒计时"),icon()));
    for(const s of stars.slice(0,2)) {
      const label=[s.title,s.date,s.clock].filter(Boolean).join(" · ");
      const future=Number.isInteger(s.days) && s.days>0;
      const code=future?"D−"+pad(s.days):s.clock;
      const count=el("b",{class:future?"hb-due":"hb-clock"},code);
      strip.append(btn("star",label,()=>ctx.openTask(s.id),count,
        span(el("strong",{},s.title),el("small",{},future?s.clock:s.date)),icon()));
    }
    if(!stars.length)strip.append(div("empty","给重要任务加星标，在这里查看倒计时。"));
    shell.append(strip);
    root.append(shell);
  });
})();
