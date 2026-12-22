#!/usr/bin/env python3
"""Build Shikimori Sakura.

  core/ + themes/ -> dist/<slug>.css      (one standalone file per theme)
  personal/*.css  -> dist/<name>.css      (per-user extras, e.g. animated badges)

Every output is checked against a port of Shikimori's own sanitizer
(app/services/misc/sanitize_evil_css.rb). If the sanitizer would change a
single byte, the build fails: what you see in preview is what the site serves.

Usage:
  python3 build.py                      # assets pinned to v<VERSION>
  python3 build.py --assets-ref preview # assets from a branch / commit
  python3 build.py --theme sakura       # only this theme
  python3 build.py --check              # fail if dist/ is out of date (CI)
"""
import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
REPO = "andrey03410/shikimori-sakura"


# --- Port of Misc::SanitizeEvilCss -------------------------------------------

def _w(word: str) -> str:
    return "".join(r"\\?" + re.escape(ch) for ch in word)


EVIL_WORDS = re.compile(
    r"\b(?:"
    + "|".join(
        _w(x)
        for x in [
            "eval", "cookie", "window", "parent", "this", "javascript",
            "vbscript", "script", "behavior", "behaviour", "expression",
        ]
    )
    + r")\b|"
    + _w("moz-binding")
    + "|"
    + _w("@") + "*" + _w("charset")
    + "|"
    + _w("<"),
    re.I,
)
COMMENTS = re.compile(r"/\*.*?\*/\s*[\n\r]*", re.S | re.I)
IMPORTS = re.compile(
    r"""(?:@*import\s+url\(['"]?.*?['"]?\);|@*import\s+['"].*?['"]|"""
    + _w("@") + "+" + _w("import")
    + r""")\ ?[\n\r]*""",
    re.S | re.I,
)
EVIL_CSS = [
    EVIL_WORDS,
    re.compile(r"\\+[\n\r]+"),
    re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]+"),
    re.compile(r"&#"),
    COMMENTS,
    IMPORTS,
]
SPECIAL = re.compile(r"""((?>content: ?['"].*?['"]))|\\\w""")
FIX_CONTENT = re.compile(r"""(content: ?['"]\\)\\.?(\w{4}['"])""")
DATA_IMAGE = re.compile(
    r"(?:\b|^)(?:((?>data:(?:image/(?:svg\+xml|png|jpeg|jpg|gif)|application/octet-stream);base64,))|"
    + _w("data:")
    + r"(?:\b|$))",
    re.I,
)


def sanitize(css: str) -> str:
    fixed = FIX_CONTENT.sub(r"\1\2", css)
    while True:
        prior = fixed
        for rx in EVIL_CSS:
            fixed = rx.sub("", fixed)
        fixed = SPECIAL.sub(lambda m: m.group(1) or "", fixed)
        fixed = DATA_IMAGE.sub(lambda m: m.group(1) or "", fixed).strip()
        if fixed == prior:
            break
    return re.sub(r";;+", ";", fixed)


# --- Build -------------------------------------------------------------------

def minify(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    lines = [ln.strip() for ln in css.splitlines()]
    css = "\n".join(ln for ln in lines if ln)
    css = re.sub(r"\s*\{\s*", "{", css)
    css = re.sub(r";\s*\}", "}", css)
    css = re.sub(r"\s*\}\s*", "}\n", css)
    css = re.sub(r";\s*\n\s*", ";", css)
    return css.strip() + "\n"


def report_sanitizer_diff(name: str, css: str, clean: str) -> None:
    i = 0
    while i < min(len(css), len(clean)) and css[i] == clean[i]:
        i += 1
    line = css.count("\n", 0, i) + 1
    snippet = css[max(0, i - 60): i + 60].replace("\n", "⏎")
    print(f"✗ {name}: Shikimori's sanitizer would alter line {line}:\n    …{snippet}…", file=sys.stderr)


def check_braces(name: str, css: str) -> bool:
    depth = 0
    for n, ch in enumerate(css):
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            print(f"✗ {name}: unbalanced '}}' at char {n}", file=sys.stderr)
            return False
    if depth:
        print(f"✗ {name}: {depth} unclosed '{{'", file=sys.stderr)
        return False
    return True


PAINT_REF = re.compile(r"var\((--paint-[\w-]+)\)")
PAINT_DECL = re.compile(r"\s*(--paint-[\w-]+)\s*:\s*([^;]+);")
TOKEN_REF = re.compile(r"var\(\s*(--sk-[\w-]+)\s*\)")
TOKEN_DECL = re.compile(r"(--sk-[\w-]+)\s*:")


def read_paint(path: pathlib.Path) -> dict[str, str]:
    """Read the static subset of CSS: a single :root with one value per key."""
    source = COMMENTS.sub("", path.read_text(encoding="utf-8")).strip()
    block = re.fullmatch(r":root\s*\{(.*)\}", source, re.S)
    if not block:
        raise ValueError(f"{path}: expected a :root block")
    body = block[1].strip()
    values = {}
    pos = 0
    while pos < len(body):
        match = PAINT_DECL.match(body, pos)
        if not match or not match[2].strip():
            raise ValueError(f"{path}: invalid paint declaration near {body[pos:pos+50]!r}")
        key, value = match.groups()
        if key in values:
            raise ValueError(f"{path}: duplicate {key}")
        values[key] = value.strip()
        pos = match.end()
    return values


def theme_source(folder: pathlib.Path, core: str, motion: str) -> str:
    manifest = folder / "theme.json"
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(meta, dict) or type(meta.get("core")) is not int or meta["core"] != 1
            or not isinstance(meta.get("name"), str) or not meta["name"].strip()):
        raise ValueError(f"{manifest}: expected a name and core version 1")
    tokens = (folder / "tokens.css").read_text(encoding="utf-8")
    # Only unconditional global declarations can satisfy the theme contract.
    root_rules = COMMENTS.sub("", tokens).replace("{{VERSION}}", "version").replace("{{ASSETS}}", "assets")
    if not re.fullmatch(r"\s*(?::root\s*\{[^{}]*\}\s*)+", root_rules):
        raise ValueError(f"{folder.name}: tokens.css requires plain :root blocks")
    overrides = folder / "overrides.css"
    extra = overrides.read_text(encoding="utf-8") if overrides.exists() else ""
    source = "\n".join([tokens, core, extra, motion])
    paint = read_paint(folder / "paint.css")
    required = set(PAINT_REF.findall(COMMENTS.sub("", source)))
    missing = required - paint.keys()
    if missing:
        raise ValueError(f"{folder.name}: missing {', '.join(sorted(missing))}")
    unused = paint.keys() - required
    if unused:
        raise ValueError(f"{folder.name}: unused {', '.join(sorted(unused))}")
    source = PAINT_REF.sub(lambda m: paint.get(m[1], m[0]), source)
    css = COMMENTS.sub("", source)
    if "--paint-" in css:
        raise ValueError(f"{folder.name}: invalid or nested paint reference")
    global_keys = set(TOKEN_DECL.findall(root_rules))
    local_keys = set(TOKEN_DECL.findall(COMMENTS.sub("", core + motion)))
    missing = set(TOKEN_REF.findall(css)) - global_keys - local_keys
    if missing:
        raise ValueError(f"{folder.name}: undefined {', '.join(sorted(missing))}")
    return source


