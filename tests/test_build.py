import base64
import contextlib
import io
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import build


class ThemeBuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory in ("core", "themes", "personal"):
            shutil.copytree(build.ROOT / directory, self.root / directory)
        shutil.copy(build.ROOT / "VERSION", self.root)
        self.theme = self.root / "themes/sakura"

    def compile(self, **options):
        return build.compile_outputs(self.root, **options)

    def test_installation_links_match_release(self):
        version = (self.root / "VERSION").read_text().strip()
        base = f"https://raw.githubusercontent.com/{build.REPO}/v{version}"
        readme = (build.ROOT / "README.md").read_text(encoding="utf-8")
        imports = re.findall(r'@import url\("([^"]+)"\);', readme)
        self.assertIn(f"{base}/dist/sakura.css", imports)
        self.assertIn(f"{base}/dist/andrey03410.css", imports)
        self.assertIn(f"{base}/dist/yuki.css", imports)
        outputs = self.compile()
        self.assertIn(f"{base}/assets/sakura-bg.jpg", outputs["sakura.css"])
        self.assertIn(f"{base}/assets/yuki/glacier.webp", outputs["yuki.css"])

    def test_referenced_assets_exist(self):
        for name, css in self.compile(assets_ref="preview").items():
            for path in re.findall(r"/preview/assets/([^)\"']+)", css):
                self.assertTrue((build.ROOT / "assets" / path).is_file(), f"{name}: {path}")

    def test_themes_share_core_rules(self):
        """Every core selector reaches every theme, in the same order."""
        parts = sorted((self.root / "core").rglob("*.css"), key=lambda p: p.name)
        core = build.minify("\n".join(p.read_text(encoding="utf-8") for p in parts))
        expected = [rule.strip() for rule in re.findall(r"([^{}]+)\{", core)]
        self.assertGreater(len(expected), 1000)
        for folder in (self.root / "themes").iterdir():
            css = self.compile(theme=folder.name)[f"{folder.name}.css"]
            rules = iter([rule.strip() for rule in re.findall(r"([^{}]+)\{", css)])
            missing = next((rule for rule in expected if rule not in rules), None)
            self.assertIsNone(missing, folder.name)

    def test_themes_do_not_leak(self):
        outputs = self.compile()
        shutil.rmtree(self.root / "themes/yuki")
        self.assertEqual(self.compile()["sakura.css"], outputs["sakura.css"])
        self.assertNotIn("yuki", outputs["sakura.css"])
        self.assertNotIn("sakura-bg", outputs["yuki.css"])
        accents = ("#c96f9c", "#8a56a3", "#6f4188", "#b59bd0", "201, 111, 156", "144, 100, 182")
        for accent in accents:
            self.assertIn(accent, outputs["sakura.css"])
            self.assertNotIn(accent, outputs["yuki.css"])

    def test_yuki_motion_can_be_switched_off(self):
        """Animations and transitions live only inside no-preference media blocks."""
        css = build.COMMENTS.sub("", (self.root / "themes/yuki/overrides.css").read_text(encoding="utf-8"))
        rest, position = "", 0
        for match in re.finditer(r"@media \(prefers-reduced-motion: no-preference\)[^{]*\{", css):
            rest += css[position:match.start()]
            depth, position = 1, match.end()
            while depth:
                depth += {"{": 1, "}": -1}.get(css[position], 0)
                position += 1
        rest += css[position:]
        self.assertGreater(position, 0)
        self.assertNotRegex(rest, r"[\s;{](?:animation|transition)(?:-[\w-]+)?\s*:")

    def test_yuki_background_costs_little(self):
        """Endless snow moves in steps, 24 a second: a smooth one redraws all the
        glass at the refresh rate. The refraction map is baked, not computed."""
        css = build.COMMENTS.sub("", (self.root / "themes/yuki/overrides.css").read_text(encoding="utf-8"))
        loaders = ("yuki-spin", "yuki-breathe")
        endless = [a for a in re.findall(r"animation:\s*([^;}]+)", css) if "infinite" in a and not a.startswith(loaders)]
        self.assertGreater(len(endless), 4)
        for animation in endless:
            parts = re.search(r" (\d+)s steps\((\d+)\) infinite", animation)
            self.assertIsNotNone(parts, animation)
            self.assertEqual(int(parts[2]), int(parts[1]) * 24, animation)
        images = re.findall(r"data:image/svg\+xml;base64,([\w+/=]+)", css)
        self.assertGreater(len(images), 5)
        for image in images:
            self.assertNotIn(b"feTurbulence", base64.b64decode(image))

    def test_isolated_build_and_override_order(self):
        outputs = self.compile()
        (self.theme / "overrides.css").write_text(".probe { color: var(--sk-ink); }")
        selected = self.compile(theme="sakura")
        self.assertEqual(list(selected), ["sakura.css"])
        css = selected["sakura.css"]
        self.assertLess(css.index(".probe"), css.index("@keyframes sk-open"))
        self.assertNotIn(".probe", outputs["sakura.css"])
        self.assertEqual(self.compile()["andrey03410.css"], outputs["andrey03410.css"])

    def test_discovery_uses_directory_name(self):
        self.theme.rename(self.theme.with_name("renamed"))
        css = self.compile(assets_ref="preview")["renamed.css"]
        self.assertIn("/preview/assets/sakura-bg.jpg", css)
        self.assertNotIn("var(--paint-", css)
        self.assertNotIn("{{", css)
        with self.assertRaisesRegex(ValueError, "unknown theme"):
            self.compile(theme="sakura")

    def test_no_palette_or_assets_in_core(self):
        for path in (self.root / "core").rglob("*.css"):
            source = build.COMMENTS.sub("", path.read_text())
            self.assertNotRegex(source, r"#[a-fA-F0-9]{3,8}\b|\brgba?\(|sakura-bg|\bcolor:\s*white\b", path)

    def test_parallel_builds_do_not_share_values(self):
        baseline = self.compile()
        copy = self.theme.with_name("copy")
        shutil.copytree(self.theme, copy)
        paint = copy / "paint.css"
        paint.write_text(re.sub(r"--paint-canvas:[^;]+;", "--paint-canvas: #abcdef;", paint.read_text()))
        combined = self.compile()
        self.assertIn("#abcdef", combined["copy.css"])
        self.assertEqual(self.compile(theme="copy"), {"copy.css": combined.pop("copy.css")})
        self.assertEqual(combined, baseline)

    def test_global_tokens_must_be_on_root(self):
        tokens = self.theme / "tokens.css"
        tokens.write_text(tokens.read_text().replace(":root", ".widget"))
        with self.assertRaisesRegex(ValueError, ":root"):
            self.compile()

    def test_invalid_version_type(self):
        (self.theme / "theme.json").write_text('{"name":"Sakura","core":true}')
        with self.assertRaisesRegex(ValueError, "theme.json"):
            self.compile()

    def test_motion_and_glass_are_theme_values(self):
        for path in (self.root / "core").rglob("*.css"):
            self.assertNotRegex(path.read_text(), r"blur\(|90% 12% 90% 16%|animation: sk-open \.21s")

    def test_collision(self):
        (self.root / "personal/sakura.css").touch()
        with self.assertRaisesRegex(ValueError, "collision"):
            self.compile()

    def test_missing_and_duplicate_values(self):
        paint = self.theme / "paint.css"
        orig = paint.read_text()
        paint.write_text(orig.replace("--paint-canvas:", "--paint-absent:"))
        with self.assertRaisesRegex(ValueError, "paint-canvas"):
            self.compile()
        paint.write_text(orig.replace("--paint-canvas:", "--paint-canvas: red; --paint-canvas:"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.compile()

    def test_missing_runtime_token(self):
        tokens = self.theme / "tokens.css"
        tokens.write_text(tokens.read_text().replace("--sk-ink:", "--sk-missing:"))
        with self.assertRaisesRegex(ValueError, "sk-ink"):
            self.compile()

    def test_broken_manifest(self):
        (self.theme / "theme.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "theme.json"):
            self.compile()

    def test_sanitizer(self):
        (self.theme / "overrides.css").write_text('@import url("outside");')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, "sanitizer"):
            self.compile()


if __name__ == "__main__":
    unittest.main()
