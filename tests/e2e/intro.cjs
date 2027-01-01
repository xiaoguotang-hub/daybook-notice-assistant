// node tests/e2e/intro.cjs. Only the intercepted fixture below receives data.
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.PWDRIVER || "playwright");
const web = path.resolve(__dirname,"../../notice_app/web");
const themes = ["rhine","orbit","folio","blue","garden","tide","farwave"];
function empty() {
  return {ok:true,tasks:[],sources:[],runtime:{worker_running:true},category_rules:[],capacity:[],
    desktop_preferences:{tutorial_finished:false},wechat:{},reminders:{inbox:[]},
    settings:{api_key_configured:false,provider_profiles:[],providers:[
      {id:"deepseek",name:"DeepSeek 官方",base_url:"https://model.invalid",api_key_url:"https://model.invalid/key"},
      {id:"custom",name:"自定义",base_url:""}]}};
}
async function run() {
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL||"msedge"});
  let state=empty(),accept=false;
  const writes=[],errors=[];
  try {
    const page=await browser.newPage({viewport:{width:1200,height:760},locale:"zh-CN",reducedMotion:"reduce"});
    page.on("pageerror",e=>errors.push(e.message));
    page.setDefaultTimeout(4000);
    await page.route("**/*",async r=>{
      const req=r.request(),url=new URL(req.url()),u=url.pathname;
      if(url.hostname!=="intro.test") {errors.push("network");return r.abort();}
      const ok=body=>r.fulfill({json:{ok:true,...body}});
      if(req.method()==="POST") {
        writes.push(u);
        const data=req.postDataJSON();
        if(u==="/api/desktop/preferences"){
          assert.deepEqual(data,{tutorial_finished:true});
          state.desktop_preferences=data;return ok({preferences:data});
        }
        if(u==="/api/settings/provider/models")return ok({models:["test-model"]});
        if(u==="/api/settings/providers/test")return accept?ok({}):r.fulfill({status:401,json:{ok:false,error:"测试密钥无效"}});
        if(u==="/api/settings/providers/save") {
          assert.equal(data.model,"test-model");assert.equal(data.api_key,"fixture-secret");
          state.settings.provider_profiles=[{id:"test",preset:data.preset,name:data.name,model:data.model,active:false,api_key_configured:true}];
          return ok({profile:state.settings.provider_profiles[0]});
        }
        if(u==="/api/settings/providers/activate"){
          state.settings.api_key_configured=true;state.settings.provider_profiles[0].active=true;return ok({});
        }
        if(["/api/wechat/group/add","/api/qq/group/add"].includes(u)){
          const qq=u.includes("/qq/");
          if(qq)assert.equal(data.room,"3456789");
          state.sources.push({id:1,platform:qq?"qq":"wechat",visual:!qq,enabled:true,status:"new",conversation_name:data.name});
          return ok({});
        }
        if(u==="/api/sync" || u==="/api/desktop/theme" || u.includes("reading-theme"))return ok({});
        errors.push("unexpected "+u);return r.abort();
      }
      if(u.startsWith("/api/"))return ok(u==="/api/state"?state:{});
      const filename=u==="/"?"index.html":u==="/favicon.ico"?"assets/daybook.ico":u.includes("/garden")?u.slice(1):path.basename(u);
      return r.fulfill({path:path.join(web,filename),headers:{"Content-Security-Policy":"default-src 'self'; base-uri 'none'; form-action 'self'"}});
    });
    const click=s=>page.locator(s).click(),visible=s=>page.locator(s).waitFor({state:"visible"});
    const open=()=>visible("#intro[open]");
    const replay=async()=>{await click("#open-settings");await click("#intro-replay");await open();};
    await page.goto("http://intro.test/");
    await open();
    const colors=new Set();
    for(const theme of themes){
      await page.evaluate(t=>window.NoticeTheme.apply(t),theme);
      colors.add(await page.locator(".intro-rail").evaluate(e=>getComputedStyle(e).backgroundColor));
      for(const [width,height] of [[1280,720],[1024,600],[390,700]]){
        await page.setViewportSize({width,height});
        const layout=await page.evaluate(()=>{
          const box=document.getElementById("intro").getBoundingClientRect();
          const c=document.getElementById("intro-next").getBoundingClientRect();
          return box.x>=0&&box.y>=0&&box.right<=innerWidth+1&&box.bottom<=innerHeight+1&&
            c.bottom<=box.bottom+1&&c.right<=box.right+1&&
            [...document.querySelectorAll("#intro-form,.intro-sheet,#intro footer")].every(n=>n.scrollWidth<=n.clientWidth+1);
        });
        assert.ok(layout,theme+" "+width);
        if(process.env.INTRO_SHOTS && width===1280)
          await page.locator("#intro").screenshot({path:path.join(process.env.INTRO_SHOTS,theme+".png")});
      }
    }
    assert.ok(colors.size>=6);
    await page.setViewportSize({width:1200,height:760});
    await page.fill("#intro-key","initial");
    await page.selectOption("#intro-provider","custom");
    assert.equal(await page.inputValue("#intro-key"),"");
    await page.selectOption("#intro-provider","deepseek");
    await page.fill("#intro-key","fixture-secret");
    await click("#intro-fetch");
    await click("#intro-next");
    await page.getByText("测试密钥无效",{exact:true}).waitFor();
    assert.ok(!writes.some(u=>u.endsWith("/save")));
    accept=true;
    await click("#intro-next");await visible("#intro-group");
    await click("#intro-back");await page.getByText("模型已配置",{exact:true}).waitFor();
    await click("#intro-next");await page.fill("#intro-group","实验课通知群");
    await click("#intro-next");await visible(".intro-tips");
    await click("#intro-back");await visible(".intro-groups");await click("#intro-next");
    await click("#intro-skip");await page.waitForSelector("#intro[open]",{state:"detached"});
    assert.equal(writes.filter(u=>u==="/api/sync").length,0);
    assert.equal(writes.filter(u=>u.endsWith("/group/add")).length,1);
    assert.equal(writes.filter(u=>u.endsWith("/save")).length,1);
    assert.ok(!await page.evaluate(()=>JSON.stringify(localStorage).includes("fixture-secret")));
    await page.reload();await visible("#db-home");await replay();
    await click("#intro-next");await click("#intro-next");await click("#intro-next");
    await page.waitForSelector("#intro[open]",{state:"detached"});
    assert.equal(writes.filter(u=>u==="/api/sync").length,1);
    assert.equal(writes.filter(u=>u.endsWith("/group/add")).length,1);
    state=empty();await page.reload();await open();
    await page.keyboard.press("Escape");await page.waitForSelector("#intro[open]",{state:"detached"});
    await page.reload();await visible("#db-home");assert.equal(await page.locator("#intro").isVisible(),false);
    await replay();await page.fill("#intro-key","fixture-secret");await click("#intro-fetch");await click("#intro-next");
    await page.selectOption("#intro-platform","qq");await page.fill("#intro-group","课程群");
    await page.fill("#intro-room","3456789");await page.fill("#intro-account","1234567");
    await click("#intro-next");await visible(".intro-tips");await click("#intro-skip");
    assert.equal(writes.filter(u=>u==="/api/qq/group/add").length,1);
    assert.equal(writes.filter(u=>u==="/api/sync").length,1);
    assert.deepEqual(errors,[]);
    console.log("OK: 7 themes x 3 sizes, test before save, both sources, replay, skip, sync opt-in");
  } catch(e){console.error(errors.slice(0,5));throw e;}finally{await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
