/* 月刊 · 海岬。A layered woodcut, shared by successive issues. */
(() => {
  "use strict";
  const monthNames = "January February March April May June July August September October November December".split(" ");
  const monthCN = "一 二 三 四 五 六 七 八 九 十 十一 十二".split(" ");
  function svg(tag,attrs,...children) {
    const node = document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
    node.append(...children);
    return node;
  }

  let master;
  function print() {
    if (master) return master.cloneNode(true);
    const paper="#f3ecda", ink="#192f2f", coral="#c74027";
    const scene=svg("svg",{viewBox:"-350 0 1400 350",class:"fh-print","aria-hidden":"true",preserveAspectRatio:"none"});
    let layer=scene;
    function group(name) {
      layer=svg("g",{class:name});
      scene.append(layer);
    }
    const path=(d,fill,options={})=>layer.append(svg("path",{d,fill,...options}));
    const strokes=(d,stroke,width,opacity=1)=>path(d,"none",{stroke,"stroke-width":width,opacity});
    let seed=82979;
    const rand=()=> (seed=seed*16807%2147483647)/2147483647;
    const fix=n=>Math.round(n*10)/10;
    // The lower edge of the sun disappears into the water.
    scene.append(svg("rect",{class:"folio-sky",x:-350,y:0,width:1400,height:350,fill:paper}));
    for (let i=0;i<38;i++) scene.append(svg("circle",{class:"folio-star",cx:40+(i*151)%962,cy:9+(i*83)%133,r:i%4?.63:1.1,fill:paper}));
    scene.append(svg("circle",{class:"folio-sun",cx:602,cy:179,r:128,fill:"#d84a2f"}));
    path("M472 169l97 -1 108 1 -106 2zM480 182l118 -1 102 1 -108 2zM526 191l138 -1 58 2 -106 1zM491 199l106 -2 84 2 -125 2z",paper,{opacity:".54",class:"fh-haze"});
    path("M90 121h129l21-3 79 2 25-4 113 3 24 2h-97l-39 3-126-1zM296 109l70 -3 85 4zM660 89l111-2 49 2 -67 2zM692 95l130-2 88 3 -110 1zM96 145l209 -3 -82 3z","#e2cfb0",{class:"fh-cloud"});
    // Interpolated coastlines and the close parallel cuts left by a gouge.
    function ridge(points,fill,line,rough,depth) {
      const coords=[];
      for (let i=1;i<points.length;i++) {
        const [a,b]=points[i-1], [c,d]=points[i];
        for(let x=a;x<c;x+=2) {
          const y=b+(d-b)*(x-a)/(c-a) + rough*(rand()-.5+Math.sin(x*.21)*.4+Math.sin(x*.6)*.15);
          coords.push([x,fix(y)]);
        }
      }
      coords.push(points.at(-1));
      const edge=(n)=>coords.map(([x,y])=> (x-n*2)+" "+fix(y+n*(2.2+Math.sin(x*.023)*.95))).join(" ");
      path("M"+edge(0)+"V355H"+points[0][0]+"Z",fill);
      if(depth) {
        let bands="";
        for(let n=1;n<=depth;n++) bands+="M"+edge(n);
        strokes(bands,line,.7,.66);
      }
    }
    group("folio-terrain");
    ridge([[0,220],[66,207],[93,186],[131,179],[168,164],[185,178],[237,149],[269,160],[291,174],[305,171],[335,182],[354,171],[379,187],[406,185],[456,208],[497,213],[539,227],[666,225],[746,202],[782,180],[896,158],[1051,181]],"#c9bea5",paper,4,5);
    ridge([[0,240],[87,201],[179,167],[215,188],[232,186],[286,203],[330,194],[375,206],[423,216],[463,230],[531,234],[720,228],[779,213],[889,185],[1050,165]],"#99a192",paper,3,5);
    ridge([[0,242],[51,226],[99,219],[147,199],[206,209],[257,204],[286,218],[352,226],[401,240],[1051,243]],"#5b7874","#c8cfb8",4,5);
    path("M-350 231H1050V350H-350Z","#83a49c");
    path("M-350 231H1050V249L812 245 655 251 550 241 275 246 -350 244Z","#a8b9ac");
    path("M-350 296L0 291l112 -12 152 4 135 13 190 5 233 -12 228 -26v87H-350Z","#577f79");
    let foam="",dark="";
    const reflection=["","",""];
    for(let i=0;i<590;i++){
      const x=Math.round(rand()*1345)-350,y=fix(232+rand()*118),length=fix(2+rand()**2*62), delta=fix(.3+(y-231)*rand()*.018);
      const shape="M"+x+" "+y+"l"+length+" -"+delta+" -"+fix(length*.78)+" "+fix(delta*1.66)+"z";
      if (rand()>.43) foam+=shape; else dark+=shape;
    }
    for(let i=0;i<154;i++){
      const y=fix(232+rand()**1.8*117), x=fix(594+(rand()-.5)*(108+(y-232)*1.32));
      const len=fix(rand()*46+1);
      reflection[i%3]+="M"+x+" "+y+"l"+len+" -1 -"+fix(len*.82)+" "+fix(rand()*3+1)+"z";
    }
    path(dark,ink,{opacity:".62",class:"fh-chop"});
    path(foam,paper,{opacity:".78",class:"fh-foam"});
    reflection.forEach((d,i)=>path(d,"#ffe6b6",{class:"fh-light fh-light-"+i}));
    path("M731 237l-48 2 24-1zM667 245l40 -2 -17 3zM621 254l68 -3 -42 4zM602 267l49 -4 -23 4z","#fff2c2",{class:"fh-glint",opacity:0});
    // Left headlands.
    path("M0 232l130 -5 155 5 41 3 -77 2 -78 10 -171 -9z","#53706b");
    path("M0 244l70 -10 52 5 43 10 45 1 26 5 -164 4 -72 10z","#345555");
    path("M0 249l109 3 -69 3 10 5 -50 1z",paper);
    // Low headlands below the dateline.
    path("M-350 232l103 -2 95 7 104 -11 48 -7 94 11 25 11 -73 7 -179 10 -217 7z","#7c9187");
    path("M-350 250l220 -2 110 -14 79 13 66 12 -108 5 -45 16 -322 45z","#365857");
    path("M-350 281l197 -31 72 5 25 7 56 8 -70 17 -81 -2 -199 14z","#1c3939");
    path("M-350 301l88 -23 127 9 44 19 -76 14 -9 30h-174z",ink);
    path("M-312 291l183 -8 -61 7 -37 6zM-120 318l57 -3 55 5zM-300 255l196 -3 -123 8z",paper);
    ridge([[-351,304],[-327,290],[-285,283],[-249,293],[-204,304],[-174,326],[-85,341],[-58,355]],ink,"#859484",4,8);
    // Cutter and its reflection.
    group("fh-boat");
    path("M417 274l44 -2 -9 7h-26zM442 267v-51h1v54zM437 278l21 2 -18 2 -13-2z",ink);
    path("M444 218l16 51 -16 -2zM439 223v47l-28 2z","#fff6dc",{class:"fh-sail"});
    path("M438 238l-4 30 -18 2z","#ddcdb0");
    path("M442 216l-14 4h14z",coral);
    group("fh-wake");
    strokes("M427 285h21m-3 2h11m-26 3h15m-12 6h16m-1 6h12",paper,1.4);

    // Lighthouse, keeper's cottage, and gallery rails.
    group("fh-tower");
    path("M808 70L479 51 485 83Z","#fff4b9",{class:"fh-beam",opacity:0});
    path("M838 175v-25l15-13h63l16 15v23z",paper);
    path("M849 136h68l19 18h-74zM881 139v-16h9v18z",coral);
    path("M858 152h79v5h-79zM878 175v-13h8v13zM905 171v-10h10v10zM845 166v-10h7v10z",ink);
    path("M784 186l9 -106h34l11 109z",ink);
    path("M787 181l9 -98h30l8 100z","#fff6dc");
    path("M814 84l4 98h16l-8 -98z","#a6afa1");
    path("M791 122l2 -21h36l2 21zM787 163l2 -22h44l2 22z",coral);
    path("M790 91l-6-11h51l-6 11zM796 78V59h27v19zM790 60l17-11 3-10 2 10 17 11zM802 179v-12h9v12zM802 135v-7h5v7zM802 99v-6h5v6z",ink);
    path("M799 63h7v12h-7zM809 63h8v12h-8z",paper,{class:"fh-window"});
    strokes("M785 79v-9h49v9m-43-8v9m37-9v9M812 84l2 95M824 84l7 95",ink,1.3);
    // Rough cliff faces. Each group is bounded at the top by its own headland.
    group("folio-terrain");
    ridge([[557,353],[657,291],[705,275],[734,225],[762,212],[767,185],[790,171],[827,171],[850,164],[891,175],[912,158],[953,162],[989,149],[1051,162]],"#3d5851","#ced0ac",5,10);
    ridge([[628,354],[704,310],[745,292],[765,261],[804,231],[847,230],[896,203],[910,180],[957,170],[989,172],[1035,156],[1050,160]],"#263f3e","#9fada0",5,12);
    path("M578 328l33 -8 19 -21 37 -8 32 -31 20 3 -17 16 -13 25 -50 28zM715 251l26 -39 23 -17 -22 33zM768 282l25 -44 50 -7 -39 19zM598 339l62 -32 -24 20 -9 13zM485 345l31 -13 20 5 15 10z",ink);
    let cuts="";
    for (let i=0;i<115;i++){
      const x=655+Math.floor(192*rand()), y=fix(314-(x-655)*.52+rand()*48);
      cuts+="M"+x+" "+y+"l-"+fix(2+rand()*18)+" "+fix(3+rand()*29);
    }
    strokes(cuts,paper,.75,.53);
    ridge([[613,351],[720,322],[753,312],[799,315],[834,287],[906,258],[933,218],[970,210],[981,175],[1051,126]],"#112724","#728178",6,10);
    // The foreground pines are a single silhouette.
    let pines="";
    for(let i=0;i<126;i++){
      const x=923+Math.floor(rand()*142),base=241-(x-923)*.78,h=14+rand()**2*(38+(x-923)*.32);
      const y=base-h;
      for(let j=1;j<=5;j++){
        const half=h*j*.024, baseY=fix(y+j*h*.228);
        pines+="M"+x+" "+fix(y+(j-1)*h*.175)+"L"+fix(x+half)+" "+baseY+" "+fix(x-half)+" "+baseY+"Z";
      }
    }
    path(pines,"#112724");
    group("folio-gulls");
    for(const [x,y,size,tilt] of [[370,83,1.26,-10],[412,99,.75,8],[442,66,.56,-12],[692,131,.65,12],[711,115,.4,-22],[740,125,.36,-14]]) {
      layer.append(svg("g",{class:"folio-bird"},
        svg("g",{transform:"translate("+x+" "+y+") rotate("+tilt+") scale("+size+")"},
          svg("path",{d:"M-18 -5Q-9 -6 0 0Q9 -9 19 -8Q5 -4 0 4Q-7 -2 -18 -5Z",fill:ink}))));
    }
    master=scene;
    return scene.cloneNode(true);
  }

  window.NoticeMotion?.register(".fh-print");
  NoticeTheme.registerHome("folio",function(root,ctx) {
    const {el,now,today,stars,counts}=ctx;
    const block=(name,...content)=>el("div",{class:"fh-"+name},content);
    function button(name,label,action,...content){
      const b=el("button",{type:"button",class:"fh-"+name,title:label,"aria-label":label},content);
      b.addEventListener("click",()=>action());
      return b;
    }
    const arrow=()=>svg("svg",{viewBox:"0 0 24 24",class:"fh-arrow","aria-hidden":"true"},
      svg("path",{d:"M4 20L20 4H6m14 0v14",fill:"none",stroke:"currentColor","stroke-width":1.45}));
    const date=now.getDate(), month=now.getMonth(), year=now.getFullYear();
    const weekday="星期"+"日一二三四五六"[now.getDay()];
    const cover=button("cover",year+" 年 "+(month+1)+" 月 "+date+" 日 "+weekday+"，打开日历",ctx.openCalendar,
      print(),block("dateline",
        block("day",el("b",{},String(date).padStart(2,"0")),el("span",{},weekday)),
        block("month",el("i",{},monthNames[month]),el("span",{},year))),
      el("span",{class:"fh-edition"},monthCN[month]+"月号"));
    const heading=(cn,en,action)=>button("heading",cn,action,el("strong",{},cn),el("i",{},en),arrow());
    const agenda=block("agenda",heading("今日安排","Agenda",()=>ctx.openTab("today")));
    for(const row of today.slice(0,3)) {
      const detail=[row.category,row.location].filter(Boolean).join(" · ");
      agenda.append(button("entry",[row.time,row.title,detail].filter(Boolean).join(" · "),()=>ctx.openTask(row.id),
        el("span",{class:"fh-time"+(/^\d/.test(row.time)?" fh-numeric":"")},row.time),
        block("entry-body",el("strong",{},row.title),detail && el("small",{},detail))));
    }
    if(!today.length)agenda.append(el("p",{},"今天暂无安排"));
    if(today.length>3)agenda.append(button("more","查看今日全部安排",()=>ctx.openTab("today"),"另有 "+(today.length-3)+" 项 →"));
    const priority=block("priority",heading("重要倒计时","Dates",ctx.openStars));
    for(const row of stars.slice(0,3)){
      priority.append(button("date",[row.title,row.date,row.clock].filter(Boolean).join(" · "),()=>ctx.openTask(row.id),
        svg("svg",{viewBox:"0 0 20 20",class:"fh-star","aria-hidden":"true"},
          svg("path",{fill:"currentColor",d:"M10 0Q11 9 20 10Q11 11 10 20Q9 11 0 10Q9 9 10 0"})),
        block("entry-body",el("strong",{},row.title),el("small",{},row.date)),
        el("b",{},row.clock)));
    }
    if(!stars.length)priority.append(el("p",{},"暂无星标事项"));
    if(stars.length>3)priority.append(button("more","查看全部星标事项",ctx.openStars,"另有 "+(stars.length-3)+" 项 →"));
    const index=block("index",heading("本期索引","Index",ctx.openBrief));
    for(const [label,key,action] of [["未读简报","unread",ctx.openBrief],["待确认","review",()=>ctx.openTab("review")],["近七天","week",()=>ctx.openTab("week")],["全部待办","all",()=>ctx.openTab("all")]]){
      index.append(button("link",label+" "+counts[key]+" 项",action,label,el("span"),el("b",{},String(counts[key]).padStart(2,"0"))));
    }
    root.append(el("section",{class:"home-folio","aria-label":"今日概览"},cover,block("columns",agenda,priority,index)));
  });
})();
