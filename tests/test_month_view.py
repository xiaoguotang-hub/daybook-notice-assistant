"""Regression checks for the calendar using the actual browser date grouping code."""
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "notice_app" / "web"


class MonthViewTests(unittest.TestCase):
    def test_list_has_time_and_status_views(self):
        page = (WEB / "index.html").read_text(encoding="utf8")
        panel = page.split('id="desk-tasks"', 1)[1].split('id="planner-dialog"', 1)[0]
        for tab in ("today", "week", "all"):
            self.assertIn(f'value="{tab}"', panel)
        for tab in ("all", "review", "open", "overdue", "done"):
            self.assertIn(f'data-status="{tab}"', panel)
        for key in ("events", "recurring"):
            self.assertIn(f'value="{key}"', panel)
            self.assertNotIn(f'data-status="{key}"', panel)
        self.assertNotIn("dismissed", panel)
        self.assertNotIn("filter-status", panel)
        self.assertNotIn("filter-time", panel)
        for control in ("task-list", "bulk-bar", "task-search"):
            self.assertIn(f'id="{control}"', panel)

    @unittest.skipUnless(shutil.which("node"), "Requires Node.js")
    def test_calendar_dates(self):
        js = (WEB / "app.js").read_text(encoding="utf8")
        code = ""
        for name in ("monthEntries", "validDate", "pad2", "seriesHidden"):
            start = js.index("  function " + name + "(")
            code += js[start:js.index("\n  }", start)+4] + "\n"
        code += """
const assert = require("node:assert/strict");
const deadline = {at:"2032-02-29T23:00:00"};
const plan = {at:"2032-01-31T10:00:00"};
const row = {id:"A",user_status:"open",deadline,plan};
const tasks = [row,{...row,id:"B",series_hidden:true},
  {...row,id:"C",user_status:"dismissed"},
  {id:"D",user_status:"open"},
  {id:"E",user_status:"done",event_start:{at:"2032-02-29T09:00:00"}},
  {id:"F",user_status:"open",plan:{segments:[plan,plan,{at:"2032-02-01T08:00:00",result:"skip"}]}}];
const feb = monthEntries(tasks,2032,1);
assert.equal(feb.count,2);
assert.deepEqual(feb.days.get(29).map(x=>x.kind),["due","event"]);
assert.equal(feb.days.get(29)[1].done,true);
assert.deepEqual(feb.undated.map(x=>x.task.id),["D"]);
assert.equal(feb.days.has(1),false);
const jan = monthEntries(tasks,2032,0);
assert.deepEqual(jan.days.get(31).map(x=>x.clock),["10:00","10:00"]);
assert.equal(monthEntries(tasks,2033,0).count,0);
"""
        result = subprocess.run(["node", "-"], input=code, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
