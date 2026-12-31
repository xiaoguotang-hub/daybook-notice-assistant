"""Static regression checks for the calendar layout switcher."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "notice_app" / "web"
THEME_IDS = ["rhine", "orbit", "folio", "blue", "garden", "tide", "farwave"]
BASE_TOKENS = [
    "bg", "bg-deep", "paper", "paper-2", "ink", "ink-soft", "muted", "faint",
    "line", "line-strong", "accent", "accent-strong", "accent-soft", "teal",
    "teal-soft", "amber", "amber-soft", "green", "green-soft", "red", "red-soft",
    "page-bg", "masthead-bg", "masthead-ink", "masthead-soft", "brand-bg", "brand-ink",
    "masthead-cta-bg", "masthead-cta-bg-hover", "masthead-cta-ink", "primary-bg",
    "primary-bg-hover", "primary-ink", "primary-ink-hover",
]


def _lum(hex_color: str) -> float:
    color = hex_color.lstrip("#")
    rgb = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, two: str) -> float:
    high, low = sorted((_lum(one), _lum(two)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ThemeWebStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (WEB / "index.html").read_text(encoding="utf-8")
        cls.theme_js = (WEB / "theme.js").read_text(encoding="utf-8")
        cls.theme_css = (WEB / "theme.css").read_text(encoding="utf-8")
        cls.app_js = (WEB / "app.js").read_text(encoding="utf-8")

    def block(self, theme_id: str) -> str:
        match = re.search(r'html\[data-theme="' + re.escape(theme_id) + r'"\][^\n]*\{\n(.*?)\n\}', self.theme_css, re.S)
        self.assertIsNotNone(match, theme_id)
        return match.group(1)

    def test_folio_daylight_is_automatic_without_a_setting_toggle(self):
        combined = self.app_js + "\n" + self.theme_js + "\n" + self.theme_css
        for token in ("folio-daylight", "motion-daylight", "NoticeMotion.cycle", "motion.daylight"):
            self.assertNotIn(token, combined)
        self.assertNotIn("月刊插画随本地时间切换晨昏与昼夜", self.app_js)
        self.assertIn('if (document.hidden || !active?.art.matches(".fh-print,.fo-print")) return;', self.theme_js)

    def test_theme_script_defines_all_registered_layouts(self):
        for theme_id in THEME_IDS:
            self.assertIn(f'id: "{theme_id}"', self.theme_js)
            self.assertIn(f'html[data-theme="{theme_id}"]', self.theme_css)
            self.assertIn(f'[data-theme-choice="{theme_id}"]', self.theme_css)
        self.assertEqual(re.findall(r'{ id: "([a-z]+)", name:', self.theme_js), THEME_IDS)
        for name in ("莱茵", "轨道", "月刊", "蓝图"):
            self.assertIn(name, self.theme_js)
        self.assertIn('localStorage.setItem(STORAGE_KEY, next)', self.theme_js)
        self.assertNotIn("fetch(", self.theme_js)
        self.assertNotIn("innerHTML", self.theme_js)

    def test_index_loads_theme_early_and_overrides_after_existing_css(self):
        self.assertIn('<html lang="zh-CN" data-theme="rhine">', self.index)
        for asset in ("/assets/theme.js", "/assets/app.css", "/assets/planner.css", "/assets/theme.css"):
            self.assertIn(asset, self.index)
        self.assertLess(self.index.index('/assets/theme.js'), self.index.index('/assets/app.css'))
        self.assertLess(self.index.index('/assets/planner.css'), self.index.index('/assets/theme.css'))
        self.assertLess(self.index.index('/assets/app.js'), self.index.index('/assets/planner.js'))

    def test_every_theme_block_has_complete_tokens_and_settings_use_choice_buttons(self):
        for theme_id in THEME_IDS:
            block = self.block(theme_id)
            for token in BASE_TOKENS:
                self.assertRegex(block, r"--" + re.escape(token) + r":\s*[^;]+;", f"{theme_id}: {token}")
        self.assertIn("themeSection", self.app_js)
        self.assertIn("append(themeSection())", self.app_js)
        self.assertIn('button[data-theme-choice]', self.app_js)
        self.assertIn("window.NoticeTheme", self.app_js)
        self.assertIn("theme-option", self.app_js)
        for selector in (".theme-grid", ".theme-swatch__top", ".theme-option[aria-pressed=\"true\"]"):
            self.assertIn(selector, self.theme_css)

    def test_new_palettes_keep_core_text_contrast(self):
        pairs = [
            ("ink", "paper"), ("ink", "bg"), ("muted", "paper"), ("muted", "bg"),
            ("muted", "paper-2"), ("amber", "amber-soft"), ("green", "green-soft"),
            ("red", "red-soft"), ("teal", "teal-soft"), ("accent-strong", "accent-soft"),
        ]
        for theme_id in THEME_IDS:
            values = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6});", self.block(theme_id)))
            for foreground, background in pairs:
                ratio = _contrast(values[foreground], values[background])
                self.assertGreaterEqual(ratio, 4.5, f"{theme_id}: {foreground}/{background}={ratio:.2f}")

    def test_theme_assets_are_current_and_complete(self):
        import sys
        import subprocess
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_themes.py"), "--check"], check=True)
        self.assertIn('id="design-calendar"', self.index)
        self.assertIn('id="db-overview"', self.index)
        self.assertIn('settingsSection("界面主题"', self.app_js)
        self.assertNotIn('settingsSection("外观配色"', self.app_js)
        for theme in THEME_IDS:
            self.assertRegex(self.theme_js, rf"""NoticeTheme\.register\(["']{theme}["']""")
            self.assertIn(f".db-{theme}", self.theme_css)
            self.assertRegex(self.theme_js, rf"""NoticeTheme\.registerHome\(["']{theme}["']""")
            self.assertIn(f".home-{theme}", self.theme_css)
        self.assertIn("monthEntries(tasks,y,m)", self.app_js)
        self.assertNotIn("2026-12-16", self.theme_js)

    def test_theme_preference_fallback_and_storage_denied(self):
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("Requires Node.js")
        code = """
const assert = require("node:assert/strict");
global.document = {documentElement:{dataset:{}}};
global.window = global;
global.CustomEvent = class { constructor(type, init){this.type=type;this.detail=init.detail} };
global.dispatchEvent = () => {};
global.addEventListener = (name,callback) => { if(name==="storage") global.change=callback };
global.localStorage = {getItem(){return "archive"},setItem(key,value){this[key]=value}};
require("./theme.js");
const api = global.NoticeTheme;
assert.equal(api.current(), "rhine");
for (const t of ["orbit", "folio", "blue", "rhine"]) {
    api.apply(t);
    assert.equal(api.current(), t);
    assert.equal(localStorage[api.STORAGE_KEY], t);
}
change({key:api.STORAGE_KEY,newValue:"blue"});
assert.equal(api.current(),"blue");
assert.equal(localStorage[api.STORAGE_KEY],"rhine");
localStorage.setItem=()=>{throw Error("disabled")};
api.apply("folio");
assert.equal(api.current(),"folio");
api.apply("not-valid");
assert.equal(api.current(),"rhine");
"""
        subprocess.run(["node", "-"], input=code, text=True, cwd=WEB, check=True)

    def test_planner_sticky_offsets_are_relative_to_main_scrollport(self):
        # #main begins below the masthead (--desk-top); sticky top and
        # scroll-margin are already relative to #main's scrollport. Adding
        # --desk-top again puts the planner header 130px too low and it stays
        # stuck in the middle of the screen while scrolling.
        self.assertIn("#main #planner-dialog .planner-head{top:0;background:var(--bg)}", self.theme_css)
        self.assertIn("#main #planner-dialog .planner-control{top:85px}", self.theme_css)
        self.assertIn("#main #planner-dialog :is([id],details){scroll-margin-top:105px}", self.theme_css)
        self.assertNotIn("#main #planner-dialog .planner-head{top:var(--desk-top", self.theme_css)
        self.assertNotIn("calc(var(--desk-top,0px) + 85px)", self.theme_css)

    def test_tide_signal_rotates_around_viewbox_center(self):
        editions_css = (WEB / "themes" / "editions.css").read_text(encoding="utf-8")
        self.assertIn(".ed-rotor,.ed-dial{transform-origin:center;transform-box:view-box}", editions_css)
        self.assertIn(".ed-sunset{transform-origin:center;transform-box:fill-box}", editions_css)

    def test_tide_active_controls_use_dark_text_on_accent(self):
        tide_css = (WEB / "themes" / "tide.css").read_text(encoding="utf-8")
        for selector in (
            "html[data-theme=tide] .tabs .tab[aria-selected=true]",
            "html[data-theme=tide] .tabs .tab[aria-selected=true] .tab-count",
            "html[data-theme=tide] .category-tab[aria-pressed=true]",
            "html[data-theme=tide] #planner-dialog #planner-pages button[aria-current=page]",
        ):
            self.assertIn(selector, tide_css)
        self.assertIn("background:var(--accent);color:var(--bg)", tide_css)

    def test_tide_outline_and_quiet_hover_surfaces_are_dark(self):
        tide_css = (WEB / "themes" / "tide.css").read_text(encoding="utf-8")
        self.assertIn("html[data-theme=tide] .btn-outline{background:var(--paper);color:var(--ink)}", tide_css)
        self.assertIn("html[data-theme=tide] .btn-outline:hover:not(:disabled){background:var(--paper-2);border-color:var(--line-strong);color:var(--ink)}", tide_css)
        self.assertIn("html[data-theme=tide] .btn-quiet:hover:not(:disabled){background:var(--paper-2);color:var(--ink)}", tide_css)
