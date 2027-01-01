(() => {
  "use strict";
  const pad = n => String(n).padStart(2,"0");
  function svg(tag, attrs) {
    const x=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [k,v] of Object.entries(attrs)) x.setAttribute(k,v);
    return x;
  }

  function signal() {
    const art=svg("svg",{viewBox:"0 0 500 500","aria-hidden":true,class:"ed-signal"});
    for(let i=0;i<48;i++) {
      const radius= i%4===0?23:6;
      const tick=svg("rect",{class:"ed-tick",x:250-radius/2,y:20,width:radius,height:i%4===0?85:38,
        fill:i%4===0?"#d5ff00":"#111117",transform:"rotate("+i*7.5+" 250 250)"});
      tick.style.setProperty("--delay",i*13+"ms");
      art.append(tick);
    }
    const rotor=svg("g",{class:"ed-rotor",fill:"#111117"});
    for(let i=0;i<3;i++) rotor.append(svg("path",{d:"M250 92 A158 158 0 0 1 406 277 L313 261 A64 64 0 0 0 250 186Z",
      transform:"rotate("+i*120+" 250 250)"}));
    const dial=svg("g",{class:"ed-dial"});
    dial.append(rotor,svg("circle",{cx:250,cy:250,r:34,fill:"#d5ff00"}));
    art.append(dial);
    return art;
  }
  function ribbons() {
    const art=svg("svg",{viewBox:"0 0 800 340","aria-hidden":true,class:"ed-bands",fill:"none"});
    const sun=svg("g",{class:"ed-sunset"});
    sun.append(svg("circle",{cx:530,cy:151,r:144,fill:"#ffbf28"}));
    for(let i=0;i<11;i++) sun.append(svg("path",{d:"M410 "+(85+12*i)+"h250",stroke:"#f6ecd6","stroke-width":4}));
    art.append(sun);
    ["#55c5d3","#107160","#ffbf28","#f34c2e"].forEach((stroke,i)=>{
      const y=48+i*33;
      const stripe=svg("path",{d:"M0 "+y+" H130 C315 "+y+" 260 "+(y+165)+" 450 "+(y+165)+" S635 "+y+" 800 "+y,
        stroke,"stroke-width":29,pathLength:1,class:"ed-stripe"});
      stripe.style.setProperty("--delay",i*115+"ms");
      art.append(stripe);
    });
    return art;
  }

  function petals() {
    const field=document.createElement("div");
    field.className="ed-petals";
    field.setAttribute("aria-hidden","true");
    for(let i=0;i<14;i++){
      const petal=document.createElement("i");
      petal.style.left=(18+i*19%82)+"%";
      petal.style.setProperty("--fall",(9+i%5*1.7)+"s");
      petal.style.setProperty("--delay",-i*3.7+"s");
      petal.style.setProperty("--size",(6+i%4*2)+"px");
      field.append(petal);
    }
    return field;
  }

  // Reuse the real artwork at thumbnail size, without any motion or focus targets.
  function cover(id) {
    if(!["garden","tide","farwave"].includes(id)) return null;
    const mark=document.createElement("span");
    mark.setAttribute("aria-hidden","true");
    mark.className="theme-swatch ed-preview ed-preview-"+id;
    if(id==="tide") mark.append(signal());
    if(id==="farwave") mark.append(ribbons());
    return mark;
  }
  for(const id of ["garden","tide","farwave"]) NoticeTheme.registerPreview(id,cover);

  function render(root,ctx,id) {
    const {el,now,today,counts,stars,days}=ctx;
    const text=(tag,value)=>el(tag,{},String(value));
    const div=(cls,...kids)=>el("div",{class:"ed-"+cls},...kids);
    function btn(cls,action,...kids) {
      const b=el("button",{class:"ed-"+cls,type:"button"},...kids);
      b.addEventListener("click",action);
      return b;
    }
    const tab=k=>()=>ctx.openTab(k);
    const date=pad(now.getMonth()+1)+"."+pad(now.getDate());
    const week="星期"+"日一二三四五六"[now.getDay()];
    const shell=el("div",{class:"edition home-"+id});
    const metric=(title,n,run)=>btn("metric",run,text("span",title+" ↗"),text("b",pad(n)));
    const all=metric("全部待办",counts.all,tab("all"));
    const review=metric("待确认",counts.review,tab("review"));
    const news=metric("未读简报",counts.unread,ctx.openBrief);
    const agenda=div("section",btn("heading",tab("today"),"今日安排　"+pad(counts.today)," ↗"));
    for(const t of today.slice(0,3)) agenda.append(btn("row",()=>ctx.openTask(t.id),
      text("b",t.time),text("span",t.title),text("small",t.location||t.category||"")));
    if(!today.length)agenda.append(btn("empty",ctx.openPlanner||tab("week"),ctx.openPlanner?"今天暂无安排　去规划时间 ↗":"今天暂无安排　查看近七天 ↗"));
    const dates=div("section",btn("heading",ctx.openStars,"重要倒计时　"+pad(stars.length)," ↗"));
    for(const t of stars.slice(0,2)) dates.append(btn("row",()=>ctx.openTask(t.id),
      text("b",t.days>0?"D−"+pad(t.days):t.clock),text("span",t.title),text("small",t.date)));
    if(!stars.length) dates.append(btn("empty",tab("all"),"给重要任务加星标，在这里查看倒计时 ↗"));
    const stamp=btn("date",ctx.openCalendar,text("small",now.getFullYear()+"　/　"+week+" ↗"),text("b",date));
    if(id==="garden"){
      const first=today[0];
      shell.append(div("landscape",petals(),stamp,div("seal","界园志异"),
        btn("scroll",first?()=>ctx.openTask(first.id):ctx.openPlanner||ctx.openCalendar,
          text("small",first?"今 日 首 项　·　"+first.time:"今日留白"),text("strong",first?.title||(ctx.openPlanner?"安排一段闲暇":"查看日历")),"↗")),
        div("pair",agenda,dates),div("metrics",all,review,news));
    } else if(id==="tide"){
      const priority=counts.review?review:counts.unread?news:all;
      const tools=div("queue",text("small","TIDAL / 01　　潮汐观测站"),priority,
        div("signals",...[all,review,news].filter(x=>x!==priority)));
      const graphic=div("beacon",signal(),stamp);
      const brief=btn("digest",ctx.openBrief,text("b","简报 ↗"),
        text("span",ctx.brief.map(t=>t.kind+" / "+t.title).join("　　 •　　 ")||"没有未读简报"));
      shell.append(div("console",tools,graphic),brief,div("pair",agenda,dates));
    } else {
      const series=days.slice(0,7);
      const max=Math.max(60,...series.map(d=>d.minutes));
      const chart=div("week");
      for(const d of series){
        const bar=el("i");
        bar.style.height=Math.max(2,100*d.minutes/max)+"%";
        const label=d.minutes?Math.round(d.minutes/6)/10+"h":d.load.split(" · ")[0];
        const day=btn("station",()=>ctx.openCapacity(d.date),text("b",label),div("track",bar),
          text("span",d.weekday+"　"+d.date.slice(5).replace("-",".")));
        day.title=d.date+" · "+d.load;
        chart.append(day);
      }
      if(!series.length)chart.append(btn("empty",ctx.openPlanner||ctx.openCalendar,ctx.openPlanner?"暂无负荷记录　进入任务排程 ↗":"暂无负荷记录　查看日历 ↗"));
      shell.append(div("radio",div("title",text("small","FARWAVE　/　远岸电台"),stamp,
        btn("tune",ctx.openPlanner||tab("week"),ctx.openPlanner?"七日负荷　→　任务排程":"七日负荷　→　近七天")),ribbons()),
        chart,div("pair",agenda,dates),div("metrics",all,review,news));
    }
    root.append(shell);
  }
  NoticeTheme.registerHome("garden",(r,c)=>render(r,c,"garden"));
  NoticeTheme.registerHome("tide",(r,c)=>render(r,c,"tide"));
  NoticeTheme.registerHome("farwave",(r,c)=>render(r,c,"farwave"));
  window.NoticeMotion?.register(".ed-landscape");
  window.NoticeMotion?.register(".ed-beacon");
  window.NoticeMotion?.register(".ed-radio");
})();
