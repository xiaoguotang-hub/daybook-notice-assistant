// Each ring segment is a calendar day. Clock precision and completion come from monthEntries.
NoticeTheme.register("orbit", function renderOrbit(root, ctx) {
  "use strict";
  const {date,today,entries,el,options,pick}=ctx;
  const y=date.getFullYear(),m=date.getMonth(),day=date.getDate();
  const dateAt=n=>new Date(y,m,n,12);
  const days=new Date(y,m+1,0).getDate(), pad=n=>String(n).padStart(2,"0");
  const month=Array.from({length:days},(_,i)=>entries(dateAt(i+1)));
  const same=d=>d.toDateString()===today.toDateString();
  const isToday=same(date);
  const box=(name,...children)=>el("div",{class:name},children);
  const btn=(name,label,action,...children)=>{
    const b=el("button",{class:name,type:"button",title:label,"aria-label":label},children);
    b.onclick=action;
    return b;
  };
  function svg(tag,attrs,...nodes){
    const s=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [key,value] of Object.entries(attrs))s.setAttribute(key,String(value));
    s.append(...nodes);return s;
  }
  const paths={
    prev:"M15.5 4.5 8 12l7.5 7.5", next:"M8.5 4.5 16 12l-7.5 7.5",
    jump:"M5 19 18.5 5.5M6 5.5h12.5V18", spark:"M12 0Q14 10 24 12Q14 14 12 24Q10 14 0 12Q10 10 12 0Z",
    grid:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    pin:"M12 22s7.3-7.8 7.3-13A7.3 7.3 0 1 0 4.7 9c0 5.2 7.3 13 7.3 13ZM15 9a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    check:"m4 12 5 5 11-11",round:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0"
  };
  const icon=k=>svg("svg",{viewBox:"0 0 24 24","aria-hidden":"true"},svg("path",{d:paths[k],fill:k==="spark"?"currentColor":"none"}));
  const stepper=(n,unit)=>{
    const label=(n<0?"上":"下")+(unit==="month"?"个月":"一天");
    const b=btn("icon",label,()=>unit==="month"?ctx.shiftMonth(n):pick(dateAt(day+n)),icon(n<0?"prev":"next"));
    b.disabled=n<0?y===1900&&m===0&&(unit==="month"||day===1):y===2199&&m===11&&(unit==="month"||day===31);
    return b;
  };
  const heading=btn("o-monthBtn","选择年月",ctx.chooseMonth,y+" . "+pad(m+1));
  function dayButton(i,cls,...children){
    const d=dateAt(i+1), label=(m+1)+"月"+(i+1)+"日 · "+month[i].length+" 条";
    const b=btn(cls+(day===i+1?" lit":same(d)?" now":""),"选择 "+label,()=>pick(d),children);
    b.setAttribute("aria-pressed",String(day===i+1));
    if(same(d)) b.setAttribute("aria-current","date");
    return b;
  }
  function gridView(){
    const cells=box("matCells",Array.from("一二三四五六日",n=>el("em",{},"周"+n)));
    for(let i=0;i<(dateAt(1).getDay()+6)%7;i++)cells.append(el("div"));
    month.forEach((items,i)=>{
      const marks=items.slice(0,3).map(e=>el("i",{class:e.done?"dim":e.task.starred?"keyed":""}));
      const select=dayButton(i,"cell",el("b",{},pad(i+1)),el("span",{},marks));
      const expand=btn("o-expand","展开"+(m+1)+"月"+(i+1)+"日当天全部事项",()=>ctx.openDay(dateAt(i+1)),"展开");
      cells.append(el("div",{class:"o-cellwrap"},select,expand));
    });
    return box("o-matrix",box("matTitle",heading,stepper(-1,"month"),stepper(1,"month")),cells);
  }
  function dial(){
    const rings=svg("svg",{class:"shell-orbit",viewBox:"-400 -400 800 800","aria-hidden":"true"});
    let layer=rings;
    const grid=box("o-grid"),step=360/days,angle=i=>step*(i+1-Math.ceil(days/2));
    const polar=(r,a)=>[r*Math.cos(a*Math.PI/180),r*Math.sin(a*Math.PI/180)].map(x=>+x.toFixed(3));
    const line=(r,s,a)=>"M"+polar(r,a)+"L"+polar(s,a);
    const arc=(r,a,w)=>"M"+polar(r,a-w*step)+"A"+r+","+r+" 0 0 1 "+polar(r,a+w*step);
    const path=(d,c,w,attrs={})=>layer.append(svg("path",{d,stroke:c,"stroke-width":w,...attrs}));
    const dot=(r,a,size,color)=>{const [cx,cy]=polar(r,a);layer.append(svg("circle",{cx,cy,r:size,fill:color}))};
    const lime="#cff95e";
    rings.dataset.angle=angle(day-1);
    rings.dataset.date=String(+date);
    for(const a of [0,90,180,270])path(line(158,400,a),"#424641",.8,{"stroke-dasharray":"3 6"});
    for(const r of [343,284,273,218,193])rings.append(svg("circle",{r,stroke:r===193?"#717875":"#505752","stroke-width":.8,"stroke-dasharray":r===218?"2 6":"none"}));
    let ticks="",minute="";
    for(let t=0;t<days*10;t++){
      if(t%10===0)ticks+=line(345,360,angle(t/10));
      else minute+=line(345,t%5===0?354:349,angle(t/10));
    }
    layer=svg("g",{class:"orbit-scale"});
    rings.append(layer);
    path(ticks,"#bec2bb",1.5);path(minute,"#6e776c",1);
    const track=svg("g",{class:"orbit-track",transform:"rotate(-31)"},
      svg("ellipse",{rx:422,ry:157,stroke:"#858e7e",opacity:.56,"stroke-width":1}),
      svg("path",{class:"orbit-tail",stroke:lime,"stroke-width":1.3,opacity:.68}),
      svg("circle",{class:"orbit-satellite",cx:422,r:4,fill:lime}),
      svg("circle",{class:"orbit-moon",cx:-422,r:3,fill:"#dae2d8"}));
    rings.append(track,svg("path",{class:"orbit-second",d:"M0 -366V-382",stroke:lime,"stroke-width":1.5,opacity:0}));
    layer=rings;
    month.forEach((items,i)=>{
      const a=angle(i),n=items.length,active=day===i+1,left=items.some(e=>!e.done),star=items.some(e=>!e.done&&e.task.starred);
      const c=active?lime:left?(star?"#ffc574":"#e0e8df"):"#888f89";
      path(arc(266,a,.43),"#353c39",5);
      for(let j=0;j<Math.min(3,n);j++)path(arc(265-11*j,a,.39),c,6.2);
      if(n>3)dot(232,a,3,c);
      if(star){
        const [x,y]=polar(n>=3?214:234,a);
        rings.append(svg("path",{d:paths.spark,transform:"translate("+(x-10)+" "+(y-10)+") scale(.84)",fill:"#ffc574"}));
      }
      if(active){
        layer=svg("g",{class:"orbit-marker"});
        rings.append(layer);
        path(arc(345,a,.4),lime,3.75);path(line(189,star?202:222,a),lime,1.45);
        dot(192,a,4.2,lime);path(line(355,392,a),lime,1.4);dot(392,a,3,lime);
        layer=rings;
      }
      const [x,py]=polar(313,a);
      const b=dayButton(i,"tick "+(left?"future":n?"past":"empty"),pad(i+1));
      b.style.left=(50+x/8)+"%";b.style.top=(50+py/8)+"%";
      grid.append(b);
    });
    const weekday=["SUNDAY","MONDAY","TUESDAY","WEDNESDAY","THURSDAY","FRIDAY","SATURDAY"][date.getDay()];
    return box("o-orbit",rings,grid,box("heart",box("month",stepper(-1,"month"),heading,stepper(1,"month")),
      el("span",{class:"o-focusDay","aria-hidden":"true"},pad(day)),el("span",{class:"o-dow"},weekday)));
  }
  const key=box("key",el("span",{},el("b"),"有安排"),el("span",{},icon("spark"),"重要"),el("span",{},el("b"),"已完成"));
  const view=options.matrix?"轨道视图":"网格视图";
  const space=box("space",options.matrix?gridView():dial(),box("corners",Array.from({length:4},()=>el("i"))),key,
    btn("o-switch",view,()=>{options.matrix=!options.matrix;ctx.redraw()},icon(options.matrix?"round":"grid"),view));
  const nav=box("daynav",box("",el("span",{class:"dot"}),el("span",{},pad(m+1)+" / "+pad(day)+"　星期"+"日一二三四五六"[date.getDay()])),
    box("",btn("o-expand","展开"+(m+1)+"月"+day+"日当天全部事项",()=>ctx.openDay(date),"展开"),
      btn("o-todayBtn","回到今天",()=>pick(today),"今天"),stepper(-1,"day"),stepper(1,"day")));
  const items=month[day-1], rows=box("o-agendaRows"),first=items.find(e=>!e.done);
  for(const entry of items){
    const {task,done,category,location,label,clock,kind}=entry;
    const open=()=>ctx.openTask(task.id);
    const row=btn("o-row",label,open,el("i"),el("time",{},clock||({plan:"计划",due:"当日截止",event:"未定时",review:"待核对"}[kind]||"待定")),
      box("",el("b",{},task.title),el("span",{},location&&icon("pin"),location||category)),
      el("em",{},kind==="review"?"待确认":category));
    const canFinish=kind!=="plan" && kind!=="review" && !done && task.user_status==="open";
    const end=canFinish?btn("toggle","完成 "+task.title,ev=>ctx.toggle(ev.currentTarget,entry),icon("check")):
      btn("o-jump",label,open,icon(done?"check":"jump"));
    rows.append(el("article",{class:done?"done":entry===first?"first":""},row,end));
  }
  if(!items.length)rows.append(box("blank","这天暂无安排。"));
  const stars=box("o-stars");
  for(const s of ctx.stars.slice(0,2)){
    const full=s.task.title+" · "+s.clock+" · "+s.date;
    const daysLeft=/^还有\s*(\d+)\s*天$/.exec(s.clock);
    const reading=daysLeft?"D−"+pad(daysLeft[1]):s.clock;
    stars.append(btn("",full,()=>ctx.openTask(s.task.id),
      box("distance"+(reading.length>5?" long":""),reading),el("b",{},s.task.title),el("small",{},s.date),icon("jump")));
  }
  if(!ctx.stars.length)stars.append(box("blank","在任务卡上加星标，即可查看倒计时。"));
  const focus=box("o-focus",btn("o-starslink","查看全部重要事项",ctx.openStars,icon("spark"),"重要倒计时",icon("jump")),stars);
  const aside=el("aside",{},nav,btn("o-agendalink","查看当日全部安排",()=>ctx.openDay(date),isToday?"今日安排":"当日安排",el("sup",{class:"o-count"},pad(items.length))),rows,focus);
  const {total,done}=ctx.taskStats(month.flat());
  const bar=el("i");
  bar.style.setProperty("--progress",Math.round(100*done/(total||1))+"%");
  const stats=box("o-stats",el("span",{},"本月 "+total+" 项"),box("o-footstat","已完成 ",el("strong",{},pad(done))," / "+pad(total),bar));
  root.append(box("db-orbit",box("o-monthly",space,aside),stats));
});

window.NoticeMotion?.register(".shell-orbit",(dial,light)=>{
  const track=dial.querySelector(".orbit-track"), second=dial.querySelector(".orbit-second");
  const star=track.querySelector(".orbit-satellite"), moon=track.querySelector(".orbit-moon");
  const tail=track.querySelector(".orbit-tail"), tau=Math.PI*2;
  const point=a=>[422*Math.cos(a),157*Math.sin(a)];
  function place(node,a){
    const [x,y]=point(a);
    node.setAttribute("cx",x);
    node.setAttribute("cy",y);
  }
  return {
    draw(t){
      const a=t*tau/(light?32:18);
      track.setAttribute("transform","rotate("+(-31+t*3)+")");
      place(star,a);
      place(moon,Math.PI+t*tau/32);
      if (!light) {
        tail.setAttribute("d","M"+point(a-.17)+"A422 157 0 0 1 "+point(a));
        second.setAttribute("transform","rotate("+(Date.now()%60000)*.006+")");
      }
    },
    reset(){
      place(star,0); place(moon,Math.PI);
      track.setAttribute("transform","rotate(-31)");
      tail.removeAttribute("d");
    }
  };
});
