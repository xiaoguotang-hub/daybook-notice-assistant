// One clock for the visible illustration. The underlying artwork also works without it.
(() => {
  "use strict";
  if (!document.addEventListener || !window.matchMedia || !window.IntersectionObserver || !window.ResizeObserver) return;
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  const key = "notice-assistant.motion";
  const modes = ["full", "light", "static"];
  function read(name) { try { return localStorage.getItem(name); } catch { return null; } }
  function save(name, value) { try { localStorage.setItem(name, value); } catch {} }
  const normalize = mode => modes.includes(mode) ? mode : "full";
  let preference = normalize(read(key));
  const mode = () => media.matches ? "static" : preference;
  const scenes = new Map(), phases = new Map();
  let active, frame, last, due, hourTimer, transition;
  const html = document.documentElement;
  function updateSky() {
    clearTimeout(hourTimer);
    delete html.dataset.daylight;
    if (document.hidden || !active?.art.matches(".fh-print,.fo-print")) return;
    const now = new Date(), hour = now.getHours();
    html.dataset.daylight = hour < 5 || hour >= 19 ? "night" : hour < 8 ? "dawn" : hour < 16 ? "day" : "sunset";
    hourTimer = setTimeout(updateSky, (60 - now.getMinutes()) * 60000 - now.getSeconds() * 1000);
  }
  function tick(now) {
    if (!active?.running) return;
    frame = requestAnimationFrame(tick);
    if (now < due - 1) return;
    const step = 1000 / (active.mode === "light" ? 15 : 30);
    due = Math.max(due + step, now + step / 2);
    const dt = Math.max(0, Math.min(100, now - last));
    last = now;
    active.time += dt / 1000;
    active.scene.draw?.(active.time);
    for (const layer of active.layers) layer.currentTime = active.time * 1000;
  }
  function playback() {
    if (!active) return;
    const play = active.visible && !document.hidden && active.mode !== "static" &&
      !(active.edition && document.getElementById("settings-dialog")?.open);
    if (active.running === play) return;
    if (active.running && !active.scene?.draw && !active.layers.length) {
      active.time += (performance.now()-active.started)/1000;
    }
    active.started = performance.now();
    active.running = play;
    active.art.toggleAttribute("data-playing", play);
    if (!play) { cancelAnimationFrame(frame); return; }
    if (!active.scene) {
      active.scene = scenes.get(active.selector)?.(active.art, active.mode === "light") || {};
      // Batch SVG style changes on the same capped clock as the procedural layers.
      // The date plate uses compositor-only CSS animations and needs no JS clock.
      const layers = active.art.getAnimations({subtree:true}).filter(anim=>anim.animationName);
      active.layers = active.art instanceof SVGElement ? layers : [];
      for (const layer of layers) layer.currentTime = active.time * 1000;
    }
    if (active.scene.draw || active.layers.length) {
      last = due = performance.now();
      tick(last);
    }
  }
  const visibility = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (active?.art !== entry.target) continue;
      active.visible = entry.isIntersecting && entry.intersectionRatio > 0;
      playback();
    }
  }, {threshold:[0,.001]});
  // Render fine wire patterns at the actual output size to prevent resampling moiré.
  const resolution = new ResizeObserver(entries=>{
    for (const {target,contentRect} of entries) {
      if (target!==active?.art || !contentRect.width || !contentRect.height) continue;
      const scale=Math.min(devicePixelRatio,2);
      const w=Math.max(1,Math.round(contentRect.width*scale));
      const h=Math.max(1,Math.round(contentRect.height*scale));
      if (target.width===w && target.height===h) continue;
      target.width=w;
      target.height=h;
      const drawing=scenes.get(active.selector)(target,active.mode==="light");
      if (active.scene) active.scene=drawing;
      drawing.draw?.(active.mode==="static"?0:active.time);
    }
  });
  function detach() {
    if (!active) return;
    visibility.disconnect();
    cancelAnimationFrame(frame);
    resolution.disconnect();
    active.visible=false;
    playback();
    phases.set(active.selector,active.time);
    // Only a mode change needs the resting frame. Other views are redrawn on entry.
    if (active.art.isConnected && mode() === "static") active.scene?.reset?.();
    active.art.removeAttribute("data-intro");
    active.art.removeAttribute("data-motion");
    active.art.removeAttribute("data-playing");
    active = null;
  }

  // Only artwork is animated between views. Controls remain in the document flow.
  let incoming, outgoing;
  function cancelTransition() {
    incoming?.cancel();
    outgoing?.remove();
    transition = null;
  }
  const easing = "cubic-bezier(.2,.72,.23,1)";
  const isEdition = () => ["garden","tide","farwave"].includes(NoticeTheme.current());
  function beforePage(from, to) {
    if (from === to) return;
    cancelTransition();
    // Editions animate their own layers. Never clone interactive controls into an exit overlay.
    if (isEdition() || !active?.running || mode() === "static" ||
        !["overview","calendar"].every(page => page === from || page === to)) return;
    transition = {theme:NoticeTheme.current(), to};
    // A detailed month or the optional grid may not have an illustration.
    const pending=transition;
    requestAnimationFrame(()=>{if (transition===pending) transition=null;});
    if (mode() !== "full") return;
    const source = active.art.querySelector(".rh-plate") || active.art;
    const rect = source.getBoundingClientRect();
    if (!rect.width) return;
    const copy = source.cloneNode(true);
    if (source.tagName === "CANVAS") copy.getContext("2d")?.drawImage(source,0,0);
    copy.setAttribute("aria-hidden","true");
    copy.inert = true;
    // The date card has its own scoped grid and the poster uses an SVG filter id.
    if (source.matches(".rh-plate")) copy.className = "motion-card";
    copy.querySelectorAll("defs,.fo-grain,text").forEach(n => n.remove());
    copy.removeAttribute("data-playing");
    copy.removeAttribute("data-motion");
    copy.classList.add("motion-out");
    Object.assign(copy.style,{left:rect.x+"px",top:rect.y+"px",width:rect.width+"px",height:rect.height+"px"});
    outgoing = copy;
    document.body.append(copy);
    const end = {
      rhine:{transform:"scale(.57,.28)"},
      orbit:{transform:"scale(1.09) rotate(4deg)"},
      folio:{clipPath:"inset(0 18% 0 59%)"},
      blue:{transform:"scale(1.08,.26)"}
    }[transition.theme];
    const out = copy.animate([{opacity:.78,clipPath:"inset(0%)"},{...end,opacity:0}],{duration:280,easing});
    out.onfinish = out.oncancel = () => copy.remove();
  }
  function enter(art) {
    if (!transition || transition.theme !== NoticeTheme.current() || mode() === "static") return;
    const calendar = transition.to === "calendar";
    const start = {
      rhine:{transform:calendar?"scale(.74)":"scale(.88,.36)"},
      orbit:{transform:calendar?"scale(.66) rotate(-9deg)":"scale(1.12) rotate(3deg)"},
      folio:{clipPath:calendar?"inset(31% 0)":"inset(0 18% 0 59%)"},
      blue:{transform:calendar?"scale(.87,1.55)":"scale(1.04,.34)"}
    }[transition.theme];
    const light = mode() === "light";
    const subject=art.querySelector(".rh-plate") || art;
    const end = start.clipPath ? {clipPath:"inset(0%)"} : {transform:"none"};
    incoming = subject.animate([{...(light?{}:start),opacity:0},{opacity:1,...end}],
      {duration:light?200:460,easing});
    transition = null;
  }
  function refresh() {
    const root = document.querySelector("#db-work:not([hidden]) #db-home:not([hidden]),#design-calendar:not([hidden])");
    let art, selector;
    if (root) for (selector of scenes.keys()) {
      art = root.querySelector(selector);
      if (art) break;
    }
    if (active && active.art === art && active.mode === mode()) return;
    // Keep data refreshes and day selections still. Replay only on a real scene change.
    const intro = active?.selector !== selector || (active?.art.hasAttribute("data-intro") && !active?.scene);
    const previous = active?.visible ? active : null;
    detach();
    if (art) {
      active = {art,selector,mode:mode(),edition:isEdition(),time:phases.get(selector) || 0,layers:[]};
      if (active.edition && intro && active.mode !== "static") {
        art.dataset.intro = "";
        active.time = 0;
      }
      if (art.matches(".hb-ribbon,.bb-mesh canvas")) resolution.observe(art);
      art.dataset.motion = active.mode;
      if (active.mode !== "static") {
        visibility.observe(art);
        if (previous?.selector === selector) {
          active.visible = true;
          playback();
          if (previous.art !== art) changeDate(previous.art,art);
        }
        enter(art);
      }
    }
    updateSky();
  }
  function changeDate(old, art) {
    const number = art.closest(".o-orbit")?.querySelector(".o-focusDay") || art.querySelector(".rh-plate b,.fo-print text");
    if (!number || old.dataset.date === art.dataset.date) return;
    number.animate([{opacity:.3,translate:"0 5px"},{opacity:1,translate:"0 0"}],{duration:210,easing});
    const marker = art.querySelector(".orbit-marker");
    if (marker && mode() === "full") {
      const angle = (+old.dataset.angle - +art.dataset.angle + 540) % 360 - 180;
      marker.animate([{transform:"rotate("+angle+"deg)"},{transform:"rotate(0deg)"}],{duration:360,easing});
    }
  }
  function settings() {
    return {preference, reduced:media.matches, mode:mode()};
  }
  function changed() {
    cancelTransition();
    refresh();
    updateSky();
    window.dispatchEvent(new Event("notice-motion"));
  }
  window.NoticeMotion = Object.freeze({
    register(selector,create) { scenes.set(selector,create); },
    beforePage, settings,
    choose(value) { preference=normalize(value); save(key,preference); changed(); }
  });
  media.addEventListener("change",changed);
  window.addEventListener("storage",event=>{
    if (event.key !== key) return;
    preference=normalize(read(key)); changed();
  });
  document.addEventListener("visibilitychange",()=>{ playback(); updateSky(); });
  document.addEventListener("DOMContentLoaded",()=>{
    const settingsDialog=document.getElementById("settings-dialog");
    if (settingsDialog) new MutationObserver(()=>{ if (active?.edition) playback(); })
      .observe(settingsDialog,{attributes:true,attributeFilter:["open"]});
    const observer = new MutationObserver(refresh);
    for (const id of ["db-work","db-home","design-calendar"]) {
      const node = document.getElementById(id);
      if (node) observer.observe(node,{attributes:true,attributeFilter:["hidden"],childList:true});
    }
    refresh();
  });
})();