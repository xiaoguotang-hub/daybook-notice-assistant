// Orbit · orthographic halftone globe, occluded satellites and a stationary light.
(() => {
  "use strict";
  const tau=2*Math.PI, lime="#cff95e", stone="#89948a", r=172, tilt=-.35;
  let sphere;
  function globe(){
    // One transparent tile for the visible hemisphere. No per-frame point objects or DOM nodes.
    const tile=document.createElement("canvas");
    const size=tile.width=tile.height=700, mid=size/2;
    const ctx=tile.getContext("2d"), image=ctx.createImageData(size,size);
    const data=image.data, points=[];
    for(let j=-66;j<=66;j++){
      const lat=j*Math.PI/134, cos=Math.cos(lat), s=Math.sin(lat);
      const steps=Math.ceil(cos*tau*42);
      for(let k=0;k<steps;k++){
        const lon=tau*k/steps;
        points.push(cos*Math.sin(lon),cos*Math.cos(lon),s,.87+.1*Math.cos(32*lat));
      }
    }
    const xyz=new Float32Array(points);
    let angle;
    return function paint(a){
      if (angle===a) return tile;
      angle=a;
      const sin=Math.sin(a),cos=Math.cos(a);
      data.fill(0);
      for(let i=0;i<xyz.length;i+=4){
        const depth=xyz[i+1]*cos-xyz[i]*sin;
        const z=depth*.9511-xyz[i+2]*.309;
        if(z<0)continue;
        const x=xyz[i]*cos+xyz[i+1]*sin, y=xyz[i+2]*.9511+depth*.309;
        const light=Math.max(0,.27-.68*x-.73*y+.11*z);
        const ink=Math.min(1,light*xyz[i+3]+.068*(1-z));
        const radius=(.42+ink*1.35)*(.7+z*.37)*2, shade=ink*12;
        const cx=mid+2*r*x-.5,cy=mid+2*r*y-.5;
        // Antialiased discs, cropped to the small box around each sample.
        const edge=radius+.5, edge2=edge*edge;
        for(let row=Math.ceil(cy-edge);row<=cy+edge;row++){
          const dy2=(row-cy)*(row-cy);
          for(let col=Math.ceil(cx-edge);col<=cx+edge;col++){
            const d2=dy2+(col-cx)*(col-cx);
            if (d2>=edge2) continue;
            const off=(row*size+col)*4, alpha=255*Math.min(1,edge-Math.sqrt(d2));
            if(data[off+3]>=alpha) continue;
            data[off]=56+shade*13; data[off+1]=74+shade*15; data[off+2]=51+shade*5; data[off+3]=alpha;
          }
        }
      }
      ctx.putImageData(image,0,0);
      return tile;
    };
  }

  function orrery(canvas, light){
    const c=canvas.getContext("2d");
    if(!c) return {};
    sphere ||= globe();
    function dot(x,y,r,color) {
      c.fillStyle=color;c.beginPath();c.arc(x,y,r,0,tau);c.fill();
    }
    function line(points,color,width=1,dash=[]) {
      c.strokeStyle=color; c.lineWidth=width; c.setLineDash(dash); c.beginPath();
      points.forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));c.stroke();
    }
    function arc(rx,ry,angle,start,end,color,width=1,dash=[]) {
      c.strokeStyle=color; c.lineWidth=width; c.setLineDash(dash); c.beginPath();
      c.ellipse(0,0,rx,ry,angle,start,end);c.stroke();
    }
    function flake(x,y,r,color) {
      c.fillStyle=color;
      c.beginPath();c.moveTo(x-r,y);c.quadraticCurveTo(x,y,x,y-r);
      c.quadraticCurveTo(x,y,x+r,y);c.quadraticCurveTo(x,y,x,y+r);
      c.quadraticCurveTo(x,y,x-r,y);c.fill();
    }
    const stars=new Path2D(), white=new Path2D(), marks=new Path2D(), ticks=new Path2D();
    let seed=41;
    const random=()=>((seed=(seed*16807)%2147483647)/2147483647);
    for(let i=0;i<190;i++){
      const x=15+785*random(),y=22+455*random();
      if(y<344||x<455){
        const p=i%5?stars:white, radius=.35+.8*random();
        p.moveTo(x+radius,y);p.arc(x,y,radius,0,tau);
      }
    }
    for(let i=0;i<180;i++){
      const a=tau*i/180;
      if(a<1.59||a>5.99||(a>3.8&&a<4.2))continue;
      const d=i%5?225:231,p=i%5?ticks:marks;
      p.moveTo(222*Math.cos(a),222*Math.sin(a));p.lineTo(d*Math.cos(a),d*Math.sin(a));
    }
    const lights=c.createRadialGradient(-131,-126,4,-131,-126,306);
    lights.addColorStop(0,"#5e7639");lights.addColorStop(.47,"#232f1e");lights.addColorStop(1,"#111512");
    function draw(t){
      c.setTransform(2,0,0,2,0,0);
      c.clearRect(0,0,810,510);
      c.fillStyle="#515952";c.fill(stars);
      c.fillStyle="#a6b5a6";c.fill(white);
      c.translate(368,240);
      line([[-352,0],[377,0]],"#475048",.7,[2,6]);
      line([[0,-233],[0,244]],"#475048",.7,[2,6]);
      arc(210,210,0,0,tau,"#383f3a",.8,[2,6]);
      c.save();
      c.rotate(t*tau/180);
      arc(222,222,0,1.6,3.8,"#495249",.8);
      arc(222,222,0,4.2,5.99,"#495249",.8);
      c.lineWidth=1; c.strokeStyle="#556058";c.stroke(ticks);
      c.strokeStyle=stone;c.stroke(marks);
      c.restore();
      arc(268,104,.69,2.16,5.34,"#596357",.9,[3,5]);
      const bob=3*Math.sin(t*tau/12);
      c.save();
      c.translate(0,bob);
      c.rotate(tilt);
      const a=.84+t*tau/24, b=2.46+t*tau/39;
      function satellites(front){
        if ((Math.sin(a)>=0)===front) {
          c.save();
          c.translate(359*Math.cos(a),92*Math.sin(a));
          const k=.91+.13*Math.sin(a);
          dot(0,0,16*k,"#111412");arc(15*k,15*k,0,0,tau,lime,.85);dot(0,0,9*k,lime);
          c.restore();
        }
        if ((Math.sin(b)>=0)===front) {
          const x=329*Math.cos(b),y=78*Math.sin(b);
          dot(x,y,10,"#a9b5a9");dot(x+4,y+2,9,"#242a26");
        }
      }
      arc(359,92,0,Math.PI,tau,"#95a880",1);
      arc(342,84,0,Math.PI,tau,"#6a765e",.85);
      arc(302,70,0,Math.PI,tau,"#515948",.75);
      satellites(false);
      dot(0,0,r,lights);
      c.drawImage(sphere(light?0:t*tau/70),-175,-175,350,350);
      arc(r,r,0,0,tau,"#586450",.9);
      arc(r,r,0,2.55,5.5,lime,1.6);
      arc(177,177,0,3.3,4.82,"#9fbd74",.75);
      arc(177,177,0,4.85,5.55,lime,2);
      arc(359,92,0,0,Math.PI,lime,1.55);
      arc(342,84,0,0,Math.PI,"#a6b685",.85);
      arc(329,78,0,.45,2.88,"#88966b",3.2,[1,4]);
      arc(302,70,0,0,Math.PI,"#788465",1);
      arc(302,70,0,1.91,2.52,lime,3);
      dot(-359,0,4,lime); dot(342,0,3,lime);
      satellites(true);
      c.restore();
      flake(-250,-90,10+1.8*Math.sin(t*1.5),"#edf4ea");
      flake(-270,-75,4+Math.sin(t*1.3),lime);
      flake(264,-166,5+1.4*Math.sin(t*.95),"#d1ddb6");
      flake(-104,213,4+Math.sin(t*1.75),"#dbecbf");
      line([[65,112+bob],[103,150],[130,150]],stone,1);
      dot(65,112+bob,4,"#111412");dot(65,112+bob,2,lime);
      const signal=t%(canvas.dataset.soon==="true"?4:10);
      if (canvas.dataset.pinned==="true" && signal>0 && signal<2) {
        const s=signal*.75;
        dot(s<1?65+s*38:103+(s-1)*54,s<1?112+bob+s*(38-bob):150,1.8,lime);
      }
    }
    return {draw,reset:()=>draw(0)};
  }
  function planet(star){
    const canvas=document.createElement("canvas");
    canvas.width=1620;canvas.height=1020;
    canvas.setAttribute("aria-hidden","true");
    canvas.dataset.soon=String(!!star?.soon);
    canvas.dataset.pinned=String(!!star);
    orrery(canvas,true).draw?.(0);
    return canvas;
  }
  window.NoticeMotion?.register(".oh-sky canvas",orrery);
  NoticeTheme.registerHome("orbit",(root,ctx)=>{
    const {el,today,counts,stars,now}=ctx, pad=n=>String(n).padStart(2,"0");
    const box=(name,...nodes)=>el("div",{class:"oh-"+name},nodes);
    const btn=(name,label,action,...nodes)=>{
      const b=el("button",{class:"oh-"+name,type:"button","aria-label":label,title:label},nodes);
      b.onclick=action;return b;
    };
    const arrow=()=>el("span",{class:"oh-arrow","aria-hidden":"true"},"↗");
    const weekday="星期"+"日一二三四五六"[now.getDay()];
    const m=pad(now.getMonth()+1), d=pad(now.getDate());
    const date=btn("date",now.getFullYear()+" 年 "+m+" 月 "+d+" 日，打开日历",ctx.openCalendar,
      box("stamp",el("i"),now.getFullYear(),"　"+weekday,arrow()),
      box("figures",el("span",{},m),el("i"),el("b",{},d)));
    const agenda=box("agenda",btn("title","查看今天的全部安排",()=>ctx.openTab("today"),
      "今日安排",el("b",{},pad(counts.today)),arrow()));
    for(const t of today.slice(0,3)){
      const info=[t.category,t.location].filter(Boolean).join("  ·  ");
      agenda.append(btn("task",[t.time,t.title,info].filter(Boolean).join(" · "),()=>ctx.openTask(t.id),
        el("time",{},t.time),box("subject",el("strong",{},t.title),info&&el("small",{},info)),arrow()));
    }
    if(!today.length)agenda.append(btn("empty","打开时间沙盘",ctx.openPlanner,
      el("span",{},"今天暂无安排"),"规划时间",arrow()));
    if(today.length>3)agenda.append(btn("more","查看全部今日安排",()=>ctx.openTab("today"),"还有 "+(today.length-3)+" 项",arrow()));
    const sky=box("sky",planet(stars[0])), star=stars[0], spot=box("spot");
    spot.append(btn("pin","查看全部星标事项",ctx.openStars,el("span",{"aria-hidden":"true"},"✦"),
      "重要倒计时",el("small",{},pad(stars.length)),arrow()));
    if(star){
      const n=/^还有\s*(\d+)\s*天$/.exec(star.clock);
      const clock=n?"D−"+pad(n[1]):star.clock;
      spot.append(btn("focus",[star.title,star.clock,star.date].join(" · "),()=>ctx.openTask(star.id),
        box("readout"+(clock.length>6?" oh-long":""),clock),
        el("strong",{},star.title),el("small",{},star.date)));
    }else{
      spot.append(btn("none","打开清单，给重要事项加星标",()=>ctx.openTab("all"),"给重要事项加星标",arrow()));
    }
    sky.append(spot);
    const metrics=box("metrics");
    for(const [key,name] of [["all","全部待办"],["review","待确认"],["unread","未读简报"]]){
      metrics.append(btn("metric",name+" "+counts[key]+" 项",key==="unread"?ctx.openBrief:()=>ctx.openTab(key),
        box("metricTitle",name,arrow()),el("b",{},pad(counts[key]))));
    }
    const days=ctx.days.slice(0,7),peak=Math.max(1,...days.map(t=>t.minutes));
    const graph=box("graph");
    for(const [i,t] of days.entries()){
      const bar=el("i");
      bar.style.setProperty("--height",100*t.minutes/peak+"%");
      graph.append(btn("bar",[t.date,t.weekday,t.load,t.weather].join(" · "),()=>ctx.openCapacity(t.date),
        el("small",{},t.load.split(" · ")[0].replace(/\s+/g,"")),box("track",bar),el("span",{},i?t.weekday:"今天")));
    }
    const forecast=box("forecast",btn("week","打开时间沙盘",ctx.openPlanner,
      el("strong",{},days.length===7?"七日负荷":"任务负荷"),el("small",{},"时间沙盘",arrow())),
      days.length?graph:btn("empty","查看近七天的任务",()=>ctx.openTab("week"),"近七天 "+counts.week+" 项",arrow()));
    root.append(el("section",{class:"home-orbit","aria-label":"今日概览"},box("today",date,agenda),sky,metrics,forecast));
  });
})();

