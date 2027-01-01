"use strict";

// First run uses the same saved preferences, provider and source APIs as Settings.
window.createDaybookIntro = function ({state, el, postJson, needsModel, reload, toast}) {
  const byId = id => document.getElementById("intro-" + id);
  const dialog = document.getElementById("intro");
  const form = byId("form"), fields = byId("fields"), status = byId("status");
  const next = byId("next"), back = byId("back"), skip = byId("skip");
  const enabled = () => state.data.sources.filter(s => s.enabled);
  const active = () => state.data.settings.provider_profiles?.find(p => p.active);
  const progressKey = "daybook.intro.inProgress";
  let step, busy = false, checked = false, submit;
  const note = text => el("p", {class:"intro-note"}, text);
  const input = (id, placeholder, attrs={}) => el("input", {
    id:"intro-" + id, placeholder, autocomplete:"off", required:true, ...attrs
  });
  const field = (name, control) => el("label", {class:"intro-field"}, name, control);

  // The artwork uses theme tokens; all paths are decorative and non-interactive.
  for (const theme of ["blue","tide"]) {
    const host = dialog.querySelector(".intro-" + theme);
    for (let i=0; i<22; i++) {
      const path = document.createElementNS(host.namespaceURI,"path");
      const y = 48 + 4*i;
      path.setAttribute("d", theme === "blue"
        ? `M-16 ${y}C62 ${160-i*7} 104 ${-92+i*12} 260 ${143-i*4}`
        : `M-10 ${y}H52L70 ${y-18}L95 ${y+10}L122 ${y-44}L151 ${y+6}L176 ${y-9}L192 ${y}H258`);
      host.append(path);
    }
  }

  function renderModel() {
    if (!needsModel(state.data)) {
      byId("title").textContent = "模型已配置";
      byId("lead").textContent = "同步时，模型会从群通知中提取任务、时间和地点。";
      fields.append(el("strong", {}, active()?.name || "当前供应商"),
        note(active()?.model || state.data.settings.model || "已保存 API Key"),
        note("本次沿用当前设置。需要更换时，在「设置 → 模型 API」中修改。"));
      next.textContent = "选择群聊";
      submit = () => showStep(2);
      return;
    }
    byId("title").textContent = "让群通知变成待办";
    byId("lead").textContent = "AI 会从群通知中提取任务和截止时间。暂时没有密钥？跳过引导也能手动记事。";
    const presets = state.data.settings.providers || [];
    const select = el("select",{id:"intro-provider"},presets.map(p=>el("option",{value:p.id},p.name)));
    if (presets.some(p=>p.id===active()?.preset)) select.value = active().preset;
    const preset = () => presets.find(p=>p.id===select.value);
    const link = el("a",{target:"_blank",rel:"noopener noreferrer"},"获取 API Key ↗");
    const base = input("base","https://…",{type:"url",spellcheck:"false"});
    const baseRow = field("接口地址（Base URL）",base);
    const key = input("key","粘贴供应商提供的密钥",{type:"password",autocomplete:"new-password"});
    const model = input("model","填写模型名，或点右侧获取",{list:"intro-models",maxlength:80,spellcheck:"false"});
    const options = el("datalist",{id:"intro-models"});
    const fetchButton = el("button",{type:"button",id:"intro-fetch"},"获取模型");
    const endpoint = () => ({provider:select.value,base_url:base.value.trim(),api_key:key.value.trim()});
    function resetModels() {
      options.replaceChildren();
      model.value = "";
      status.textContent = "";
    }
    select.onchange = () => {
      key.value = "";
      resetModels();
      baseRow.hidden = base.disabled = select.value !== "custom";
      base.value = preset()?.base_url || "";
      link.hidden = !preset()?.api_key_url;
      if (!link.hidden) link.href = preset().api_key_url;
      else link.removeAttribute("href");
    };
    select.onchange();
    if (select.value === active()?.preset) {
      model.value = active().model || "";
      if (!base.disabled) base.value = active().base_url || "";
    }
    base.oninput = () => {key.value=""; resetModels();};
    key.oninput = () => {options.replaceChildren(); status.textContent="";};
    fetchButton.onclick = () => {
      if ((!base.disabled && !base.reportValidity()) || !key.reportValidity()) return;
      return perform(fetchModels, model);
    };
    async function fetchModels() {
      status.textContent = "正在获取可用模型…";
      const result = await postJson("/api/settings/provider/models",endpoint());
      const names = result.models || [];
      options.replaceChildren(...names.map(value=>el("option",{value})));
      model.value = names.length === 1 ? names[0] : "";
      status.textContent = names.length > 1 ? "点开模型输入框选择一个模型。" :
        names.length ? "已填入唯一可用的模型。" : "未找到模型，请手动填写。";
    }
    fields.append(field("模型供应商",select),baseRow,
      el("div",{class:"intro-key"},field("API Key",key),link),
      el("div",{class:"intro-model-row"},field("模型",model),fetchButton),options,
      note("测试只发送一句固定短句，可能产生少量费用。通过后会将密钥保存在本机。"));
    next.textContent = "测试并保存";
    submit = async () => {
      const params = {...endpoint(),model:model.value.trim()};
      if (!params.api_key || !params.model) throw new Error("请填写 API Key 和模型名。");
      status.textContent = "正在测试模型连接…";
      await postJson("/api/settings/providers/test",params);
      status.textContent = "连接成功，正在保存…";
      const existing = active();
      const saved = await postJson("/api/settings/providers/save", {
        ...(existing && existing.preset===params.provider ? {id:existing.id} : {}),
        preset:params.provider, name:preset().name, base_url:params.base_url,
        model:params.model,api_key:params.api_key
      });
      key.value = "";
      if (!saved.profile.active) await postJson("/api/settings/providers/activate",{id:saved.profile.id});
      await reload();
      if (needsModel(state.data)) throw new Error("暂时无法确认保存结果，请到模型设置检查。");
      showStep(2);
    };
  }

  function renderGroups() {
    const groups = enabled();
    byId("title").textContent = groups.length ? "已选择群聊" : "选一个常用群";
    byId("lead").textContent = "只同步你启用的群。添加后不会立即读取，以后可以在「设置 → 群聊监听」中增减。";
    if (groups.length) {
      fields.append(el("strong",{},`已启用 ${groups.length} 个群`),
        el("ul",{class:"intro-groups"},groups.map(s=>el("li",{},s.conversation_name))));
      next.textContent = "下一步";
      submit = () => showStep(3);
      return;
    }
    const platform = el("select",{id:"intro-platform"},el("option",{value:"wechat"},"微信"),el("option",{value:"qq"},"QQ"));
    const name = input("group","填写完整群名，不含末尾人数",{maxlength:80});
    const room = input("room","请输入 QQ 群号",{inputmode:"numeric",maxlength:15});
    const account = input("account","请输入自己的 QQ 号",{inputmode:"numeric",maxlength:15});
    const numbers = el("div",{class:"intro-numbers"},field("QQ 群号",room),field("本人 QQ 号",account));
    const help = note("");
    platform.onchange = () => {
      const qq = platform.value === "qq";
      numbers.hidden = room.disabled = account.disabled = !qq;
      name.value = status.textContent = "";
      name.placeholder = qq ? "输入 QQ 群名称" : "填写完整群名，不含末尾人数";
      help.textContent = qq ? "QQ 需要另行配置导入工具，请先按使用指南完成配置。" :
        "可从微信群聊信息中复制群名。请先登录电脑版微信，并安装 Windows 简体中文 OCR。";
    };
    platform.onchange();
    fields.append(field("消息来源",platform),field("群名称",name),numbers,help);
    next.textContent = "添加并继续";
    submit = async () => {
      const qq = platform.value === "qq";
      const data = {name:name.value.trim()};
      if (qq) Object.assign(data,{room:room.value.trim(),account:account.value.trim()});
      await postJson(qq ? "/api/qq/group/add" : "/api/wechat/group/add",data);
      await reload();
      if (!enabled().length) throw new Error("未检测到已启用的群，请在群聊监听中检查。");
      showStep(3);
    };
  }

  function renderSync() {
    const sources = enabled();
    byId("title").textContent = "准备好同步了";
    byId("lead").textContent = `本次会读取全部 ${sources.length} 个启用的群。你也可以稍后点首页的「立即同步」。`;
    const tips = [
      sources.some(s=>s.visual || s.platform==="wechat") && "请先登录电脑版微信。读取时微信会切到前台，请等置顶提示消失后再操作键鼠。",
      sources.some(s=>s.platform==="qq") && "请确认 QQ 已登录，导入工具已配置。",
      "与通知相关的消息和个人档案会发送给所选模型，可能产生费用。",
      "同步后打开「任务清单」核对待确认事项，已确定日期的安排可以在日历中查看。"
    ];
    fields.append(el("ul",{class:"intro-tips"},tips.filter(Boolean).map(text=>el("li",{},text))));
    next.textContent = "立即同步";
    if (!state.data.runtime?.worker_running || state.data.runtime.syncing) {
      next.disabled = true;
      status.textContent = state.data.runtime?.syncing ? "当前正在同步。" : "同步服务暂未启动，可以先完成设置。";
    }
    submit = async () => {
      if (needsModel(state.data) || !enabled().length || state.data.runtime?.syncing) {
        throw new Error("当前设置或同步状态已改变，请稍后从首页同步。");
      }
      await postJson("/api/sync",{});
      await finish("已请求同步，稍后请在任务清单查看结果。");
    };
  }

  function showStep(n) {
    step = n;
    fields.replaceChildren();
    status.textContent = "";
    next.disabled = false;
    back.hidden = step === 1;
    skip.textContent = step === 3 ? "完成，稍后同步" : "跳过引导";
    [...dialog.querySelectorAll(".intro-rail li")].forEach((li,i) => {
      li.dataset.done = String(i+1 < n);
      if (i+1 === n) li.setAttribute("aria-current","step");
      else li.removeAttribute("aria-current");
    });
    [renderModel,renderGroups,renderSync][n-1]();
    byId("title").focus({preventScroll:true});
    dialog.querySelector(".intro-sheet").scrollTop = 0;
  }

  async function perform(action, focus) {
    if (busy || !dialog.open) return;
    busy = form.inert = true;
    form.setAttribute("aria-busy","true");
    const start = step;
    try {
      await action();
    } catch (error) {
      status.textContent = error.message || "操作失败，请重试。";
    } finally {
      busy = form.inert = false;
      form.removeAttribute("aria-busy");
      if (dialog.open) {
        if (step !== start) byId("title").focus({preventScroll:true});
        else if (focus) focus.focus();
        if (status.textContent) status.scrollIntoView({block:"nearest"});
      }
    }
  }
  async function finish(message) {
    // Close even if the preference cannot be written. Never retry a submitted sync.
    if (!state.data.desktop_preferences?.tutorial_finished) {
      try {
        const result = await postJson("/api/desktop/preferences",{tutorial_finished:true});
        state.preferenceRevision++;
        state.data.desktop_preferences = result.preferences;
        state.etag = null;
      } catch {
        toast("引导状态未能保存，下次可能再次显示。",{error:true});
      }
    }
    try { localStorage.removeItem(progressKey); } catch {}
    dialog.close();
    fields.replaceChildren();
    if (message) toast(message);
  }
  function open() {
    if (!state.data || busy || dialog.open) return;
    checked = true;
    document.getElementById("setup-guide").hidden = true;
    if (!state.data.desktop_preferences?.tutorial_finished) {
      try { localStorage.setItem(progressKey,"1"); } catch {}
    }
    dialog.showModal();
    showStep(1);
  }
  function onFirstLoad(data) {
    if (checked || !data || state.connectionError || data.runtime?.syncing) return;
    const prefs = data.desktop_preferences;
    if (prefs?.tutorial_finished !== false) return;
    let resume = false;
    try { resume = localStorage.getItem(progressKey)==="1"; } catch {}
    const fresh = !data.tasks.length && !data.sources.length && needsModel(data);
    if (!fresh && !resume) return;
    if (!document.querySelector("dialog[open]")) open();
  }
  form.onsubmit = event => {event.preventDefault(); perform(submit);};
  back.onclick = () => showStep(step-1);
  skip.onclick = () => perform(()=>finish(step===3 ? "设置已完成，随时可以同步。" : "可在设置中重新体验新手引导。"));
  dialog.oncancel = event => {event.preventDefault(); skip.click();};
  return {open,onFirstLoad};
};
