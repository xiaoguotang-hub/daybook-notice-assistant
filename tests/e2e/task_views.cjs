// node tests/e2e/task_views.cjs (Playwright + Edge). PWDRIVER may point to Python Playwright's driver/package.
// Always use an intercepted test origin, never the running application or a real task database.
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.PWDRIVER || "playwright");
const web = path.resolve(__dirname, "../../notice_app/web");
const origin = "http://daybook.test";
const today = "2032-02-29";
const themes = ["rhine", "orbit", "folio", "blue", "garden", "tide", "farwave"];
const reviewActions = ["confirm", "done", "snooze", "edit-task", "dismiss"];

function task(id, title, status) {
  const closed = ["done", "dismissed"].includes(status);
  return {
    id, title, category: "work", user_status: closed ? status : "open",
    ai_status: closed ? "must_do" : status, display_status: status,
    deadline: { at: today + "T19:00:00+08:00", precision: "datetime" },
    action: "检查实验数据", steps: [], evidence: [], uncertainties: [], review_reasons: []
  };
}

function mockState() {
  const tasks = [
    task("review", "核对最终提交版本 " + "LongTitle0123".repeat(10), "needs_review"),
    task("accept", "登记小组成员", "needs_review"),
    task("ignore", "填写参会回执", "needs_review"),
    task("later", "核对材料清单", "needs_review"),
    { ...task("undated", "未定提交时间", "needs_review"), deadline: null },
    task("active", "处理实验报告", "must_do"),
    task("old1", "已交周报", "done"),
    task("old2", "已结课题 " + "很长的任务名称".repeat(16), "done"),
    task("old3", "已交周报附表", "done"),
    task("old4", "项目总结", "done"),
    task("hidden", "已忽略通知", "dismissed")
  ];
  return { ok: true, tasks, runtime: {}, settings: {}, sources: [], category_rules: [["work", "作业与文稿"]],
    capacity: [], wechat: {}, reminders: { inbox: [] } };
}

async function mockApp(page, state, writes, errors) {
  await page.route("**/*", route => {
    const req = route.request(), url = new URL(req.url()), u = url.pathname;
    const json = data => route.fulfill({ json: data });
    if (url.origin !== origin) {
      errors.push("Unexpected network request: " + url.origin);
      return route.abort();
    }
    if (u === "/api/planner/context")
      return json({ ok: true, horizon: { start: today, end: "2032-03-07" }, tasks: [], fixed: [], missing: [] });
    if (u === "/api/planner/preview" && req.method() === "POST") return json({ ok: false, error: "离线试算" });
    if (req.method() === "GET") {
      if (u.startsWith("/api/")) return json(u === "/api/state" ? state : { ok: true, backups: [] });
      const file = u === "/" ? "index.html" : u === "/favicon.ico" ? "assets/daybook.ico" :
        ["/assets/garden.jpg", "/assets/garden-moon.png"].includes(u) ? u.slice(1) : path.basename(u);
      return route.fulfill({ path: path.join(web, file), headers: {
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
      } });
    }
    const single = /^\/api\/tasks\/(\w+)\/(confirm|status|snooze)$/.exec(u);
    if (req.method() !== "POST" || (!single && u !== "/api/tasks/bulk")) {
      errors.push(req.method() + " " + u);
      return route.abort();
    }
    const body = req.postDataJSON();
    writes.push({ path: u, body });
    const ids = single ? [single[1]] : body.ids;
    const action = single ? single[2] : body.action;
    const items = state.tasks.filter(t => ids.includes(t.id));
    if (action === "undo" && body.undo === "offline" && state.recentlyCleared) {
      state.tasks.push(...state.recentlyCleared);
      delete state.recentlyCleared;
      return json({ ok: true });
    }
    if (action === "clear_done") {
      state.recentlyCleared = items;
      state.tasks = state.tasks.filter(t => !ids.includes(t.id));
      return json({ ok: true, undo: "offline" });
    }
    for (const item of items) {
      if (action === "confirm") {
        item.review_confirmed = true;
        item.display_status = "must_do";
      } else if (action === "snooze") {
        item.snooze_active = true;
        item.snoozed_until = today + "T09:00:00+08:00";
      } else {
        const status = action === "restore_done" ? "open" : body.status || action;
        item.user_status = status;
        item.display_status = status === "open" ? item.ai_status : status;
      }
    }
    return json({ ok: true, task: items[0], undo: "offline" });
  });
}