def build_one(name: str, source: str, assets: str, version: str) -> str:
    source = source.replace("{{ASSETS}}", assets).replace("{{VERSION}}", version)
    css = minify(source)
    if "{{" in css:
        raise ValueError(f"{name}: unresolved placeholder")
    if not check_braces(name, css):
        raise ValueError(f"{name}: unbalanced braces")
    clean = sanitize(css)
    if clean != css.strip():
        report_sanitizer_diff(name, css, clean)
        raise ValueError(f"{name}: rejected by sanitizer")
    return css


def compile_outputs(root: pathlib.Path, *, theme: str | None = None,
                    assets_ref: str | None = None) -> dict[str, str]:
    version = (root / "VERSION").read_text().strip()
    ref = assets_ref or f"v{version}"
    assets = f"https://raw.githubusercontent.com/{REPO}/{ref}/assets"
    folders = {d.name: d for d in sorted((root / "themes").iterdir())
               if d.is_dir() and not d.name.startswith(".")}
    if not folders:
        raise ValueError("no themes found")
    for slug in folders:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError(f"invalid theme slug: {slug}")
    if theme is not None and theme not in folders:
        raise ValueError(f"unknown theme: {theme}")
    addons = sorted((root / "personal").glob("*.css"))
    for path in addons:
        if path.stem.lower() in folders:
            raise ValueError(f"output collision: {path.name}")

    parts = sorted((root / "core").rglob("*.css"), key=lambda p: p.name)
    if not parts or parts[-1].name != "99-motion.css":
        raise ValueError("expected core to end with 99-motion.css")
    order = [p.name.split("-")[0] for p in parts]
    if len(set(order)) != len(order) or not all(re.fullmatch(r"\d{2}", n) for n in order):
        raise ValueError("core needs unique two-digit prefixes")
    core = "\n".join(p.read_text(encoding="utf-8") for p in parts[:-1])
    motion = parts[-1].read_text(encoding="utf-8")
    outputs = {}
    for slug, folder in folders.items():
        if theme is None or theme == slug:
            source = theme_source(folder, core, motion)
            outputs[f"{slug}.css"] = build_one(slug, source, assets, version)
    if theme is None:
        for path in addons:
            outputs[path.name] = build_one(path.name, path.read_text(encoding="utf-8"), assets, version)
    return outputs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets-ref", help="git ref for asset URLs (default v<VERSION>)")
    ap.add_argument("--theme", help="build only this theme, without personal CSS")
    ap.add_argument("--check", action="store_true", help="fail if dist/ is stale")
    args = ap.parse_args()
    dist = ROOT / "dist"
    try:
        outputs = compile_outputs(ROOT, theme=args.theme, assets_ref=args.assets_ref)
        if args.check:
            stale = [name for name, css in outputs.items()
                     if not (dist / name).is_file() or (dist / name).read_bytes() != css.encode()]
            if args.theme is None:
                stale.extend(p.name for p in dist.glob("*.css") if p.name not in outputs)
            if stale:
                raise ValueError(f"stale dist files: {', '.join(stale)}")
        else:
            dist.mkdir(exist_ok=True)
            for name, css in outputs.items():
                (dist / name).write_bytes(css.encode())
                print(f"✓ dist/{name}  {len(css.encode()) / 1024:.1f} KB")
    except (OSError, ValueError) as error:
        print(f"✗ {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
