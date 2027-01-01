/* The seven task mastheads use the same space and never cover a control. */
(() => {
  "use strict";
  if (!document.addEventListener) return;
  function draw(theme) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox","0 0 720 100");
    svg.setAttribute("preserveAspectRatio","xMaxYMid meet");
    svg.setAttribute("fill","none");
    function mark(type, attrs) {
      const node = document.createElementNS(svg.namespaceURI, type);
      for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
      svg.append(node);
      return node;
    }
    const path = (d, fill, stroke="none", width=1, opacity=1) =>
      mark("path", {d,fill,stroke,"stroke-width":width,opacity});
    const line = (d, stroke, width=1, opacity=1) => path(d,"none",stroke,width,opacity);
    const dot = (cx,cy,r,fill,stroke="none") => mark("circle",{cx,cy,r,fill,stroke});
    const star = (x,y,r,c) => path(`M${x} ${y-r}q0 ${r} ${r} ${r}q-${r} 0 -${r} ${r}q0 -${r} -${r} -${r}q${r} 0 ${r} -${r}`,c);
    const repeat = (n,fn) => Array.from({length:n},(_,i)=>fn(i)).join(" ");
    const night = "#17182c";
    if (theme === "rhine") {
      line("M0 50H720 M130 0V100 M376 0V100 M654 0V100","#131915",.75,.32);
      line(repeat(32, i => `M${10+i*10} 46v${i%5?8:18}`),"#131915",1);
      path("M330 16h105v68H330z","#131915");
      path("M435 16L592 -32V132L435 84z","#bfe252");
      line("M330 16L237 -10 M330 84L237 110 M435 16L510 -10 M435 84L510 110 M435 50H720","#131915");
      line("M370 50h25 M382 38v24","#f4f2ed",1.5);
      line("M419 5h27v27h-27z","#ff9012",5);
      path(repeat(11,i=>`M${604+i*10} 67l12 -34h4l-12 34z`),"#131915");
    } else if (theme === "orbit") {
      const lime="#cff95e";
      repeat(48,i => dot((i*137)%720,(i*i*19+21)%101,i%5?.6:1.1,"#708073"));
      for (let i=0;i<3;i++) mark("ellipse",{cx:442,cy:54,rx:149+i*49,ry:24+i*11,
        transform:"rotate(-9 442 54)",stroke:"#788777",opacity:.9-i*.2});
      dot(445,53,43,"#151b14","#556246");
      repeat(28,i=>{
        const y=i*3-40, w=Math.sqrt(1740-y*y);
        return line(`M${445-w} ${53+y}q${w} 12 ${2*w} 0`,lime,1.4,1-i/32);
      });
      line("M296 77C304 122 612 59 588 28",lime,1.3);
      dot(542,55,4,lime); dot(300,53,2,"#fff"); star(234,34,6,"#f5f7e9");star(655,62,8,lime);
    } else if (theme === "folio" || theme === "garden") {
      const garden=theme==="garden", ink=garden?"#194942":"#182e30";
      dot(garden?461:503,61,garden?47:44,garden?"#f39d95":"#d64b30");
      if(garden) {
        dot(477,82,77,"none",ink);
        dot(477,82,81,"none","#ba7b54");
        line("M76 53H238q-14 -17 -28 -6q-22 -23 -35 0H125 M285 29h93m-71 -5h37 M587 34h95","#be8872",1);
      } else {
        line("M151 43h166m115 -12h44m25 0h107 M381 37h118 M458 48h93","#e5c69f",1.6);
        line("M335 20q8 0 12 4q4 -7 13 -8 M363 34q5 -1 9 3q4 -5 10 -6",ink,1.6);
      }
      const colors=garden?["#d2d8bc","#90b7a0","#367669",ink]:["#d0c4ab","#8ba397","#486c69",ink];
      colors.forEach((c,i)=>{
        const ridge=repeat(241,j=>{
          const x=j*3, t=x/39+i*2.5;
          const y=76+i*12+16*Math.cos(t*.8)+6*Math.cos(t*2.2)+
            (garden?0:2.2*Math.sin(j*17)+1.1*Math.cos(j*37)) + 60*Math.max(0,1-x/216) - 30*Math.max(0,(x-560)/160);
          return (j?"L":"M")+x+" "+y.toFixed(1);
        });
        path(ridge+"V160H0Z",c);
        if(!garden) for(let n=1;n<5;n++) line(ridge,"#fff7e3",.65,.55).setAttribute("transform","translate(0 "+n*3+")");
      });
      if(garden) {
        path("M720 96L677 47L645 42L633 32L646 39L673 42L655 13L682 42L699 49L693 20L704 53L720 59Z",ink);
        repeat(16,i=>{
          const x=619+i*6, y=24+9*Math.sin(i*.73)+i*1.1;
          for(let p=0;p<5;p++) dot(x+Math.cos(p*1.26)*4,y+Math.sin(p*1.26)*4,3.6,i%3?"#ed9292":"#c84957");
          dot(x,y,1.65,"#fff0bf");
        });
      } else {
        path("M592 65L599 27H607L614 65Z","#f9efdb",ink,1.2);
        path("M596 41H610L611 48H595Z M593 56H613L614 63H592Z","#c23a21");
        path("M591 29H615V32H591Z M593 18L603 9L613 18Z M596 18H610V29H596Z",ink);
        path("M598 20h9v7h-9z","#fff5dd");
        path(repeat(12,i=>`M${634+i*8} 70l7 -${20+(i*29)%36}l7 ${20+(i*29)%36}Z`),ink);
      }
    } else if (theme==="blue") {
      line(repeat(18,i=>`M${i*42} 0v100`)+" M0 25h720M0 50h720M0 75h720","#fff",.65,.19);
      repeat(42,i=>line(`M-8 ${77-i}C164 ${-66+3*i} 211 ${188-3*i} 398 ${57-i}S548 ${169-5*i} 732 ${43+i}`,"#fff",.78,.87));
      line("M36 25h12m-6 -6v12 M666 75h12m-6 -6v12","#fff",1.4);
    } else if (theme==="tide") {
      const gain="#d5ff00";
      line(repeat(72,i=>`M${10*i} 8v${i%5?3:7}m0 74v3`),"#8e8b99");
      for(let band=0;band<3;band++) {
        const d=repeat(177,i=>{
          const t=i/176, h=(1+Math.pow(Math.sin(t*11+band*.55),4)*32)*(1-Math.pow(2*t-1,4));
          return `M${i*4+6} ${(50-h).toFixed(1)}v${(2*h).toFixed(1)}`;
        });
        line(d,["#666679","#ff5a32",gain][band],2);
      }
      line("M454 0v100","#fff",1.2);
      path("M448 0h12l-6 9Z","#fff");
    } else if(theme==="farwave") {
      ["#cc3930","#f47926","#f6b438","#77a88d","#36648a",night].forEach((color,i)=>{
        const y=16+i*11;
        line(`M750 ${y}H530C424 ${y} 445 ${y+68} 330 ${y+68}S247 ${y-2} 142 ${y-2}H-20`,color,11.4)
          .setAttribute("pathLength","1");
      });
      star(340,41,20,night); star(309,18,7,"#f34c2e"); star(375,27,9,night);
    }
    return svg;
  }
  document.addEventListener("DOMContentLoaded",()=>{
    const art = document.getElementById("task-mast-art");
    if(!art) return;
    const paint = () => art.replaceChildren(draw(window.NoticeTheme.current()));
    const motion = () => { art.dataset.taskMotion = window.NoticeMotion?.settings().mode || "static"; };
    window.addEventListener("notice-theme",paint);
    window.addEventListener("notice-motion",motion);
    motion();
    paint();
  },{once:true});
})();
