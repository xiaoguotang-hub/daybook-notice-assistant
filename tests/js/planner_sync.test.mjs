// Dependency-free Node regression tests for the pure parts of planner.js:
// PDF timetable content diff (#12) and multi-tab local draft sync (#13).
//
// planner.js is a browser IIFE, so we evaluate it in a vm context that only
// provides document/localStorage stubs and the explicit __PLANNER_TEST_API__
// seam.  The real browser flow is covered by tests/e2e/pdfdraft_ui_e2e.mjs.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..", "..");
const SOURCE = fs.readFileSync(path.join(ROOT, "notice_app", "web", "planner.js"), "utf8");
const KEY = "notice_assistant.planner.draft.v1";

function loadApi() {
  const document = {
    readyState: "loading",
    hidden: false,
    addEventListener() {},
    getElementById() { return null; },
    querySelector() { return null; },
  };
  const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  const context = { __PLANNER_TEST_API__: true, document, localStorage, console };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "planner.js" });
  assert.ok(context.PlannerDraftTestApi, "planner.js exposes the test seam inside the vm context");
  return context.PlannerDraftTestApi;
}

const api = loadApi();
const plain = (value) => JSON.parse(JSON.stringify(value));

function memoryStorage(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    writes: 0,
    getItem(key) { return data.has(key) ? data.get(key) : null; },
    setItem(key, value) { this.writes += 1; data.set(key, String(value)); },
    removeItem(key) { data.delete(key); },
    raw(key) { return data.get(key); },
  };
}

function pdfRule(overrides = {}) {
  return {
    id: "pdf-gaoshu-1",
    title: "高等数学 A",
    weekday: 1,
    start: "08:00",
    end: "09:35",
    weeks: "all",
    week_list: [1, 2],
    week_text: "1–2周",
    location: "综合一号 A101",
    teachers: ["张老师"],
    resources: [],
    source: "pdf",
    ...overrides,
  };
}