async function checkWidth(page, label) {
  const overflow = await page.evaluate(async () => {
    await document.fonts.ready;
    const bad = [], width = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth > width + 1) bad.push("document");
    const targets = "#desk-tasks, #task-filters, #task-list, .task-card, .task-title, .task-select, " +
      ".task-actions button, #bulk-select-all, #bulk-bar, #bulk-bar button";
    for (const el of document.querySelectorAll(targets)) {
      const rect = el.getBoundingClientRect();
      if (rect.width && (rect.left < -1 || rect.right > width + 1))
        bad.push([el.id || el.className, rect.left, rect.right, width]);
    }
    return bad;
  });
  assert.deepEqual(overflow, [], label);
}

async function run() {
  const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || "msedge" });
  const errors = [], writes = [];
  try {
    const page = await browser.newPage({ locale: "zh-CN", timezoneId: "Asia/Shanghai", reducedMotion: "reduce",
      serviceWorkers: "block", viewport: { width: 1280, height: 800 } });
    page.setDefaultTimeout(4500);
    page.on("dialog", dialog => dialog.accept());
    page.on("pageerror", e => errors.push(e.message));
    page.on("console", m => { if (m.type() === "error") errors.push(m.text().slice(0, 160)); });
    await page.clock.setFixedTime(new Date(today + "T08:00:00+08:00"));
    const state = mockState();
    await mockApp(page, state, writes, errors);
    const find = s => page.locator(s);
    const click = s => find(s).click();
    const tab = name => click("#tabs [data-status=" + name + "]");
    const card = id => '#task-list [data-task-id="' + id + '"]';
    const button = (id, action) => card(id) + ' button[data-action="' + action + '"]';
    const boxes = checked => find("#task-list .task-select" + (checked ? ":checked" : ""))
      .evaluateAll(nodes => nodes.map(n => n.dataset.selectTask).sort());
    const buttons = () => find("#bulk-bar button:visible").evaluateAll(nodes => nodes.map(n => n.id).sort());
    const selectDone = find("#bulk-select-done-all");
    const mixed = () => selectDone.evaluate(box => box.indeterminate);
    const reset = async () => {
      await find("#bulk-bar").waitFor({ state: "hidden" });
      assert.deepEqual(await boxes(true), []);
    };
    const post = async (selector, endpoint, body) => {
      const count = writes.length;
      await Promise.all([
        page.waitForResponse(r => r.url() === origin + endpoint && r.request().method() === "POST"),
        click(selector)
      ]);
      assert.deepEqual(writes.slice(count), [{ path: endpoint, body }]);
    };

    await page.goto(origin + "/");
    await click("#desk-list");
    await find("#task-filters").waitFor();
    for (const theme of themes) {
      await click("#open-settings");await click('[data-settings-pane="theme"]');
      assert.equal(await find("[data-theme-choice]").count(), themes.length);
      await click('[data-theme-choice="' + theme + '"]');
      await page.keyboard.press("Escape");
      await find('html[data-theme="' + theme + '"] #desk-tasks').waitFor();
      for (const width of [1280, 375]) {
        const label = theme + " " + width;
        await page.setViewportSize({ width, height: 800 });
        await tab("review");
        await reset();
        const details = find(card("review") + " .task-more");
        await details.waitFor();
        assert.equal(await details.evaluate(el => el.open), false, label);
        for (const action of reviewActions) {
          const btn = find(button("review", action));
          assert(await btn.isVisible(), label + " collapsed " + action);
          await btn.click({ trial: true });
        }
        assert.equal(await details.evaluate(el => el.open), false);
        await checkWidth(page, label + " review");
        const summary = details.locator(":scope > summary");
        await summary.click();
        assert(await details.evaluate(el =>
          el.getBoundingClientRect().top >= el.parentElement.querySelector(".task-actions").getBoundingClientRect().bottom - 1
        ), label + " expanded details must follow actions");
        await checkWidth(page, label + " expanded");
        await summary.click();
        await tab("done");
        assert.deepEqual(await boxes(false), ["old1", "old2", "old3", "old4"], label);
        assert(await find(button("old2", "reopen")).isVisible());
        await click(card("old1") + " .task-select");
        assert.deepEqual(await boxes(true), ["old1"]);
        assert(await selectDone.isVisible() && await mixed(), label + " partial selection");
        await selectDone.click();
        assert(await selectDone.isChecked() && !(await mixed()), label + " select all");
        assert.deepEqual(await boxes(true), ["old1", "old2", "old3", "old4"]);
        assert.deepEqual(await buttons(), ["bulk-clear-done", "bulk-restore-done"]);
        await checkWidth(page, label + " done");
        for (const id of ["#bulk-clear-done", "#bulk-restore-done"]) await find(id).click({ trial: true });
        await selectDone.click();
        await reset();
        await click("#bulk-select-all");
        await tab("open");
        await reset();
        await tab("done");
        await reset();
      }
      await page.setViewportSize({ width: 1280, height: 800 });
      console.log(theme + " task layouts passed");
    }
    assert.deepEqual(writes, []);

    // Deselect individually and narrow a selection. No hidden item may be submitted.
    await click(card("old2") + " .task-select");
    await click(card("old2") + " .task-select");
    await reset();
    await click("#bulk-select-all");
    await click("#bulk-select-all");
    await reset();
    await click("#bulk-select-all");
    await find("#task-search").fill("已交周报");
    await find(card("old2")).waitFor({ state: "detached" });
    assert.deepEqual(await boxes(true), ["old1", "old3"]);
    await post("#bulk-clear-done", "/api/tasks/bulk", { action: "clear_done", ids: ["old1", "old3"] });
    await reset();
    await find("#task-search").fill("");
    await find(card("old2")).waitFor();
    assert.deepEqual(await boxes(false), ["old2", "old4"]);
    await reset();
    await click("#bulk-select-all");
    await post("#bulk-restore-done", "/api/tasks/bulk", { action: "restore_done", ids: ["old2", "old4"] });
    await reset();
    await tab("all");
    await find(card("old2") + " .task-select").waitFor();
    for (const id of ["hidden", "old1", "old3"]) assert.equal(await find(card(id)).count(), 0);

    // Real clicks on the compact cards. Do not expand a single details element.
    await tab("review");
    assert.equal(await find(button("undated", "confirm")).count(), 0);
    assert.equal(await find(button("undated", "edit-task")).innerText(), "补充时间");
    await click(button("review", "edit-task"));
    await find("#edit-dialog[open]").waitFor();
    assert.equal(await find("#edit-task-id").inputValue(), "review");
    await page.keyboard.press("Escape");
    await click(button("later", "snooze"));
    await post("#snooze-dialog [data-snooze-minutes='60']", "/api/tasks/later/snooze", { hours: 1 });
    await find(button("later", "unsnooze")).waitFor();
    await post(button("accept", "confirm"), "/api/tasks/accept/confirm", { confirmed: true });
    await find(card("accept")).waitFor({ state: "detached" });
    await post(button("ignore", "dismiss"), "/api/tasks/ignore/status", { status: "dismissed" });
    await find(card("ignore")).waitFor({ state: "detached" });
    await post(button("review", "done"), "/api/tasks/review/status", { status: "done" });
    await find(card("review")).waitFor({ state: "detached" });

    await tab("open");
    await click("#bulk-select-all");
    assert.equal(await selectDone.isVisible(), false);
    assert.deepEqual(await boxes(true), ["accept", "active", "later", "old2", "old4", "undated"]);
    assert.deepEqual(await buttons(), ["bulk-clear", "bulk-dismiss", "bulk-done", "bulk-snooze"]);
    await click("#bulk-clear");
    await reset();
    await click(card("old2") + " .task-select");
    await click("#bulk-snooze");
    await post("#snooze-dialog [data-snooze-minutes='60']", "/api/tasks/bulk",
      { action: "snooze", ids: ["old2"], hours: 1 });
    await reset();
    await find(button("old2", "unsnooze")).waitFor();
    await click(card("old4") + " .task-select");
    await post("#bulk-dismiss", "/api/tasks/bulk", { action: "dismissed", ids: ["old4"] });
    await reset();
    await click(card("active") + " .task-select");
    await post("#bulk-done", "/api/tasks/bulk", { action: "done", ids: ["active"] });
    await reset();
    await tab("done");
    assert.deepEqual(await boxes(false), ["active", "review"]);
    await reset();

    // When a page disappears, selection never crosses to the page behind it.
    for (let i = 0; i < 51; i++) state.tasks.push(task("archive" + i, "历史 " + i, "done"));
    await page.reload();
    await click("#desk-list");
    await tab("done");
    await click("#bulk-select-all");
    const firstPage = await boxes(true);
    assert.equal(firstPage.length, 50);
    await find("#task-list .brief-foot button").last().click();
    await reset();
    const lastPage = await boxes(false);
    assert.equal(lastPage.length, 3);
    assert(lastPage.every(id => !firstPage.includes(id)));
    await click("#bulk-select-all");
    const ids = state.tasks.filter(t => lastPage.includes(t.id)).map(t => t.id);
    await post("#bulk-clear-done", "/api/tasks/bulk", { action: "clear_done", ids });
    await reset();
    assert.deepEqual(await boxes(false), firstPage);
    await post(".toast button", "/api/tasks/bulk", { ids, action: "undo", undo: "offline" });
    await find("#task-list .brief-foot").waitFor();
    await reset();

    // Explicit archive selection can cross pages. The toolbar acts on this page only.
    assert(await selectDone.isVisible());
    await selectDone.click();
    assert.match(await find("#bulk-count").innerText(), /跨页已选 53 \/ 53/);
    await selectDone.click();
    await reset();
    const pageButtons = find("#task-list .brief-foot button");
    await click("#bulk-select-all");
    assert(await mixed());
    await selectDone.click();
    assert.match(await find("#bulk-count").innerText(), /跨页已选 53 \/ 53/);
    await pageButtons.first().click();
    assert.equal((await boxes(true)).length, 50);
    await click("#bulk-select-all");
    assert.equal((await boxes(true)).length, 0);
    assert.match(await find("#bulk-count").innerText(), /跨页已选 3 \/ 53/);
    await selectDone.click();
    await selectDone.click();
    await reset();
    await click("#bulk-select-all");
    await selectDone.click();
    await pageButtons.last().click();
    assert.equal((await boxes(true)).length, 3);
    await find("#task-search").fill("历史");
    assert.equal((await boxes(true)).length, 50);
    assert(await mixed());
    await selectDone.click();
    assert.match(await find("#bulk-count").innerText(), /跨页已选 51 \/ 51/);
    const archiveIds = state.tasks.filter(t => t.id.startsWith("archive")).map(t => t.id);
    await post("#bulk-clear-done", "/api/tasks/bulk", { action: "clear_done", ids: archiveIds });
    await reset();
    await find("#task-search").fill("");
    assert.deepEqual(await boxes(false), ["active", "review"]);

    // Never truncate a large archive or silently split it into multiple writes.
    for (let i = 0; i < 499; i++) state.tasks.push(task("limit" + i, "测试 " + i, "done"));
    await page.reload();
    await click("#desk-list");
    await tab("done");
    const requests = writes.length;
    await click("#bulk-select-all");
    assert(await selectDone.isDisabled());
    assert(await find("#bulk-limit").isVisible());
    assert.match(await find("#bulk-count").innerText(), /50 \/ 501/);
    await click("#bulk-select-all");
    await reset();
    await find("#task-search").fill("测试");
    await click("#bulk-select-all");
    assert(await selectDone.isEnabled());
    assert.equal(await find("#bulk-limit").isVisible(), false);
    await selectDone.click();
    assert.match(await find("#bulk-count").innerText(), /跨页已选 499 \/ 499/);
    await tab("open");
    await reset();
    // Garden changes typography and grouping in place. Navigation, selections and
    // disclosures survive a layout change, but a different theme has no date rail.
    state.tasks = Array.from({length:24}, (_, i) => {
      const item = task("garden" + i, "课题进度 " + i, i % 2 ? "must_do" : "needs_review");
      item.deadline.at = "2032-03-" + String(1 + Math.floor(i / 2)).padStart(2, "0") + "T12:00:00+08:00";
      return item;
    });
    await page.reload();
    await click("#desk-list");
    await page.evaluate(() => window.NoticeTheme.apply("garden"));
    await tab("open");
    const mode = name => find("#garden-mode [data-layout=" + name + "]");
    await find("#garden-dates button").first().waitFor();
    assert.equal(await find("#garden-dates button").count(),12);
    await find("#garden-dates button").nth(6).click();
    await find("#garden-dates button[aria-current][aria-controls=garden-day-6]").waitFor();
    const dateY = (await find("#garden-day-6").boundingBox()).y;
    const toolbar = await find("#task-filters").boundingBox();
    assert(dateY >= toolbar.y + toolbar.height - 1 && dateY < toolbar.y + toolbar.height + 30);
    await click(card("garden12") + " .task-select");
    for (const width of [1440, 1100, 790, 550, 375]) {
      await page.setViewportSize({ width, height:800 });
      for (const layout of ["index", "scroll"]) {
        await mode(layout).click();
        assert.equal(await mode(layout).getAttribute("aria-pressed"), "true");
        assert.deepEqual(await boxes(true), ["garden12"]);
        await checkWidth(page, "Garden " + layout + " " + width);
        for (const action of reviewActions) await find(button("garden0", action)).click({trial:true});
      }
    }
    await mode("index").click();
    await page.reload();
    await click("#desk-list");
    await find("#task-list .task-select").first().waitFor();
    assert.equal(await mode("index").getAttribute("aria-pressed"), "true");
    await page.evaluate(() => window.NoticeTheme.apply("blue"));
    assert.equal(await find(".garden-day").count(), 0);
    assert.equal(await mode("index").isVisible(), false);
    assert.equal(writes.length, requests);
    assert.deepEqual(errors, []);
    console.log("Task actions, scoped selection and bulk requests passed");
  } catch (error) {
    if (errors.length) console.error(errors);
    throw error;
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
