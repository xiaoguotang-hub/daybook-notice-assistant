/* Confirmed progress, opt-in local learning and read-only what-if branches. */
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const work = byId("run-work"), history = byId("run-history"), compare = byId("run-compare");
  const feedback = byId("planner-feedback");
  const date = s => s ? s.slice(5,16).replace("T"," ") : "时间待核对";
  const mk = (tag,text,cls) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const btn = (label,act,primary=false) => {
    const b = mk("button",label,"btn btn-compact "+(primary?"btn-primary":"btn-outline"));
    b.type = "button";
    b.addEventListener("click",act);
    return b;
  };
  function input(label,value,numeric=false) {
    const e = mk("input");
    e.type = numeric ? "number":"text";
    e.setAttribute("aria-label",label);
    e.placeholder = label;
    e.value = value ?? "";
    e.required = true;
    if (numeric) { e.min="1"; e.max="43200"; e.step="1"; }
    else e.maxLength=40;
    return e;
  }
  function select(label,options) {
    const el=mk("select");
    el.setAttribute("aria-label",label);
    for (const [value,name] of options) el.add(new Option(name,value));
    return el;
  }
  function section(label,open=false) {
    const el=mk("details","","run-box");
    el.open=open;
    el.append(mk("summary",label));
    return el;
  }
  let ctx, refresh, learn, busy=false, generation=0;
  function invalidate() {
    generation++;
    for(const el of [work,history,compare]) {
      el.hidden=true;
      el.replaceChildren();
    }
  }
  function context(mode,data,fn,estimate) {
    ctx=mode==="real" ? data : null;
    refresh=fn; learn=estimate;
  }
  async function api(path,body) {
    const res=await fetch("/api/planner/"+path,{method:"POST",cache:"no-store",
      headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const data=await res.json();
    if (!res.ok || !data.ok) throw new Error(data.errors?.[0]?.message || data.error || "操作未完成，请刷新后核对");
    return data;
  }
  async function save(body,message) {
    if (busy || !ctx) return;
    busy=true;
    const revision=ctx.input_revision;
    invalidate();
    try {
      await api("progress",{...body,input_revision:revision,confirm:true});
      feedback.textContent=message;
      window.dispatchEvent(new Event("planner-changed"));
    } catch(e) { feedback.textContent=e.message; }
    finally {
      busy=false;
      feedback.hidden=false;
      feedback.scrollIntoView({block:"nearest"});
      await refresh();
    }
  }

  function impact(x) {
    const key="notice.planner.review.v1";
    const current=Object.fromEntries(x.tracked.map(t=>[t.id,[t.limit,t.status]]));
    let old;
    try { old=JSON.parse(localStorage.getItem(key)); } catch (_) {}
    function acknowledge() {
      try { localStorage.setItem(key,JSON.stringify(current)); return true; } catch (_) { return false; }
    }
    if (!old || typeof old!=="object") { acknowledge(); return; }
    const changes=[];
    for(const t of x.tracked) {
      const prior=old[t.id];
      if (!Array.isArray(prior)) changes.push("新增 · "+t.title+" · "+date(t.limit));
      else if (prior[0]!==t.limit) changes.push(t.title+" · "+(Date.parse(t.limit)<Date.parse(prior[0])?"提前":"延期")+
        " · "+date(prior[0])+" → "+date(t.limit));
      else if (prior[1]!==t.status) changes.push(t.title+" · 核对状态有变化");
    }
    const gone=Object.keys(old).filter(k=>!Object.hasOwn(current,k)).length;
    if (gone) changes.push(gone+" 项已完成、忽略或移出当前时间清单，详情见主页历史。");
    if (!changes.length) return;
    const box=section("上次核对以来的变化",true);
    for(const text of changes) box.append(mk("p",text));
    box.append(btn("我已核对",()=>{ if(acknowledge()) box.remove(); }));
    work.append(box);
  }
  function card(t,preview) {
    const area=section(t.title+" · 剩余 "+t.left+" 分钟", t.left>0 && (ctx.execution.cards.length<3 || t.conflict || t.missed>0));
    area.append(mk("p","正式时间 "+date(t.limit)+"　已完成 "+t.done+" / "+t.total+" 分钟　实际投入 "+t.spent+" 分钟","muted"));
    const request={task_id:t.id};
    for(const p of t.parts) {
      const row=mk("div","","prep-log");
      const n=input("实际投入分钟",p.minutes,true);
      const choice=select("操作",[["complete","完成本段"],["partial","部分完成"],["skip","跳过"],["delay","延后"]]);
      const unit=mk("span","实际分钟");
      choice.onchange=()=>{
        n.hidden=unit.hidden=choice.value==="skip";
        n.value=choice.value==="delay" ? "30" : choice.value==="partial" ? "" : p.minutes;
        unit.textContent=choice.value==="delay"?"延后分钟":"实际分钟";
        n.max=choice.value==="delay"?10080:choice.value==="partial"?p.minutes-1:43200;
      };
      row.append(mk("strong",date(p.at)+" · "+p.minutes+" 分钟"+(p.locked?" · 锁定":"")),choice,unit,n,
        btn("记录",()=>{
          if (!n.hidden && !n.reportValidity()) return;
          const op=choice.value;
          save({...request,operation:op,at:p.at,minutes:["complete","partial"].includes(op)?Number(n.value):0,
                delay:Number(n.value)}, "已记录。未做完的部分可按剩余时间重排。");
        }));
      area.append(row);
    }
    const actions=mk("div","","prep-log"), output=mk("div");
    if(t.undo) actions.append(btn("撤销上次记录",()=>save({...request,operation:"undo"},"已恢复记录前的进度。")));
    if(t.left) {
      const label=mk("label"), tail=mk("input");
      tail.type="checkbox";
      label.append(tail,"允许可拆任务缩短至 15 分钟");
      tail.onchange=()=>output.replaceChildren();
      actions.append(label,btn("重排剩余时间",async()=>{
        const gen=generation;
        const body={...request,preview,short_tail:tail.checked,input_revision:ctx.input_revision};
        output.textContent="正在核对剩余工作和锁定段…";
        try {
          const r=await api("progress",{...body,operation:"preview"});
          if (gen!==generation || body.short_tail!==tail.checked) return;
          output.replaceChildren(mk("p","仅调整这项任务，原有进度保留。","muted"));
          for (const p of r.parts) output.append(mk("p",date(p.at)+" · "+p.minutes+" 分钟"+(p.locked?" · 锁定":"")));
          if (r.other_gaps?.length) {
            output.append(mk("p","这次只重排了「"+t.title+"」。另有 "+r.other_gaps.length+" 项仍有缺口："+
              r.other_gaps.map(g=>g.title+(g.unplaced_minutes ? "（还剩 "+g.unplaced_minutes+" 分钟未排入）" : "（"+g.message+"）")).join("、")+
              "。它们没有被改动，请分别展开这些任务，再点「重排剩余时间」。","run-urgent"));
          }
          output.append(btn("确认替换剩余时段",()=>save({...body,operation:"replan",fingerprint:r.fingerprint},"已更新剩余时间安排。"),true));
        } catch(e) { output.textContent=e.message; }
      },true));
    } else {
      area.append(mk("p","预计工作量已完成。请核对提交结果后再到主页完成待办。"));
      if(t.spent) actions.append(btn("将实际耗时填入样本表",()=>{
        byId("planner-pages").querySelector("[data-tab=rules]").click();
        const n=byId("run-spent"); n.value=t.spent; n.focus();
      }));
    }
    area.append(actions,output);
    return area;
  }
  function samples(x) {
    history.hidden=false;
    const line=mk("div","","prep-log");
    const kind=input("类型，例如实验报告"),place=input("环境，例如图书馆"),n=input("实际分钟",null,true);
    n.id="run-spent";
    line.append(kind,place,n,mk("span","分钟"),btn("确认添加样本",()=>{
      if (![kind,place,n].every(el=>el.reportValidity()) || !kind.value.trim() || !place.value.trim()) return;
      save({operation:"sample",kind:kind.value,place:place.value,minutes:Number(n.value),samples_version:x.samples_version},"已添加一条本地样本。");
    },true));
    history.append(mk("h3","我的耗时记录"),mk("p","同类、同环境至少 5 条后给出中位数和较宽裕的估时。仅使用你确认的实际分钟数。","muted"),line);
    const missing=ctx.coverage.missing.filter(m=>m.field==="estimate");
    for(const e of x.estimates) {
      const line=mk("div","","prep-log");
      line.append(mk("strong",e.kind+" · "+e.place+" · "+e.count+" 条 · 中位 "+e.median+" 分钟，宽裕 "+e.conservative+" 分钟"));
      if(missing.length) {
        const target=select("目标待办",missing.map(m=>[m.task_id,m.title]));
        line.append(target);
        for (const n of new Set([e.median,e.conservative])) if(n<=1440)
          line.append(btn("试用 "+n+" 分钟",()=>learn(target.value,n)));
      }
      history.append(line);
    }
    const details=section("管理样本 · "+x.samples.length+" 条");
    for(const s of x.samples) {
      const row=mk("div","","prep-log");
      row.append(mk("span",s.kind+" · "+s.place+" · "+s.minutes+" 分钟"),
        btn("删除",()=>{ if (window.confirm("删除这条耗时样本并重新计算建议？")) save({operation:"forget",sample_id:s.id},"已删除样本。"); }));
      details.append(row);
    }
    history.append(details);
  }

  function clock(text,period) {
    const digits="零一二三四五六七八九";
    text=text.replace("两","二").replace("半","30");
    const [hours,minutes]=text.split(/[点:：]/);
    let h=Number(hours);
    if (!Number.isFinite(h)) {
      if (!/^[一二三四五六七八九十]$|^十[一二]$/.test(hours)) return null;
      h=hours.startsWith("十") ? 10+(digits.indexOf(hours[1]||"")||0):digits.indexOf(hours);
    }
    const m=Number(minutes||0);
    if (period && h<12 && /晚|下午|夜/.test(period)) h+=12;
    if(h>23 || m>59 || !Number.isInteger(m)) return null;
    return String(h).padStart(2,"0")+":"+String(m).padStart(2,"0");
  }
  function parse(text) {
    const match=text.trim().match(/^(今天|今晚|明天|明晚|后天|每周[一二三四五六日天])\s*(上午|下午|晚上|早上)?\s*([零一二三四五六七八九十两\d]{1,2}(?:点(?:半|\d{1,2})?|[:：]\d{2}))\s*(?:到|至|[-~—])\s*(上午|下午|晚上|早上)?\s*([零一二三四五六七八九十两\d]{1,2}(?:点(?:半|\d{1,2})?|[:：]\d{2}))([^，,。？！!?]*)$/);
    if(!match || /不想|取消|不要|改为|另|明天|后天/.test(match[6])) throw Error("请只描述一个明确时段，例如「今晚七点到九点打球」。不想早起的话，请在可用时间页指定起始时刻。");
    const [,day,period,a,second,b,title]=match;
    const start=clock(a,period||day), end=clock(b,second||period||day);
    if(!start || !end || start>=end) throw Error("请提供同一天内的明确起止时间，例如明天 14:00 到 16:00。");
    const base=Date.parse(ctx.now.slice(0,10));
    const repeat=day.startsWith("每周");
    const offset=repeat ? ("日一二三四五六".indexOf(day.at(-1).replace("天","日"))-new Date(base).getUTCDay()+7)%7 :
      day.startsWith("明")?1:day==="后天"?2:0;
    return {start,end,title:title.trim()||"临时安排",base,offset,repeat};
  }
  function branches(data,preview) {
    compare.hidden=false;
    const line=mk("div","","prep-log");
    const text=input("今晚七点到九点打球，或每周三 19:00 到 21:00 训练");
    const count=select("承诺周期",[[1,"1 周"],[2,"2 周"],[4,"4 周"],[8,"8 周"]]);
    count.value=String(preview.prep_weeks||1);
    const output=mk("div");
    let seq=0;
    text.oninput=count.onchange=()=>{seq++;output.replaceChildren();};
    const go=async()=>{
      const turn=++seq;
      try {
        const {start,end,title,base,offset,repeat}=parse(text.value);
        const weeks=repeat?Number(count.value):preview.prep_weeks||1;
        const dates=Array.from({length:repeat?weeks:1},(_,i)=>new Date(base+(offset+i*7)*86400000).toISOString().slice(0,10));
        const added=dates.map(date=>({kind:"add",date,start,end,title}));
        const p={...preview,prep_weeks:weeks,stress:false};
        output.textContent="本地比较中…";
        const before=weeks===preview.prep_weeks?data:await api("preview",p);
        const after=await api("preview",{...p,timetable_exceptions:[...(p.timetable_exceptions||[]),...added]});
        if(turn!==seq) return;
        const summary=r=>({feasible:"可排",unknown:"信息不足",infeasible:"有冲突"})[r.status]||
          "需核对";
        const minutes=(Date.parse("2000-01-01T"+end+"Z")-Date.parse("2000-01-01T"+start+"Z"))/60000;
        output.replaceChildren(mk("p",title+" · "+dates[0]+" "+start+"–"+end+" · "+dates.length+" 次，共 "+minutes*dates.length+" 分钟","run-result"),
          mk("p","首周待办　"+summary(before)+" → "+summary(after)));
        if(after.explanation?.headline) output.append(mk("p",after.explanation.headline));
        for(const r of after.preparation||[]) {
          const old=before.preparation.find(t=>t.id===r.id);
          if(!old) continue;
          const hours=x=>x.parts.reduce((n,p)=>n+p.minutes,0);
          const moved=r.parts.filter(b=>!old.parts.some(a=>a.at===b.at && a.minutes===b.minutes)).length;
          output.append(mk("p",r.title+" · "+weeks+" 周内可排 "+hours(old)+" → "+hours(r)+" 分钟，变动 "+moved+" 段。"+(r.reason||"")));
        }
        output.append(mk("p","仅比较假设。首周之外只核算准备时间与本次投入，未承诺后续待办都能完成。","muted"));
      } catch(e) { if(turn===seq) output.textContent=e.message; }
    };
    line.append(text,count,btn("比较影响",go,true),btn("清空",()=>{text.value="";text.oninput();}));
    compare.append(mk("h3","如果再加一件事"),mk("p","输入临时或每周安排。只在本机试算，不写入日程、不调用模型。","muted"),line,output);
  }
  function shortSession(data) {
    const box=section("只有 25 分钟，能做什么？");
    const controls=mk("div","","prep-log"), out=mk("p");
    const budget=input("连续空闲分钟",25,true);
    budget.max="240";
    const where=input("当前地点（可留空）");
    where.required=false;
    const run=()=>{
      if(!budget.reportValidity()) return;
      const start=Math.max(Date.now(),Date.parse(data.now));
      const end=start+Number(budget.value)*60000;
      const candidates=[];
      for(const t of ctx.execution.cards) {
        if(t.conflict || t.restricted) continue;
        for(const p of t.parts) candidates.push({title:t.title,part:p,id:"adopted:"+t.id+":"});
      }
      for(const t of data.preparation||[]) {
        for(const p of t.saved) if(!t.changed && !t.collisions)
          candidates.push({title:t.title,part:p,id:"prep:"+t.id+":"});
      }
      const available=candidates.filter(({part:p,id})=>{
        const a=Date.parse(p.at), b=a+p.minutes*60000;
        if(a<start || b>end || (p.location && p.location!==where.value.trim())) return false;
        if(!data.available.some(w=>Date.parse(w.start)<=a && Date.parse(w.end)>=b)) return false;
        if(data.requested?.stop_at && b>Date.parse(data.requested.stop_at)) return false;
        return !data.busy.some(w=>!(w.id||"").startsWith(id) && a<Date.parse(w.end) && b>Date.parse(w.start));
      }).sort((a,b)=>a.part.at.localeCompare(b.part.at));
      const match=available[0];
      out.textContent=match ? match.title+" · "+date(match.part.at)+" 开始，"+match.part.minutes+" 分钟。":
        "没有能完整放进这段空闲时间的已确认安排，可以休息。";
    };
    controls.append(budget,mk("span","分钟"),where,btn("查找合适时段",run));
    box.append(mk("p","只查已保存的时段，排除地点不符、需设备或有前置条件的工作。","muted"),controls,out);
    return box;
  }
  function render(data,preview) {
    if(!ctx?.execution || busy) return;
    const x=ctx.execution;
    work.hidden=false;
    const group=mk("div","","run-inline");
    group.append(mk("strong","执行回顾"),mk("span","昨日投入 "+x.yesterday+" 分钟 · 今日 "+x.today+" 分钟 · 明日 "+x.tomorrow.length+" 项到期或开始"));
    if (x.yesterday || x.today || x.tomorrow.length) work.append(group);
    impact(x);
    const issues=[...x.issues];
    if(ctx.source_health?.error_sources) issues.push(ctx.source_health.error_sources+" 个来源有异常，请回主页核对同步完整度。");
    if(x.cards.length && data.coverage?.unknown) issues.push("有待补时长，请检查可用时间。");
    if(issues.length) work.append(mk("p",issues.join("　"),"run-urgent"));
    if(x.tomorrow.length) {
      const next=section("明日清单");
      for(const t of x.tomorrow) next.append(mk("p",date(t.at)+" · "+t.title));
      work.append(next);
    }
    if(x.cards.length || data.preparation?.some(t=>t.saved.length)) work.append(shortSession(data));
    for(const t of x.cards) work.append(card(t,preview));
    samples(x);
    branches(data,preview);
    work.hidden = !work.childElementCount;
  }
  window.PlannerTools={context,invalidate,render};
})();