function manualRule(overrides = {}) {
  return {
    id: "rule-manual-1",
    title: "手填课程",
    weekday: 5,
    start: "19:00",
    end: "20:00",
    weeks: "all",
    skip_exam_weeks: false,
    location: "手填教室 101",
    resources: [],
    week_list: [],
    week_text: "",
    teachers: [],
    source: "",
    manual_override: false,
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// #12 PDF timetable content diff
// ---------------------------------------------------------------------------
test("#12 same-id weeks change 1–2 → 1–3 is a content change, applied once, idempotent", () => {
  const oldRule = pdfRule();
  const newRule = pdfRule({ week_list: [1, 2, 3], week_text: "1–3周" });
  const first = api.diffPdfTimetable([oldRule], [newRule]);
  assert.equal(first.actionable, 1, "one actionable change");
  assert.equal(first.changed.length, 1);
  assert.equal(first.added.length, 0);
  assert.equal(first.removed.length, 0);
  assert.deepEqual(plain(first.changed[0].fields.map((field) => field.label)), ["周次"]);
  assert.equal(first.changed[0].fields[0].old, "1–2周");
  assert.equal(first.changed[0].fields[0].next, "1–3周");
  assert.equal(first.changed[0].idChanged, false);

  const applied = api.applyPdfTimetableDiff([oldRule], [], first);
  assert.equal(applied.weekly_classes.length, 1, "no duplicate rule added");
  const updated = applied.weekly_classes[0];
  assert.equal(updated.id, "pdf-gaoshu-1", "same-id week change keeps its identity");
  assert.deepEqual(plain(updated.week_list), [1, 2, 3], "week 3 is now part of the rule");
  assert.equal(updated.week_text, "1–3周");
  assert.equal(updated.manual_override, false);

  const again = api.diffPdfTimetable(plain(applied.weekly_classes), [newRule]);
  assert.equal(again.actionable, 0, "re-importing the same PDF has nothing to apply");
  assert.equal(again.unchanged.length, 1);
  assert.equal(again.changed.length + again.added.length + again.removed.length, 0);
  const reapplied = api.applyPdfTimetableDiff(plain(applied.weekly_classes), [], again);
  assert.equal(reapplied.weekly_classes.length, 1, "idempotent: still one rule");
});

test("#12 moved weekday/time/classroom is a change (not add+remove), remaps exceptions", () => {
  const oldRule = pdfRule({ id: "pdf-physics-old", title: "大学物理", week_list: [1, 2, 3, 4], week_text: "1–4周" });
  const moved = pdfRule({
    id: "pdf-physics-new", title: "大学物理", weekday: 3, start: "10:05", end: "11:40",
    location: "综合二号 B202", week_list: [1, 2, 3, 4], week_text: "1–4周",
  });
  const diff = api.diffPdfTimetable([oldRule], [moved]);
  assert.equal(diff.actionable, 1);
  assert.equal(diff.changed.length, 1);
  assert.equal(diff.added.length + diff.removed.length, 0, "similarity pairing avoids fake add+remove");
  const fields = plain(diff.changed[0].fields);
  assert.deepEqual(fields.map((field) => field.label).sort(), ["教室", "时间"]);
  assert.ok(fields.some((field) => field.label === "时间" && field.old.includes("周一 08:00–09:35") && field.next.includes("周三 10:05–11:40")));
  assert.ok(fields.some((field) => field.label === "教室" && field.old === "综合一号 A101" && field.next === "综合二号 B202"));
  assert.equal(diff.changed[0].idChanged, true);

  const exceptions = [{ kind: "cancel", date: "2026-09-07", rule_id: "pdf-physics-old", title: "", start: "", end: "", location: "" }];
  const applied = api.applyPdfTimetableDiff([oldRule], exceptions, diff);
  assert.equal(applied.weekly_classes.length, 1, "old-id rule replaced, not duplicated");
  const rule = applied.weekly_classes[0];
  assert.equal(rule.id, "pdf-physics-new");
  assert.equal(rule.weekday, 3);
  assert.equal(rule.start, "10:05");
  assert.equal(rule.end, "11:40");
  assert.equal(rule.location, "综合二号 B202");
  assert.equal(applied.timetable_exceptions.length, 1);
  assert.equal(applied.timetable_exceptions[0].rule_id, "pdf-physics-new", "exception follows the moved rule");
});

test("#12 add/remove keeps manual rules untouched and keeps user choices on surviving PDF rules", () => {
  const manual = manualRule();
  const oldMath = pdfRule({ id: "pdf-math", title: "高等数学 A" });
  const oldEnglish = pdfRule({ id: "pdf-english", title: "大学英语", weekday: 2, start: "10:05", end: "11:40" });
  oldEnglish.resources = ["res-room-1"];
  oldEnglish.skip_exam_weeks = true;
  const linear = pdfRule({ id: "pdf-linear", title: "线性代数 B", weekday: 3, start: "13:30", end: "15:05", week_list: [1], week_text: "1周" });
  const diff = api.diffPdfTimetable([manual, oldMath, oldEnglish], [oldEnglish, linear]);
  assert.equal(diff.added.length, 1);
  assert.equal(diff.removed.length, 1);
  assert.equal(diff.changed.length, 0);
  assert.equal(diff.removed[0].id, "pdf-math");
  assert.equal(diff.added[0].id, "pdf-linear");
  assert.ok(!diff.removed.some((rule) => rule.id === manual.id), "manual rule is never a removal candidate");

  const exceptions = [
    { kind: "cancel", date: "2026-09-01", rule_id: "pdf-math", title: "", start: "", end: "", location: "" },
    { kind: "cancel", date: "2026-09-02", rule_id: "pdf-english", title: "", start: "", end: "", location: "" },
  ];
  const applied = api.applyPdfTimetableDiff([manual, oldMath, oldEnglish], exceptions, diff);
  const ids = applied.weekly_classes.map((rule) => rule.id);
  assert.deepEqual(plain(ids), ["rule-manual-1", "pdf-english", "pdf-linear"]);
  assert.equal(applied.weekly_classes[0], manual, "manual rule object passes through unchanged");
  const english = applied.weekly_classes.find((rule) => rule.id === "pdf-english");
  assert.deepEqual(plain(english.resources), ["res-room-1"], "resource assignment survives PDF sync");
  assert.equal(english.skip_exam_weeks, true, "skip_exam_weeks survives PDF sync");
  assert.equal(applied.timetable_exceptions.length, 1);
  assert.equal(applied.timetable_exceptions[0].rule_id, "pdf-english", "exception of the removed PDF rule is dropped");
});

test("#12 hand-edited PDF rule (manual_override) is protected and never overwritten or removed", () => {
  const edited = pdfRule({ manual_override: true, start: "09:00", week_list: [1], week_text: "1周" });
  const newPdf = pdfRule({ week_list: [1, 2, 3, 4], week_text: "1–4周", location: "综合二号 B202" });
  const diff = api.diffPdfTimetable([edited], [newPdf]);
  assert.equal(diff.actionable, 0, "protected rule produces no actionable change");
  assert.equal(diff.changed.length + diff.added.length + diff.removed.length, 0);
  assert.equal(diff.protectedCount, 1);
  const applied = api.applyPdfTimetableDiff([edited], [], diff);
  assert.equal(applied.weekly_classes.length, 1);
  assert.equal(applied.weekly_classes[0], edited);
  assert.equal(applied.weekly_classes[0].start, "09:00");
  assert.deepEqual(plain(applied.weekly_classes[0].week_list), [1]);

  // A brand-new PDF rule that does not collide with the protected id is still added.
  const extra = pdfRule({ id: "pdf-extra", title: "新课程", weekday: 4, start: "15:35", end: "17:10", week_list: [1] });
  const mixed = api.diffPdfTimetable([edited], [pdfRule(), extra]);
  assert.equal(mixed.actionable, 1);
  assert.equal(mixed.added.length, 1);
  assert.equal(mixed.added[0].id, "pdf-extra");
  assert.equal(mixed.protectedCount, 1);
});

test("#12 normalizeM2 preserves manual_override so protection survives reload", () => {
  const raw = api.normalizeDraft(null);
  raw.m2.weekly_classes = [pdfRule({ manual_override: true })];
  const normalized = api.normalizeDraft(plain(raw));
  assert.equal(normalized.m2.weekly_classes[0].manual_override, true);
  const fresh = api.normalizeM2({ weekly_classes: [pdfRule()] });
  assert.equal(fresh.weekly_classes[0].manual_override, false);
});

// ---------------------------------------------------------------------------
// #13 three-way merge + draft keeper
// ---------------------------------------------------------------------------
test("#13 threeWayMerge merges non-overlapping edits to timetable / estimates / resources / availability", () => {
  const base = api.normalizeDraft(null);
  const local = api.normalizeDraft(base);
  local.stop = "21:00";
  local.durations = { taskA: 30 };
  local.m2.task_rules = { taskA: { location: "图书馆" } };
  const remote = api.normalizeDraft(base);
  remote.availability = [["2026-12-26", "19:00", "20:00"]];
  remote.m2.weekly_classes = [api.normalizeM2({ weekly_classes: [pdfRule()] }).weekly_classes[0]];
  remote.m2.resources = [{ id: "res-1", name: "投影仪", kind: "equipment" }];
  remote.m2.resource_windows = [{ resource_id: "res-1", date: "2026-12-26", start: "19:00", end: "20:00" }];
  remote.m2.task_rules = { taskA: { estimated_minutes: 60 } };

  const merged = api.threeWayMerge(plain(base), plain(local), plain(remote));
  assert.equal(merged.ok, true, "non-overlapping edits merge cleanly");
  assert.deepEqual(plain(merged.conflicts), []);
  const value = plain(merged.value);
  assert.equal(value.stop, "21:00");
  assert.deepEqual(value.durations, { taskA: 30 });
  assert.deepEqual(value.availability, [["2026-12-26", "19:00", "20:00"]]);
  assert.equal(value.m2.weekly_classes.length, 1);
  assert.equal(value.m2.resources[0].name, "投影仪");
  assert.equal(value.m2.resource_windows.length, 1);
  assert.deepEqual(value.m2.task_rules, { taskA: { location: "图书馆", estimated_minutes: 60 } });
  const roundTrip = api.normalizeDraft(value);
  assert.equal(roundTrip.m2.resource_windows[0].resource_id, "res-1");
});

test("#13 threeWayMerge reports same-field conflicts instead of picking a side silently", () => {
  const base = api.normalizeDraft(null);
  const local = api.normalizeDraft(base);
  local.stop = "21:00";
  local.m2.weekly_classes = [api.normalizeM2({ weekly_classes: [pdfRule()] }).weekly_classes[0]];
  const remote = api.normalizeDraft(base);
  remote.stop = "22:00";
  remote.m2.weekly_classes = [api.normalizeM2({ weekly_classes: [pdfRule({ week_list: [1, 2, 3] })] }).weekly_classes[0]];
  const merged = api.threeWayMerge(plain(base), plain(local), plain(remote));
  assert.equal(merged.ok, false);
  const paths = plain(merged.conflicts).map((parts) => parts.join("."));
  assert.ok(paths.includes("stop"), "conflict lists the scalar field");
  assert.ok(paths.includes("m2.weekly_classes"), "conflict lists the array field (atomic)");
});

test("#13 keeper: only changed content is written; unchanged commit is a no-op", () => {
  const storage = memoryStorage();
  const keeper = api.createDraftKeeper(storage, KEY);
  const loaded = keeper.load();
  const draft = api.normalizeDraft(loaded.draft);
  assert.equal(storage.writes, 0, "load performs no write");
  assert.equal(keeper.commit(draft).status, "unchanged");
  assert.equal(storage.writes, 0, "unchanged draft performs no write");
  draft.stop = "21:00";
  const saved = keeper.commit(draft);
  assert.equal(saved.status, "saved");
  assert.equal(storage.writes, 1);
  const stored = JSON.parse(storage.raw(KEY));
  assert.equal(stored.stop, "21:00");
  assert.ok(typeof stored._rev === "string" && stored._rev.startsWith("tab-"));
  assert.equal(keeper.commit(draft).status, "unchanged");
  assert.equal(storage.writes, 1, "saving the same content again is not a new write");
});

test("#13 keeper: stale untouched tab cannot write back its old draft; sync adopts the new draft", () => {
  const storage = memoryStorage();
  const keeperA = api.createDraftKeeper(storage, KEY);
  const keeperB = api.createDraftKeeper(storage, KEY);
  let draftA = keeperA.load().draft;
  let draftB = keeperB.load().draft;
  draftA.m2.weekly_classes = [api.normalizeM2({ weekly_classes: [pdfRule()] }).weekly_classes[0]];
  assert.equal(keeperA.commit(draftA).status, "saved");
  const writesAfterA = storage.writes;

  // Unmodified B: its old in-memory draft commits as unchanged -> no localStorage.setItem.
  assert.equal(keeperB.commit(draftB).status, "unchanged");
  assert.equal(storage.writes, writesAfterA, "untouched B must not write its stale empty draft");
  assert.equal(JSON.parse(storage.raw(KEY)).m2.weekly_classes.length, 1, "A's timetable still stored");

  const adopted = keeperB.sync(draftB);
  assert.equal(adopted.status, "adopted");
  assert.equal(adopted.draft.m2.weekly_classes.length, 1, "B reads the newer draft");
  draftB = adopted.draft;
  assert.equal(keeperB.commit(draftB).status, "unchanged");
  assert.equal(storage.writes, writesAfterA, "adopting a remote draft does not write either");
});

test("#13 keeper: conflict blocks both writes; merge preserves both fields; same-field merge asks to choose", () => {
  const storage = memoryStorage();
  const keeperA = api.createDraftKeeper(storage, KEY);
  const keeperB = api.createDraftKeeper(storage, KEY);
  let draftA = keeperA.load().draft;
  let draftB = keeperB.load().draft;

  draftA.availability = [["2026-12-26", "19:00", "20:00"]];
  assert.equal(keeperA.commit(draftA).status, "saved");
  const revAfterA = JSON.parse(storage.raw(KEY))._rev;
  const writesAfterA = storage.writes;

  draftB.stop = "21:00";
  const conflict = keeperB.commit(draftB);
  assert.equal(conflict.status, "conflict", "B's write is blocked by the revision mismatch");
  assert.equal(storage.writes, writesAfterA, "conflicting commit performs no storage write");
  assert.equal(typeof conflict.conflict.remoteContent, "string", "conflict remote content is serialized for label/merge consumers");
  assert.equal(JSON.parse(conflict.conflict.remoteContent).availability.length, 1);
  const stillStored = JSON.parse(storage.raw(KEY));
  assert.equal(stillStored._rev, revAfterA);
  assert.equal(stillStored.stop, "20:00", "A's draft is not overwritten by B");
  assert.equal(stillStored.availability.length, 1, "A's availability survives");
  assert.ok(keeperB.conflict());

  const merged = keeperB.resolve(draftB, "merge");
  assert.equal(merged.status, "merged");
  const afterMerge = JSON.parse(storage.raw(KEY));
  assert.equal(afterMerge.stop, "21:00", "B's stop time survives the merge");
  assert.equal(afterMerge.availability.length, 1, "A's availability survives the merge");
  assert.equal(afterMerge.availability[0][1], "19:00");
  assert.notEqual(afterMerge._rev, revAfterA);
  assert.equal(keeperB.conflict(), null);

  // A is still on its old base: editing the merged field must conflict again.
  draftA.stop = "22:00";
  assert.equal(keeperA.commit(draftA).status, "conflict");
  const storedBeforeChoice = storage.raw(KEY);
  const unresolved = keeperA.resolve(draftA, "merge");
  assert.equal(unresolved.status, "merge-conflict");
  assert.ok(plain(unresolved.conflicts).some((parts) => parts.join(".") === "stop"));
  assert.equal(storage.raw(KEY), storedBeforeChoice, "an unresolved merge must not write");

  // Explicit remote choice adopts the stored draft and updates the UI model.
  const remote = keeperA.resolve(draftA, "remote");
  assert.equal(remote.status, "adopted");
  assert.equal(remote.draft.stop, "21:00");
  assert.equal(remote.draft.availability.length, 1);
  assert.equal(keeperA.conflict(), null);
});

test("#13 keeper: explicit keep-local overwrites, legacy drafts without _rev still conflict-check", () => {
  const storage = memoryStorage();
  const keeperA = api.createDraftKeeper(storage, KEY);
  const keeperB = api.createDraftKeeper(storage, KEY);
  const draftA = keeperA.load().draft;
  const draftB = keeperB.load().draft;
  draftA.stop = "21:00";
  assert.equal(keeperA.commit(draftA).status, "saved");
  draftB.stop = "22:00";
  assert.equal(keeperB.commit(draftB).status, "conflict");
  const local = keeperB.resolve(draftB, "local");
  assert.equal(local.status, "written");
  const afterLocal = JSON.parse(storage.raw(KEY));
  assert.equal(afterLocal.stop, "22:00", "explicit keep-local is allowed to overwrite");
  assert.ok(afterLocal._rev);

  // Legacy (pre-fix) raw draft: no _rev field at all.
  const legacy = api.normalizeDraft(null);
  legacy.stop = "21:30";
  const legacyStorage = memoryStorage({ [KEY]: JSON.stringify(legacy) });
  const legacyKeeper = api.createDraftKeeper(legacyStorage, KEY);
  const loaded = legacyKeeper.load();
  assert.equal(loaded.draft.stop, "21:30");
  assert.equal(legacyKeeper.commit(loaded.draft).status, "unchanged");
  loaded.draft.stop = "22:30";
  assert.equal(legacyKeeper.commit(loaded.draft).status, "saved");
  assert.ok(JSON.parse(legacyStorage.raw(KEY))._rev);
});

test("#13 keeper: dirty local + newer remote conflicts on sync; clean local adopts", () => {
  const storage = memoryStorage();
  const keeperA = api.createDraftKeeper(storage, KEY);
  const keeperB = api.createDraftKeeper(storage, KEY);
  const draftA = keeperA.load().draft;
  const draftB = keeperB.load().draft;
  draftA.stop = "21:00";
  assert.equal(keeperA.commit(draftA).status, "saved");
  draftB.stop = "22:00"; // local dirty, not yet committed
  const sync = keeperB.sync(draftB);
  assert.equal(sync.status, "conflict");
  const again = keeperB.commit(draftB);
  assert.equal(again.status, "conflict");
  assert.equal(JSON.parse(storage.raw(KEY)).stop, "21:00", "remote content stays intact while the conflict is pending");
});

// ---------------------------------------------------------------------------
// #14 daily default availability (08:00–23:00) + rolling horizon fill
// ---------------------------------------------------------------------------
test("#14 availability: default daily window fills the trailing dates through the horizon", () => {
  const oldPlaceholder = [
    ["2026-12-27", "09:00", "22:30"],
    ["2026-12-28", "09:00", "22:30"],
    ["2026-12-29", "09:00", "22:30"],
    ["2026-12-30", "09:00", "22:30"],
    ["2026-12-31", "09:00", "22:30"],
    ["2027-01-01", "09:00", "22:30"],
  ];
  const filled = plain(api.extendAvailabilityWithDailyDefaults(
    oldPlaceholder, "2026-12-27", "2027-01-03", ""
  ));
  assert.equal(filled.length, 7, "six old rows plus the missing 2027-01-02");
  assert.deepEqual(filled[6], ["2027-01-02", "08:00", "23:00"]);
  assert.deepEqual(oldPlaceholder[0], ["2026-12-27", "09:00", "22:30"], "does not mutate the draft");

  const fresh = plain(api.extendAvailabilityWithDailyDefaults([], "2026-12-27", "2027-01-03", ""));
  assert.equal(fresh.length, 7);
  const expectedDates = ["2026-12-27", "2026-12-28", "2026-12-29", "2026-12-30",
    "2026-12-31", "2027-01-01", "2027-01-02"];
  assert.ok(fresh.every((row, i) => row[0] === expectedDates[i]
    && row[1] === "08:00" && row[2] === "23:00"));

  // Next day: the horizon rolls one day forward.  Existing rows advance and
  // only the newly appearing Jan-3 gets the default window.
  const next = plain(api.extendAvailabilityWithDailyDefaults(
    filled.filter((row) => row[0] >= "2026-12-28"), "2026-12-28", "2027-01-04", "2027-01-02"
  ));
  assert.equal(next.length, 7);
  assert.equal(next.filter((row) => row[0] === "2027-01-03").length, 1);
  assert.deepEqual(next.at(-1), ["2027-01-03", "08:00", "23:00"]);
});

test("#14 availability: custom gaps stay closed; watermark prevents resurrecting a deleted last day", () => {
  const sparse = [
    ["2026-12-27", "08:00", "20:00"],
    ["2026-12-29", "10:00", "12:00"],
  ];
  const filled = plain(api.extendAvailabilityWithDailyDefaults(
    sparse, "2026-12-27", "2027-01-03", ""
  ));
  assert.ok(!filled.some((row) => row[0] === "2026-12-28"), "a deliberately absent middle day is not filled");
  assert.deepEqual(filled.slice(0, 2), sparse, "custom windows stay intact");
  assert.deepEqual(filled.at(-1), ["2027-01-02", "08:00", "23:00"]);

  const onlyToday = [["2026-12-27", "08:00", "20:00"]];
  const afterDelete = plain(api.extendAvailabilityWithDailyDefaults(
    onlyToday, "2026-12-27", "2027-01-03", "2027-01-02"
  ));
  assert.deepEqual(afterDelete, onlyToday, "dates already offered before deletion are not auto-readded");
});

test("#14 availability: only the old uniform 09:00–22:30 placeholder is upgraded to 08:00–23:00", () => {
  const old = [
    ["2026-12-27", "09:00", "22:30"],
    ["2026-12-28", "09:00", "22:30"],
  ];
  const upgraded = plain(api.upgradeLegacyDailyPlaceholder(old, false));
  assert.deepEqual(upgraded, [
    ["2026-12-27", "08:00", "23:00"],
    ["2026-12-28", "08:00", "23:00"],
  ]);
  const custom = [["2026-12-27", "09:00", "22:00"], ["2026-12-28", "09:00", "22:30"]];
  assert.deepEqual(plain(api.upgradeLegacyDailyPlaceholder(custom, false)), custom);
  assert.deepEqual(plain(api.upgradeLegacyDailyPlaceholder(old, true)), old,
    "watermarked drafts are user-managed and never migrated again");
  assert.deepEqual(plain(api.upgradeLegacyDailyPlaceholder(old.concat([["2026-12-29", "09:00", "22:30"]]), false)).length, 3);
  assert.deepEqual(plain(api.upgradeLegacyDailyPlaceholder(
    [["2026-12-27", "09:00", "22:30"], ["2026-12-27", "09:00", "22:30"]], false
  )).length, 2, "duplicate/multiple windows per date are not the template placeholder");

  const normalized = api.normalizeDraft({ availability_filled_until: "2027-01-03" });
  assert.equal(normalized.availability_filled_until, "2027-01-03");
  assert.equal(api.normalizeDraft(null).availability_filled_until, "");
});

test("availability chart clips today and counts overlapping commitments once", () => {
  const day = "2026-12-27";
  const at = t => day+"T"+t+":00+08:00";
  const busy = [["13:30","15:30"],["14:00","15:00"],["16:00","18:00"]]
    .map(([a,b]) => ({start:at(a), end:at(b)}));
  const result=api.avStats(day,[["08:00","23:00"]],busy,at("11:56"),"22:16");
  assert.equal(result.free,380);
  assert.equal(result.longest,256);
  assert.equal(api.avStats(day,[],busy,at("11:56"),"22:16").free,0);
  assert.equal(api.avStats(day,[["08:00","23:00"]],busy,at("22:20"),"22:16").free,0);
});

test("availability includes the previous night's spill only once", () => {
  const now="2026-12-27T18:00:00+08:00";
  const late=[["22:00","02:00"]];
  assert.equal(api.avStats("2026-12-27",late,[],now,"23:00").free,60);
  assert.equal(api.avStats("2026-12-28",[["01:00","03:00"]],[],now,null,late).free,180);
  assert.equal(api.avStats("2026-12-29",[],[],now,null,late).free,120);
});

test("reserve lunch preserves other segments and is idempotent", () => {
  const split=api.reserveLunch([["08:00","23:00"],["23:10","01:00"]]);
  assert.deepEqual(plain(split),[["08:00","12:00"],["13:00","23:00"],["23:10","01:00"]]);
  assert.deepEqual(plain(api.reserveLunch(split)),plain(split));
  assert.deepEqual(plain(api.reserveLunch([["12:15","12:45"]])),[]);
});
