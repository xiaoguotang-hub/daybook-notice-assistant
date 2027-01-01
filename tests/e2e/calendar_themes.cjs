// Run with node tests/e2e/calendar_themes.cjs (Playwright and Edge/Chromium).
// All requests are intercepted. No live account, database or network is used.
"use strict";
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const path=require("node:path");
const web=path.resolve(__dirname,"../../notice_app/web");
const today="2032-02-29";
const tasks=Array.from({length:13},(_,i)=>({
  id:"row"+i,category:"work",title:(i===0?"<b>未定时</b>":"设计报告 "+i)+"很长的标题".repeat(4),
  user_status:i===12?"done":"open",display_status:"event",starred:i===1,
  action:"检查实验数据",steps:[],evidence:[],uncertainties:[],review_reasons:[],event_start:{at:i===0?today:today+"T"+String(i-1).padStart(2,"0")+":00:00+08:00",precision:i===0?"date":"datetime"},
}));
// Two visible segments in the same month and one open event still count as one open task.
tasks[2].plan={segments:[
  {at:"2032-02-01T11:00:00+08:00",result:"complete"},
  {at:"2032-02-02T11:00:00+08:00",result:"complete"},
]};
tasks.push({...tasks[1],id:"tomorrow",title:"下个月的任务",starred:false,event_start:{at:"2032-03-01T19:00:00+08:00",precision:"datetime"}});
tasks.push({...tasks[2],id:"undated",title:"待定任务",event_start:null,plan:null});
const capacity=Array.from({length:8},(_,i)=>({
  date:i?"2032-03-0"+i:today,weekday_label:"周"+"日一二三四五六日"[i],
  used_minutes:i*59,pending_minutes:i*59,budget_minutes:480,level:i%4,weather:"小雨",items:[]
}));
const state={ok:true,tasks,runtime:{},settings:{},sources:[],category_rules:[["work","作业与文稿"]],capacity,wechat:{},reminders:{inbox:[]}};
async function run() {
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL||"msedge"});
  try {
    const page=await browser.newPage({locale:"zh-CN",timezoneId:"Asia/Shanghai",reducedMotion:"reduce"});
    const errors=[],writes=[];
    let plannerReads=0, rejectPreference=false;
    page.on("pageerror",e=>errors.push(e.message));
    page.on("console",m=>{if(m.type()==="error")errors.push(m.text().slice(0,160))});
    page.setDefaultTimeout(3500);
    await page.clock.setFixedTime(new Date(today+"T08:00:00+08:00"));
    await page.route("**/*",r=>{
      const u=new URL(r.request().url()).pathname;
      if(u==="/api/desktop/preferences" && r.request().method()==="POST"){
        const patch=r.request().postDataJSON();
        assert.deepEqual(Object.keys(patch),["planner_enabled"]);
        assert.equal(typeof patch.planner_enabled,"boolean");
        if(rejectPreference)return r.fulfill({json:{ok:false,error:"模拟保存失败"}});
        state.desktop_preferences=patch;
        return r.fulfill({json:{ok:true,preferences:patch}});
      }
      if(u==="/api/planner/context"){
        plannerReads++;
        return r.fulfill({json:{ok:true,horizon:{start:today,end:"2032-03-07"},tasks:[],fixed:[],missing:[]}});
      }
      if(u==="/api/planner/preview" && r.request().method()==="POST")
        return r.fulfill({json:{ok:false,error:"离线试算"}}); // Preview never adopts a plan.
      if(r.request().method()!=="GET"){writes.push(u);return r.abort()}
      if(u.startsWith("/api/"))return r.fulfill({json:u==="/api/state"?state:{ok:true,backups:[]}});
      return r.fulfill({path:path.join(web,u==="/"?"index.html":u==="/favicon.ico"?"assets/daybook.ico":(["/assets/garden.jpg","/assets/garden-moon.png"].includes(u)?u.slice(1):path.basename(u))),
        headers:{"Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}});
    });
    const click=s=>page.locator(s).first().click();
    const esc=()=>page.keyboard.press("Escape");
    const visible=s=>page.locator(s).first().waitFor({state:"visible"});
    async function checkOverview(theme) {
      for (const [width,height] of [[1366,768],[1024,600],[390,760]]) {
        await page.setViewportSize({width,height});
        await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
        const clipped = await page.evaluate(()=>{
          const mark=document.querySelector(".db-wordmark .db-symbol");
          const bounds=mark.getBoundingClientRect();
          if (bounds.width<18 || bounds.right>innerWidth || bounds.left<0 ||
              getComputedStyle(mark.querySelector("rect")).fill===getComputedStyle(mark.querySelector("path")).fill)
            throw new Error("Missing or unreadable application mark");
          const main=document.getElementById("main");
          main.scrollTop=100;
          const root=document.getElementById("db-home"),box=root.getBoundingClientRect();
          const outside=[...root.querySelectorAll("button")].filter(button=>{
            const r=button.getBoundingClientRect();
            return r.width>0 && (r.bottom>innerHeight+2 || r.top<box.top-2 || r.right>innerWidth+2 || r.left< -2);
          }).map(button=>button.className);
          return [main.scrollTop,Math.max(0,main.scrollHeight-main.clientHeight),outside];
        });
        assert.deepEqual(clipped,[0,0,[]],theme+" single-screen "+width+" "+JSON.stringify(clipped));
      }
      await page.setViewportSize({width:1366,height:768});
    }
    const choose=async name=>{
      await click("#open-settings");
      assert.equal(await page.locator(".setting-group").count(),3);
      assert.equal(await page.locator(".setting-group [data-settings-pane]").count(),8);
      await click('[data-settings-pane="theme"]');
      assert.equal(await page.locator("[data-theme-choice]").count(),7);
      await click('[data-theme-choice="'+name+'"]');
      assert.equal(await page.locator('[data-theme-choice][aria-pressed=true]').getAttribute("data-theme-choice"),name);
      await esc();
      await visible("#db-home > .home-"+name);
      assert.equal(await page.locator("#db-home > *").count(),1);
      await checkOverview(name);
    };
    await page.goto("http://127.0.0.1:8765/");
    // Exercise onboarding offline. Opening the editor and picking a group
    // must not start a real sync or submit a form.
    state.runtime.worker_running=true;
    state.settings.api_key_configured=false;
    state.settings.providers=[{id:"deepseek",name:"DeepSeek",base_url:"https://api.deepseek.com"}];
    await page.reload();
    await visible("#setup-next");
    await click("#setup-next");await visible("#llm-provider-key");await esc();
    await click("#open-settings");
    assert.equal(await page.locator("#settings-dialog .settings-section,#settings-dialog input").count(),0);
    await click('[data-settings-pane="general"]');
    await page.locator("#settings-content .hint-button").first().hover();
    assert.equal(await page.locator("#settings-help").isVisible(),false);
    await visible("#settings-help");await click("#settings-back");
    await click('[data-settings-pane="model"]');await visible(".model-usage");
    assert.equal(await page.locator(".provider-manager + .model-usage").count(),1);
    await esc();
    state.settings.api_key_configured=true;
    await page.reload();await click("#setup-next");await visible("#wechat-search");await esc();
    state.sources=[{id:9,platform:"wechat",conversation_name:"示例群",enabled:true,visual:true,status:"new"}];
    await page.reload();await visible("#setup-next");
    assert.equal(await page.locator("#setup-next").textContent(),"立即同步");
    state.sources[0].status="error";
    state.sources[0].error_code="visual_group_not_found";
    await page.reload();await visible("#db-home");
    await click("#open-wechat-top");await visible(".group-read");
    page.once("dialog",dialog=>dialog.dismiss());
    await click(".group-read");await esc();
    state.sources.push({id:11,platform:"qq",conversation_type:"group",conversation_name:"示例群",group_number:"12345",enabled:true});
    state.settings.profile_fields={name:"小明",courses:["数学","英语"]};
    await page.reload();await click("#open-settings");await click('[data-settings-pane="groups"]');
    const wxRow=page.locator("#wx-rows .wechat-row"),qqRow=page.locator("#qq-rows .wechat-row");
    assert.equal((await wxRow.boundingBox()).y,(await qqRow.boundingBox()).y);
    assert.match(await qqRow.innerText(),/12345/);
    await click('[data-settings-key="sync-more"] summary');await visible("[data-diagnostics-action]");
    const groupCalls=[];
    const toggleRoute="**/api/*/group/toggle";
    await page.route(toggleRoute,r=>{
      groupCalls.push([new URL(r.request().url()).pathname,r.request().postDataJSON().id]);
      return r.fulfill({json:{ok:true}});
    });
    for(const id of ["qq","wx"]) {
      await click("#"+id+"-rows .group-commands button");
      await page.waitForFunction(()=>!document.querySelector("#wx-rows .group-commands button").disabled);
    }
    await page.unroute(toggleRoute);
    assert.deepEqual(groupCalls,[["/api/qq/group/toggle",11],["/api/wechat/group/toggle",9]]);
    await click("#settings-back");await click('[data-settings-pane="profile"]');
    assert.equal(await page.inputValue("[data-profile-field=courses]"),"数学\n英语");
    await page.fill("[data-profile-field=name]","小华");
    page.once("dialog",dialog=>dialog.dismiss());
    await click("#settings-back");
    assert.equal(await page.inputValue("[data-profile-field=name]"),"小华");
    page.once("dialog",dialog=>dialog.accept());await esc();
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    state.sources=[];state.settings={};state.runtime={};
    await page.reload();
    // Legacy state can still contain dismissed records. They cannot return
    // through search, counts, a date change or a bulk selection.
    state.tasks=[...tasks.map(t=>t.user_status==="done"?{...t,ai_status:"event",display_status:"done"}:t),{...tasks[1],id:"hidden",user_status:"dismissed",title:"绝不重现"}];
    await page.reload();await click("#desk-list");await visible("#task-filters");
    const count=status=>page.locator('#tabs [data-status="'+status+'"] .tab-count').textContent();
    assert.equal(await count("all"),"15");
    assert.equal(await count("open"),"14");
    assert.equal(await page.locator("#task-list [data-task-id=hidden],#tabs [data-status=dismissed]").count(),0);
    assert.equal(await page.locator("#bulk-bar").isVisible(),false);
    await click("#bulk-select-all");await visible("#bulk-bar");
    assert.match(await page.locator("#bulk-count").textContent(),/14/);
    await click("#bulk-clear");
    await page.fill("#task-search","绝不重现");assert.equal(await count("all"),"0");
    await page.fill("#task-search","下个月");assert.equal(await count("open"),"1");
    await page.selectOption("#task-range","today");assert.equal(await count("all"),"0");
    await page.selectOption("#task-range","week");assert.equal(await count("all"),"1");
    await click("#task-more");await page.selectOption("#category-filters","work");
    await page.selectOption("#task-kind","events");assert.equal(await count("all"),"1");
    await page.selectOption("#filter-source","qq");assert.equal(await count("all"),"0");
    await click("#task-more");
    assert.match(await page.locator("#filter-summary").textContent(),/QQ/);
    await click("#clear-filters");assert.equal(await count("all"),"15");
    await click('#tabs [data-status="done"]');
    assert.equal(await page.locator("#task-list [data-task-id]").count(),1);
    await click("#task-more");await page.selectOption("#task-kind","events");
    assert.equal(await count("done"),"1");
    assert.equal(await page.locator("#task-list [data-task-id]").count(),1);
    for(const width of [375,840,1280]){
      await page.setViewportSize({width,height:800});
      assert(await page.locator("#task-filters").evaluate(n=>n.scrollWidth<=n.clientWidth+1));
    }
    state.tasks=tasks;
    await page.setViewportSize({width:1280,height:720});
    await page.reload();await visible("#db-home");
    console.log("Task filters and dismissed record exclusion passed");
    async function checkPage(button, panel) {
      await visible("#"+panel);
      assert.equal(await page.locator(".db-nav [aria-current=page]").getAttribute("id"),button);
      assert.deepEqual(await page.locator("#main > :visible").evaluateAll(nodes=>nodes.map(n=>n.id)),[panel]);
    }
    await checkPage("db-overview","db-work");
    async function togglePlanner(wasEnabled, expected){
      await click("#open-settings");await click('[data-settings-pane="general"]');
      const box=page.getByRole("checkbox",{name:"开启任务排程"});
      assert.equal(await box.isChecked(),wasEnabled);
      await box.click();
      await page.waitForFunction(on=>document.getElementById("planner-enabled")?.matches(":enabled")
        && document.getElementById("planner-enabled").checked===on
        && document.getElementById("open-planner").hidden===!on,expected);
      await esc();
    }
    assert.equal(plannerReads,0);
    assert.equal(await page.locator(".db-nav button:visible").count(),3);
    assert.equal(await page.locator("#task-list [data-place-task],#task-list [data-plan-task]").count(),0);
    rejectPreference=true;
    await togglePlanner(false,false);
    rejectPreference=false;
    await togglePlanner(false,true);
    await visible("#open-planner");
    await click("#open-planner");await checkPage("open-planner","planner-dialog");
    await togglePlanner(true,false);
    await checkPage("db-overview","db-work");
    const before=plannerReads;
    await page.evaluate(()=>{
      document.getElementById("open-planner").click();
      window.dispatchEvent(new Event("notice-open-planner"));
      window.dispatchEvent(new Event("focus"));
    });
    await checkPage("db-overview","db-work");
    assert.equal(await page.locator("#planner-dialog").isVisible(),false);
    assert.equal(plannerReads,before);
    await togglePlanner(false,true);
    await page.reload();await visible("#open-planner");
    console.log("Planner default, failed save, enable, disable, reopen and reload passed");
    assert.deepEqual(await page.locator(".db-nav button:visible").evaluateAll(nodes=>nodes.map(n=>n.id)),
      ["db-overview","desk-month","desk-list","open-planner"]);
    assert.equal(await page.locator("#db-info,#db-work-title").count(),0);
    const editions=[
      ["garden",".gd-date",".gd-selected .gd-expand",".gd-month",".gd-today",".ed-landscape",".gd-scroll"],
      ["tide",".td-day",".td-expand",".td-month",".td-today",".ed-beacon",".td-wave"],
      ["farwave",".fw-day",".fw-expand",".fw-date",".fw-today",".ed-radio",".fw-art"]
    ];
    for(const [theme,day,expand,month,now,home,art] of editions) {
      await choose(theme);
      await visible(".home-"+theme+" .ed-date");
      await click(".ed-date");
      await visible(".db-"+theme+" "+day+'[aria-pressed="true"]');
      await visible(art+'[data-motion="static"]');
      assert.equal(await page.locator(".db-rhine").count(),0);
      assert.equal(await page.locator(day).count(),theme==="farwave"?7:29);
      for(const width of [1440,1024,820,768,390,345]){
        await page.setViewportSize({width,height:800});
        assert(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)<=1,theme+" overflow "+width);
      }
      await page.setViewportSize({width:1366,height:768});
      await click(day+'[aria-pressed="false"]');
      assert.equal(await page.locator("#month-agenda:visible").count(),0);
      await click(now);
      await click(expand);
      assert.equal(await page.locator("#month-agenda .month-strip").count(),13);
      await esc();
      await click(month);
      await page.selectOption("#db-year","2038");
      await click("#db-pick-month button:nth-child(6)");
      await click(month);
      assert.equal(await page.inputValue("#db-year"),"2038");
      await esc();
      await click(now);
      console.log(theme+" calendar passed");
      await click("#db-overview");
      await visible(".home-"+theme);
    }
    for(const [theme,day,month,now] of [
      ["rhine",".rh-selected .rh-num",".rh-stamp",".rh-today"],
      ["orbit",".o-focusDay",".o-monthBtn",".o-todayBtn"],
      ["folio",".fo-picked .fo-num",".fo-stamp",".fo-today"],
      ["blue",".bb-active.bb-day",".bb-mast",".bb-today"],
    ]){
      await choose(theme);
      for (const width of [1680,1366,1024,820,768,390,345]) {
        await page.setViewportSize({width,height:width>1100?850:785});
        const extra=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
        assert(extra<=1,theme+" overview overflow at "+width+": "+extra);
      }
      await page.setViewportSize({width:1366,height:768});
      const [task,date,brief,star,bar]={
        rhine:[".hr-open",".hr-date",".hr-brief",".hr-star"],
        orbit:[".oh-task",".oh-date",".oh-metric:last-child",".oh-focus",".oh-bar"],
        folio:[".fh-entry",".fh-cover",".fh-index button:nth-child(2)",".fh-date"],
        blue:[".hb-item",".hb-date",".hb-metric:last-child",".hb-star",".hb-day"]
      }[theme];
      if(theme==="rhine") {
        const title=await page.locator(".hr-copy h1").textContent();
        await click(".hr-switch:last-child");
        assert.notEqual(await page.locator(".hr-copy h1").textContent(),title);
      }
      for(const row of [task,star]) {
        await click(row);
        await visible(".month-target");await checkPage("desk-list","desk-tasks");
        assert.match(await page.locator(".month-back").innerText(),/返回概览/);
        await click(".month-back");await checkPage("db-overview","db-work");
      }
      await click(brief);
      await visible("#day-notices[open]");
      await click('[data-notice-panel="notice-changes"]');
      await visible("#notice-empty");await esc();
      if(bar) {
        await click(bar);await visible("#capacity-alert");
        await click("#capacity-alert [data-capacity-close]");
        await esc();
      }
      await click(date);
      await visible(".db-"+theme);
      if(theme==="blue"){
        await visible(".bb-undated");
        assert.match(await page.locator(".bb-week").innerText(),/00:00/);
        await click(".bb-toggle:last-child");await visible(".bb-month");
      }
      if(theme==="orbit"){
        assert.equal(await page.locator(".tick").count(),29);
        await click(".o-switch");await visible(".matCells");await click(".o-switch");
      }
      const stats=await page.locator(".rh-stats,.o-stats,.fo-stat,.bb-summary").textContent();
      assert.match(stats.replace(/\s/g,""),/本月13项.*已完成0?1(?:项|\/13)/,theme+" "+stats);
      if(theme==="blue")await click(".bb-toggle:first-child");
      const openDay = {
        rhine: ".rh-selected .rh-expand",
        orbit: ".o-expand",
        folio: ".fo-picked .fo-expand",
        blue: ".bb-week .bb-dayhead:has(.bb-day.bb-active) .bb-expand",
      }[theme];
      await click(openDay);
      assert.equal(await page.locator("#month-agenda .month-strip").count(),13);
      assert.match(await page.locator("#month-agenda").innerText(),/<b>未定时<\/b>/);
      await esc();
      await click("#calendar-tools");await click("#db-undated");assert.equal(await page.locator("#month-agenda .month-strip").count(),1);await esc();
      await click("#calendar-tools");await click("#db-details");await visible("#month-panel");await click("#db-return");
      await click(month);await page.selectOption("#db-year","2038");await click("#db-pick-month button:nth-child(6)");
      await click(month);assert.equal(await page.inputValue("#db-year"),"2038");await esc();
      await click(now);
      for(const width of [1680,1366,1024,820,768,390,345]){
        await page.setViewportSize({width,height:width>1100?850:785});
        const [overflow,end]=await page.evaluate(()=>[document.documentElement.scrollWidth-innerWidth,document.getElementById("open-manual").getBoundingClientRect().right-innerWidth]);
        assert(overflow<=1&&end<=1,theme+" at "+width+": overflow "+overflow+" / "+end);
      }
      await page.setViewportSize({width:1366,height:768});
      await click("#desk-list");await visible("#desk-tasks");
      await click("#db-overview");await visible("#db-work");
      await click("#open-planner");await checkPage("open-planner","planner-dialog");
      assert.equal(await page.locator("dialog[open]").count(),0);
      await click("#planner-pages [data-tab=time]");await visible("#planner-setup");
      await click("#db-overview");await checkPage("db-overview","db-work");
      console.log(theme+" passed");
    }
    await page.reload();await visible("#db-work");assert.equal(await page.locator("html").getAttribute("data-theme"),"blue");
    await click("#desk-list");await click("#open-settings");await click('[data-settings-pane="theme"]');await click('[data-theme-choice="folio"]');await esc();
    await visible("#desk-tasks");await click("#desk-month");await visible(".db-folio");
    await togglePlanner(true,false);
    state.tasks=[];state.capacity=[];
    await page.reload();
    for(const theme of ["garden","farwave","tide","folio","rhine","blue","orbit"]){
      await choose(theme);
      assert.match(await page.locator("#db-home").innerText(),/暂无安排|暂无今日安排/);
      assert.doesNotMatch(await page.locator("#db-home").innerText(),/任务排程|去规划时间|安排一段闲暇/);
      assert.equal(await page.locator("#open-planner").isVisible(),false);
    }
    // Exercise the eight illustrations with real animation frames and isolated storage.
    await page.setViewportSize({width:1440,height:840});
    assert.equal(await page.locator("[data-motion=static]").count(),1);
    await page.emulateMedia({reducedMotion:"no-preference"});
    for(const [theme,day,expand,month,now,home,art] of editions){
      await click("#open-settings");await click('[data-settings-pane="theme"]');
      await visible(".ed-preview-"+theme);
      await click('[data-theme-choice="'+theme+'"]');
      await page.waitForTimeout(150);
      assert.equal(await page.locator(home+"[data-playing]").count(),0);
      await esc();
      await visible(home+"[data-intro][data-playing]");
      for(const scene of [home,art]){
        if(scene===art) await click("#desk-month");
        await visible(scene+"[data-intro][data-playing]");
        const animations=await page.locator(scene).evaluate(n=>n.getAnimations({subtree:true}).map(a=>a.animationName));
        assert(animations.length,theme+" entrance missing");
        if(theme==="farwave"){
          const stripes=page.locator(scene+" :is(.ed-stripe,.fw-ribbon)");
          assert.equal(await stripes.count(),4);
          await page.waitForTimeout(420);
          const offsets=()=>stripes.evaluateAll(ns=>ns.map(n=>parseFloat(getComputedStyle(n).strokeDashoffset)));
          const start=await offsets();
          assert(start[0]<start[3],theme+" bands not staggered");
          await page.waitForTimeout(1700);
          assert((await offsets()).every(x=>x===0));
        }
      }
      await click(day+'[aria-pressed="false"]');
      assert.equal(await page.locator(art+"[data-intro]").count(),0);
      await click(now);
      await click("#db-overview");
      console.log(theme+" motion passed");
    }
    async function animated(selector) {
      const art=page.locator(selector+"[data-playing]");
      await art.waitFor({state:"visible"});
      await page.waitForTimeout(510);
      assert.equal(await page.locator("[data-playing]").count(),1);
      assert.equal(await page.locator(".motion-out").count(),0);
      const sample=()=>art.evaluate(node=>{
        if(node.tagName==="CANVAS") return node.toDataURL();
        const part=node.querySelector(".hr-module,.orbit-track,.rh-flares i,.fh-boat") || node.querySelector(".folio-sun");
        const style=getComputedStyle(part);
        return style.transform+" "+style.translate;
      });
      const first=await sample();
      await page.waitForTimeout(290);
      const next=await sample();
      assert(next!==first,selector+" should animate");
    }
    for(const [theme,home,calendar] of [
      ["rhine",".hr-model",".rh-visual"],["orbit",".oh-sky canvas",".shell-orbit"],
      ["folio",".fh-print",".fo-print"],["blue",".hb-ribbon",".bb-mesh canvas"]
    ]){
      await choose(theme);
      await animated(home);
      await click("#desk-month");
      await animated(calendar);
      if (theme==="orbit") {
        const selected=await page.evaluate(async()=>{
          document.querySelector(".o-grid .tick:not(.lit)").click();
          await new Promise(requestAnimationFrame);
          return {
            moving:document.querySelector(".orbit-marker").getAnimations().length,
            day:document.querySelector(".o-focusDay").textContent
          };
        });
        assert.equal(selected.moving,1);
        assert.equal(selected.day,"01");
        const centreOffset = async () => page.evaluate(() => {
          const shell = document.querySelector(".shell-orbit");
          const scale = document.querySelector(".orbit-scale");
          const centre = new DOMPoint(0, 0).matrixTransform(shell.getScreenCTM());
          const origin = new DOMPoint(0, 0).matrixTransform(scale.getScreenCTM());
          return [origin.x - centre.x, origin.y - centre.y];
        });
        const startOffset = await centreOffset();
        await page.waitForTimeout(350);
        const endOffset = await centreOffset();
        for (const value of [...startOffset, ...endOffset]) assert(Math.abs(value) < 2, "orbit rotation centre drifted: "+value);
      }
      await click("#db-overview");
    }
    await click("#open-settings");await click('[data-settings-pane="theme"]');
    await click('[data-motion-choice="light"]');
    // Folio now follows the system clock automatically.
    await click('[data-theme-choice="folio"]');
    await esc();
    await visible(".fh-print[data-playing][data-motion=light]");
    assert.equal(await page.locator("html").getAttribute("data-daylight"),"day");
    await page.reload();
    await visible(".fh-print[data-playing][data-motion=light]");
    await click("#open-settings");await click('[data-settings-pane="theme"]');
    assert.equal(await page.locator("html").getAttribute("data-daylight"),"day");
    await click('[data-motion-choice="static"]');
    await esc();
    await click("#desk-month");await visible(".fo-print[data-motion=static]");
    assert.equal(await page.locator("[data-playing],.motion-out").count(),0);
    assert.equal(await page.locator(".fo-print").evaluate(n=>n.getAnimations({subtree:true}).length),0);
    await click("#db-overview");
    await click("#open-settings");await click('[data-settings-pane="theme"]');
    await click('[data-motion-choice="full"]');
    await esc();
    await visible(".fh-print[data-playing]");
    // A short dashboard may fit entirely on screen. Force the poster out of view.
    await page.locator(".fh-print").evaluate(node=>node.style.translate="0 -200vh");
    await page.waitForSelector("[data-playing]",{state:"detached"});
    await page.locator(".fh-print").evaluate(node=>node.style.removeProperty("translate"));
    await visible(".fh-print[data-playing]");
    await click("#desk-list");
    assert.equal(await page.locator("[data-playing]").count(),0);
    await click("#db-overview");
    await page.emulateMedia({reducedMotion:"reduce"});
    await visible(".fh-print[data-motion=static]");
    console.log("Fourteen motion scenes and preferences passed");
    // The overlay uses the last selected theme even before the next web view opens.
    const readingThemes=[];
    state.wechat.reading_theme="rhine";
    await page.route("**/api/desktop/reading-theme",async r=>{
      const body=r.request().postDataJSON();
      assert.deepEqual(Object.keys(body),["theme"]);
      readingThemes.push(body.theme);
      state.wechat.reading_theme=body.theme;
      await r.fulfill({json:{ok:true,theme:body.theme}});
    });
    await page.reload();await visible(".fh-print");
    await click("#open-settings");await click('[data-settings-pane="theme"]');
    const saved=page.waitForResponse(response=>response.url().endsWith("/api/desktop/reading-theme")
      && response.request().postDataJSON().theme==="tide");
    for(const theme of ["garden","orbit","tide"])await click('[data-theme-choice="'+theme+'"]');
    await saved;
    assert.deepEqual(readingThemes,["folio","garden","orbit","tide"]);
    state.runtime.last_error="模拟同步中断";
    await page.reload();await visible("#db-work > #banner.banner--danger");
    assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
  } finally {await browser.close()}
}
run().catch(err=>{console.error(err);process.exitCode=1});
