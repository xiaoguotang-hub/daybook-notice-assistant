// Tidal station. Each weekly track measures open entries, not hours.
NoticeTheme.register("tide", (root,ctx) => {
  "use strict";
  const {el,date,today,stars}=ctx;
  const year=date.getFullYear(), month=date.getMonth(), day=date.getDate();
  const at=n=>new Date(year,month,n,12);
  const pad=n=>String(n).padStart(2,"0");
  const isToday=d=>d.toDateString()===today.toDateString();
  const label=d=>(month+1)+"月"+d+"日";
  const weekday=d=>"周"+"日一二三四五六"[d.getDay()];
  const box=(key,...children)=>el("div",{class:"td-"+key},...children);
  const text=(...args)=>el("span",{},...args);
  const bold=s=>el("b",{},s);
  const small=s=>el("small",{},s);
  function button(key,action,attrs,...children) {
    const b=el("button",{type:"button",class:"td-"+key,...attrs},...children);
    b.addEventListener("click",action);
    return b;
  }
  const openSelected=()=>ctx.openDay(date);
  const count=new Date(year,month+1,0).getDate();
  const days=Array.from({length:count},(_,i)=>ctx.entries(at(i+1)));
  const list=days[day-1], first=(at(1).getDay()+6)%7;
  const rows=Math.ceil((first+days.length)/7);
  const totals=ctx.taskStats(days.flat());
  const nav=box("nav",
    button("move",()=>ctx.shiftMonth(-1),{"aria-label":"上个月",disabled:year===1900 && month===0},"←"),
    button("today",()=>ctx.pick(today),{},"今天"),
    button("move",()=>ctx.shiftMonth(1),{"aria-label":"下个月",disabled:year===2199 && month===11},"→"));
  const monthNames="JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(" ");
  const heading=box("header",
    button("month",()=>ctx.chooseMonth(),{title:"选择年月","aria-label":year+"年"+(month+1)+"月，选择年月"},
      bold(pad(month+1)),text(year+" ↗",small(monthNames[month]))),
    box("stats",text("本月 ",bold(totals.total)," 项"),text("已完成 ",bold(totals.done)," 项")),nav);
  const board=box("board",heading,
    box("labels",small("W"),...[..."一二三四五六日"].map(name=>text("周"+name))));
  const tracks=box("tracks");
  for (let w=0;w<rows;w++) {
    const track=box("track",small(pad(w+1)));
    for(let col=0;col<7;col++){
      const n=w*7+col-first+1;
      if(n<1 || n>days.length) {
        track.append(el("i",{class:"td-out","aria-hidden":"true"}));
        continue;
      }
      const d=at(n), entries=days[n-1], current=isToday(d);
      const pending=entries.filter(item=>!item.done).length;
      const important=entries.some(item=>item.task.starred&&!item.done);
      const caption=label(n)+" "+weekday(d)+"，"+entries.length+" 条安排，待办 "+pending+" 条"+(important?"，含重要事项":"");
      const meter=box("meter",...Array.from({length:6},(_,i)=>el("i",{class:i<pending?"td-on":""})));
      const flag=pending?String(pending):entries.length?"✓":"";
      const cell=button("day",()=>ctx.pick(d),{
        title:caption,"aria-label":"选择 "+caption,"aria-current":current?"date":null,
        "aria-pressed":String(n===day),"data-quiet":!entries.length?"":null
      },text(bold(pad(n)),important&&el("i",{class:"td-star"}),small(current?"今天":"")),
      box("level",meter,small(flag)));
      track.append(cell);
    }
    tracks.append(track);
  }
  board.append(tracks,box("key",text(el("i",{class:"td-power"}),"待办数量"),text("✓ 已完成"),text(el("i",{class:"td-star"}),"重要"),
    button("expand",openSelected,{},"展开 "+label(day)+" ↗")));

  // Split the waveform into narrow shutters so the sweep follows its envelope.
  const wave=box("wave");
  wave.setAttribute("aria-hidden","true");
  for(let i=0;i<29;i++) {
    const x=i/28;
    const height=12+80*Math.pow(Math.sin(Math.PI*x),2)*(.82+.18*Math.cos(6*Math.PI*x));
    const bar=el("i");
    bar.style.height=height+"%";
    bar.style.setProperty("--td-delay",i*24+"ms");
    wave.append(bar);
  }
  const poster=box("poster",wave,button("plate",openSelected,{"aria-label":"查看"+label(day)+"安排"},
    text(year+" / "+pad(month+1)+"　"+weekday(date)),bold(pad(day)),small(isToday(date)?"今天　↗":"当日安排　↗")));
  const agenda=box("agenda",button("section",openSelected,{},text(isToday(date)?"今日安排":"当日安排"),bold(pad(list.length)),"↗"));
  const kinds={due:"截止",event:"日程",plan:"计划",review:"待确认"};
  for(const entry of list.slice(0,3)){
    const {task,clock,done,kind,location}=entry;
    agenda.append(button("item",()=>ctx.openTask(task.id),{title:entry.label,"aria-label":entry.label},
      bold(clock||kinds[kind]||"待定"),
      text(el(done?"s":"span",{},task.title),location&&small(location)), done?"✓":task.starred?el("i",{class:"td-star"}):""));
  }
  if(!list.length)agenda.append(box("blank","当天暂无安排"));
  if(list.length>3)agenda.append(button("more",openSelected,{},"另有 "+(list.length-3)+" 条，查看全部 ↗"));
  const pinned=box("pinned",button("section",()=>ctx.openStars(),{},el("i",{class:"td-star"}),text("重要倒计时"),bold(pad(stars.length)),"↗"));
  for(const {task,date:when,clock} of stars.slice(0,2)){
    const info=[task.title,when,clock].filter(Boolean).join(" · ");
    pinned.append(button("countdown",()=>ctx.openTask(task.id),{title:info,"aria-label":info},
      text(task.title,small(when)),bold(clock)));
  }
  if(!stars.length)pinned.append(box("blank","暂无重要倒计时"));
  const consolePanel=el("aside",{class:"td-panel","aria-label":"当日安排和重要倒计时"},poster,agenda,pinned);
  root.append(el("div",{class:"db-tide"},board,consolePanel));
});
window.NoticeMotion?.register(".td-wave");
