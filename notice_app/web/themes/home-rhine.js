// Exploded axonometric study for the daily focus. The guides and the solid layers share one projection.
(() => {
  "use strict";
  const NS="http://www.w3.org/2000/svg";
  let plate;
  function makePlate(){
    const svg=document.createElementNS(NS,"svg");
    svg.setAttribute("viewBox","0 0 576 466");
    svg.setAttribute("aria-hidden","true");
    svg.setAttribute("class","hr-model");
    const black="#101815",green="#bfeb49",orange="#fb8b14",white="#fffffc";
    let layer=svg;
    function group(name){
      layer=document.createElementNS(NS,"g");
      layer.setAttribute("class","hr-"+name);
      svg.append(layer);
    }
    const node=(name,attrs)=>{
      const n=document.createElementNS(NS,name);
      for(const [k,v] of Object.entries(attrs)) n.setAttribute(k,v);
      layer.append(n);
      return n;
    };
    const path=(d,stroke=black,width=1,fill="none",extra={})=>
      node("path",{d,fill,stroke,"stroke-width":width,"stroke-linejoin":"round",...extra});
    const shape=(points,fill,stroke,width=.8)=>path("M"+points.join("L")+"Z",stroke,width,fill);
    const point=(x,y,z)=>[286+(x-y)*33,265+(x+y)*15.5-z*36];
    function slab(x,y,z,size,height,colors,edge=white,width=.8){
      const ring=h=>[[x,y],[x+size,y],[x+size,y+size],[x,y+size]].map(([a,b])=>point(a,b,h));
      const t=ring(z+height),b=ring(z);
      shape([t[1],b[1],b[2],t[2]],colors[1],edge,width);
      shape([t[2],b[2],b[3],t[3]],colors[2],edge,width);
      shape(t,colors[0],edge,width);
    }
    // Registration field and the through axes of the assembly.
    let grid="",dots="";
    for(let n=-7;n<=7;n++){
      grid+="M"+point(n,-8,.4)+"L"+point(n,8,.4)+"M"+point(-8,n,.4)+"L"+point(8,n,.4);
      for(let y=-6;y<=6;y++)dots+="M"+point(n,y,.4)+"h1.7";
    }
    path(grid,"#fff",1);
    path(dots,"#aeb2aa",1.5);
    path("M286 4V462 M13 249H560","#abb0a7",.9,"none",{"stroke-dasharray":"3 5"});
    const cross=(x,y,r=6)=>path("M"+(x-r)+" "+y+"h"+2*r+"M"+x+" "+(y-r)+"v"+2*r,black,1.2);
    cross(43,79);cross(529,397);cross(43,397);cross(529,79);
    for (const [x,y] of [[-2.5,-2.5],[2.5,-2.5],[-2.5,2.5],[2.5,2.5]])
      path("M"+point(x,y,-2.6)+"L"+point(x,y,4.65),"#797e75",.95,"none",{"stroke-dasharray":"5 4"});
    const glass=["#ffffffa1","#d7d9cf","#fdfdf7"];
    group("foot");
    slab(-2.85,-2.85,-2.38,5.7,.13,glass,"#858a80");
    group("core");
    slab(-2.69,-2.69,-1.91,5.38,.25,[black,black,"#444b46"],black);
    for(let i=0;i<4;i++){
      const l=point(-2.65,1.45+i*.22,-1.65),r=point(-1.96,1.45+i*.22,-1.65);
      path("M"+l+"L"+r,green,2.3);
    }
    group("film");
    slab(-2.82,-2.82,-1.25,5.64,.12,glass,black);
    group("pad");
    slab(-2.34,-2.34,-.66,4.68,.075,[green,"#86a939","#abc938"],"#72901b",.7);
    path("M209 323l77 36 77-37",white,1.4,"none",{class:"hr-pulse",opacity:0});
    const charcoal=["#28302d","#0b100f","#171e1c"];
    const pearl=["#ffffff","#d5d6ce","#eeefe8"];
    // Deliberate gaps expose the three construction levels.
    for(let k=0;k<3;k++){
      group("tier-"+k);
      for(let i=0;i<4;i++)for(let j=0;j<4;j++){
        if(k===2 && ((i===3 && j>0)||i===2 && j===2))continue;
        if(k===1 && i===3 && j===2)continue;
        const pale=(k===1&&i===1&&j===3)||(k===2&&i===0&&j===2);
        const lime=k===0&&i===3&&j===0;
        const dark=!(pale||lime);
        slab(i-2,j-2,k*1.03,.985,.985, pale?pearl:lime?[green,"#98b632","#abcc35"]:charcoal,dark?"#e8ebe2":"#676e62",.7);
      }
    }
    // One foreground element is lifted free, with its old position still traced.
    const ghost=z=>[[1,1],[2,1],[2,2],[1,2],[1,1]].map(([x,y])=>point(x,y,z));
    let outline="";
    for(const z of [2.06,3.06])outline+="M"+ghost(z).join("L");
    for(let i=0;i<4;i++)outline+="M"+ghost(2.06)[i]+"L"+ghost(3.06)[i];
    path(outline,"#e6edd9",.8,"none",{"stroke-dasharray":"3 3"});
    group("module");
    slab(2.75,.44,2.73,1.04,1.04,[green,"#a6ca36","#b5dd40"],black,1.15);
    group("probe");
    path("M398 177l67 -39h63",black,1,"none",{class:"hr-lead"});
    shape([[525,134],[532,134],[532,141],[525,141]],black,black);
    path("M388 183v-10h10M411 173h10v10M421 200v10h-10M398 210h-10v-10",orange,3,"none",{class:"hr-target"});
    group("lid");
    slab(-2.5,-2.5,4.06,5,.09,["#ffffffb0","#edece9","#fff"],"#787e78");
    path("M286 74l97 45-97 46-97-46Z",white,1.8);
    // A pair of offset, interlocking marks on the cover.
    path("M268 112l21 12c22 13 43-1 25-10-5-3-13-4-20-1m10 12-21-12c-22-13-43 1-25 10 5 3 13 4 20 1",black,3.5);
    path("M120 117H50v85",black,.9);
    path("M111 109h16v16h-16z",orange,4,"#ffffffc9");
    group("rule");
    path("M83 269v57h76M453 307h62v-26","#697269",1);
    path("M76 261h14v14H76Z",black,1.4);
    let ticks="";
    for(let i=0;i<27;i++)ticks+="M546 "+(178+i*5)+"h"+(i%5===0?11:4);
    path(ticks,black,.87);
    path("M537 178h17",orange,2,"none",{class:"hr-pointer",opacity:0});
    return svg;
  }
  window.NoticeMotion?.register(".hr-model",(svg,light)=>{
    const item=name=>svg.querySelector(".hr-"+name);
    const module=item("module"), target=item("target"), lead=item("lead");
    const origin=lead.getAttribute("d");
    const ease=value=>{
      const v=Math.min(1,Math.max(0,value));
      return v*v*(3-2*v);
    };
    // Travel above the vacant cell before descending. Retrace the same axes on release.
    return {
      draw(t){
        const phase=t%15, h=Math.sin(t*Math.PI/3.75);
        const slide=light?0:ease((phase-2)/2.8)-ease((phase-9.1)/2.8);
        const lock=light?0:ease((phase-4.8)/1.4)-ease((phase-7.7)/1.4);
        const x=-43.23*slide, y=-34.8*slide+25.1*lock-4*h*(1-slide);
        module.setAttribute("transform","translate("+x+" "+y+") translate(362 214) scale("+(1-.056*lock)+") translate(-362 -214)");
        target.setAttribute("transform","translate("+(x-42)+" "+(y+22)+") translate(404 192) scale("+(2.18-.25*lock)+") translate(-404 -192)");
        target.setAttribute("stroke-width","1.25");
        lead.setAttribute("d","M"+(398+x)+" "+(179+y)+"L465 138H528");
      },
      reset(){
        module.removeAttribute("transform");
        target.removeAttribute("transform");
        target.setAttribute("stroke-width",3);
        lead.setAttribute("d",origin);
      }
    };
  });
  NoticeTheme.registerHome("rhine",function(root,ctx){
    const {el,now,today,counts,stars,brief,options}=ctx;
    const pad=n=>String(n).padStart(2,"0");
    const box=(name,...kids)=>el("div",{class:"hr-"+name},kids);
    const text=(...kids)=>el("span",{},kids);
    const button=(name,label,fn,...kids)=>{
      const b=el("button",{class:"hr-"+name,type:"button","aria-label":label,title:label},kids);
      b.onclick=fn;
      return b;
    };
    function arrow(rot=0){
      const icon=document.createElementNS(NS,"svg"),p=document.createElementNS(NS,"path");
      icon.setAttribute("viewBox","0 0 24 24");
      icon.setAttribute("aria-hidden","true");
      p.setAttribute("d","M4 20 20 4M5 4H20V19");
      p.setAttribute("transform","rotate("+rot+" 12 12)");
      icon.append(p);
      return icon;
    }
    const mn=now.getMonth()+1,day=now.getDate();
    const names=["SUNDAY","MONDAY","TUESDAY","WEDNESDAY","THURSDAY","FRIDAY","SATURDAY"];
    const stamp=button("date","打开日历",ctx.openCalendar,
      box("weekday",text(names[now.getDay()]),text(now.getFullYear())),
      box("numbers",pad(mn),el("i"),pad(day)),
      box("scale",el("i")));
    const dmax=new Date(now.getFullYear(),mn,0).getDate();
    stamp.style.setProperty("--elapsed",(day-1)/(dmax-1)*100+"%");
    const counters=box("metrics",...[["today","今日安排"],["all","全部待办"],["review","待确认"]].map(([id,label],n)=>
      button("metric",label+" "+counts[id]+" 项",()=>ctx.openTab(id),
        el("i"),text(label),el("b",{},pad(counts[id])),arrow())));
    const news=button("brief","查看个人简报与详情",ctx.openBrief,
      box("subhead","个人简报",el("b",{},pad(counts.unread)),arrow(90)),
      brief.length?brief.map(item=>box("note",el("small",{},item.kind),text(item.title))):
        box("quiet","暂无未读简报"));
    const rail=box("rail",stamp,counters,news);
    const canvas=box("art",(plate ||= makePlate()).cloneNode(true));
    const body=box("copy");
    const seq=text();
    body.setAttribute("aria-live","polite");
    const move=delta=>{
      const idx=today.findIndex(t=>t.id===options.rhTask);
      const active=idx===-1?0:idx;
      const i=today.length?(active+delta+today.length)%today.length:0;
      const t=today[i];
      options.rhTask=t?.id;
      seq.textContent=pad(t?i+1:0)+" / "+pad(today.length);
      const title=t?t.title:"今日暂无安排";
      const parts=title.split(/\s+·\s+/);
      const h=el("h1",{title},parts.length===2&&parts.every(p=>p.length<=12)?[parts[0],el("br"),parts[1]]:title);
      if(title.length>22)h.className="long";
      const meta=t?[t.time,t.category,t.location].filter(Boolean):["查看未来七天的安排"];
      const go=button("open",t?"查看任务 "+title:"查看近七天",t?()=>ctx.openTask(t.id):()=>ctx.openTab("week"),
        t?"查看任务":"近七天",arrow());
      body.replaceChildren(
        box("tag",el("i"),"今日焦点",el("small",{},"DAILY FOCUS")),
        h,box("meta",meta.map(label=>text(label))),
        box("actions",go,button("plan","进入时间沙盘",ctx.openPlanner,"时间沙盘",arrow())));
    };
    move(0);
    const page=box("pages",today.length>1&&button("switch","上一项",()=>move(-1),arrow(225)),seq,
      today.length>1&&button("switch","下一项",()=>move(1),arrow(45)));
    const hero=box("hero",body,canvas,page);
    const pinned=box("pinned",button("subhead","查看全部重大事项",ctx.openStars,"重大事项",el("small",{},"PRIORITY"),arrow()));
    const cards=box("stars");
    if(!stars.length)cards.append(button("empty","前往任务清单",()=>ctx.openTab("all"),"在任务清单添加星标，即可查看倒计时",arrow()));
    for(const item of stars.slice(0,2)){
      const dist=item.days>0&&item.days<1000?"D−"+pad(item.days):item.clock;
      cards.append(button("star",item.title+" · "+item.clock,()=>ctx.openTask(item.id),
        box("name",el("strong",{},item.title),el("small",{},item.date)),
        el("b",{class:dist.length>5?"long":""},dist)));
    }
    pinned.append(cards);
    root.append(el("div",{class:"home-rhine"},rail,box("main",hero,pinned)));
  });
})();
