"""Writing the imported screens into the extension project, and checking them with TypeScript.

Files the developer has edited since the last import are never replaced: the new version is saved
next to them as ``<name>.figma.tsx``. ``figma-import.json`` keeps the hash of every written file.
"""

import colorsys
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .simplify import FIXED

RECORD_FILE = "figma-import.json"
OUT_DIR = "views/figma"
APP_TEMPLATE_MARKER = "Build your extension UI here."

ASSETS_DTS = """// Images and icons imported from Figma (written by askdiana figma import).
declare module "*.png" { const src: string; export default src; }
declare module "*.jpg" { const src: string; export default src; }
declare module "*.jpeg" { const src: string; export default src; }
declare module "*.gif" { const src: string; export default src; }
declare module "*.webp" { const src: string; export default src; }
declare module "*.svg" { const src: string; export default src; }
"""


def sha(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def component_name(name: str, used: set) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name)
    base = "".join(w[:1].upper() + w[1:] for w in words) or "Screen"
    if not base[0].isalpha():
        base = "Screen" + base
    base = base[:60]
    out, n = base, 2
    while out in used:
        out, n = f"{base}{n}", n + 1
    used.add(out)
    return out


class Project:
    """The extension folder: record, generated files, assets."""

    def __init__(self, root: str, force: bool = False):
        self.root = root
        self.force = force
        self.record = self._load()
        self.written: List[str] = []  # relative paths written in this run
        self.kept: List[Tuple[str, str]] = []  # (edited file, where the new version went)

    # -- record --------------------------------------------------------------

    def _load(self) -> dict:
        try:
            with open(os.path.join(self.root, RECORD_FILE), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        for key in ("palette", "roles", "assets", "screens", "files"):
            data.setdefault(key, {})
        return data

    def save(self, **fields) -> None:
        self.record.update(fields)
        self.record["imported_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(os.path.join(self.root, RECORD_FILE), "w", encoding="utf-8") as f:
            json.dump(self.record, f, indent=2, ensure_ascii=False)
            f.write("\n")

    # -- files ---------------------------------------------------------------

    def path(self, rel: str) -> str:
        return os.path.join(self.root, *rel.split("/"))

    def _edited(self, rel: str) -> bool:
        """The file exists and isn't what an import last wrote (never true with --force)."""
        return not self.force and os.path.exists(self.path(rel)) and sha(self.read(rel)) != self.record["files"].get(rel)

    def write(self, rel: str, content: str) -> str:
        """Write a generated file unless the developer changed it. Returns the path actually written."""
        path = self.path(rel)
        if self._edited(rel):
                current = self.read(rel)
                if sha(current) == sha(content):
                    return rel
                stem, ext = os.path.splitext(rel)
                side = f"{stem}.figma{ext}"
                self._put(side, content)
                if (rel, side) not in self.kept:
                    self.kept.append((rel, side))
                self.written.append(side)
                return side
        self._put(rel, content)
        self.record["files"][rel] = sha(content)
        self.written.append(rel)
        return rel

    def rewrite(self, rel: str, content: str) -> None:
        """Replace a file written in this run (after a fix)."""
        self._put(rel, content)
        if rel in self.record["files"]:
            self.record["files"][rel] = sha(content)

    def read(self, rel: str) -> str:
        with open(self.path(rel), encoding="utf-8") as f:
            return f.read()

    def write_asset(self, name: str, data: bytes) -> None:
        path = self.path(f"{OUT_DIR}/assets/{name}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def asset_exists(self, name: str) -> bool:
        return os.path.exists(self.path(f"{OUT_DIR}/assets/{name}"))

    def _put(self, rel: str, content: str) -> None:
        path = self.path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)

    # -- shared files ----------------------------------------------------------

    def write_shared(self) -> None:
        """Navigation between all imported screens, brand colours, image type declarations."""
        self.write(f"{OUT_DIR}/assets.d.ts", ASSETS_DTS)
        self.write(f"{OUT_DIR}/figma-theme.css", theme_css(self.record["palette"], self.record["roles"]))
        screens = list(self.record["screens"].values())
        self.write(f"{OUT_DIR}/screens.tsx", screens_tsx(screens, self._own_navigation(screens)))

    def _own_navigation(self, screens: List[dict]) -> bool:
        """True when the designs' own menus reach every screen, so no tabs are needed on top."""
        # If the developer edited screens.tsx, the new one goes aside, so judge it by the new
        # versions of the screens (also aside where those were edited); else by the files in use.
        aside = dict(self.kept) if self._edited(f"{OUT_DIR}/screens.tsx") else {}
        code = {}
        for s in screens:
            rel = f"{OUT_DIR}/{s['file']}.tsx"
            rel = aside.get(rel, rel)
            if not os.path.exists(self.path(rel)):
                return False
            code[s["file"]] = self.read(rel)
        if not all("onNavigate" in c for c in code.values()):
            return False
        return all(
            any(json.dumps(s["name"], ensure_ascii=False) in c for f, c in code.items() if f != s["file"])
            for s in screens
        )

    def hook_app(self) -> Optional[str]:
        """Show the screens in the app view if views/app.tsx is still the untouched template.

        Returns the line to add by hand when app.tsx was already changed, else None.
        """
        path = self.path("views/app.tsx")
        snippet = 'import FigmaScreens from "./figma/screens";  // and render <FigmaScreens /> in the app view'
        if not os.path.exists(path):
            return snippet
        with open(path, encoding="utf-8") as f:
            current = f.read()
        if "./figma/screens" in current:
            return None
        if APP_TEMPLATE_MARKER not in current:
            return snippet
        match = re.search(r"export default function (\w+)", current)
        name = match.group(1) if match else "ExtensionApp"
        self._put("views/app.tsx", APP_TSX.format(component=name))
        return None


APP_TSX = """import React from "react";
import {{ App, type InitData }} from "askdiana-ui";
import FigmaScreens from "./figma/screens";

export default function {component}({{ init }}: {{ init: InitData; installId: string }}) {{
  return (
    <App bare>
      <FigmaScreens />
    </App>
  );
}}
"""


def screens_tsx(screens: List[dict], own_navigation: bool = False) -> str:
    screens = sorted(screens, key=lambda s: s.get("order", 0))
    imports = "\n".join(f'import {s["component"]} from "./{s["file"]}";' for s in screens)
    rows = "\n".join(
        f'  {{ id: "{s["file"]}", label: {json.dumps(s["name"])}, Screen: {s["component"]} }},' for s in screens
    )
    if own_navigation and len(screens) > 1:
        return f"""// Screens imported from Figma (askdiana figma import). Their own menus switch between
// them. Edit freely: an edited file is never replaced by a later import.
import React, {{ useState }} from "react";
// @ts-ignore: side-effect import of CSS
import "./figma-theme.css";
{imports}

const SCREENS = [
{rows}
];

export default function FigmaScreens() {{
  const [active, setActive] = useState(SCREENS[0].label);
  const {{ Screen }} = SCREENS.find((s) => s.label === active) ?? SCREENS[0];
  return <Screen onNavigate={{setActive}} />;
}}
"""
    return f"""// Screens imported from Figma (askdiana figma import). Edit freely: an edited file is
// never replaced by a later import.
import React from "react";
import {{ Tabs, TabsList, TabsTrigger, TabsContent }} from "askdiana-ui";
// @ts-ignore: side-effect import of CSS
import "./figma-theme.css";
{imports}

const SCREENS = [
{rows}
];

export default function FigmaScreens() {{
  if (SCREENS.length === 1) {{
    const {{ Screen }} = SCREENS[0];
    return <Screen />;
  }}
  return (
    <Tabs defaultValue={{SCREENS[0].id}}>
      <TabsList className="h-auto flex-wrap">
        {{SCREENS.map(({{ id, label }}) => (
          <TabsTrigger key={{id}} value={{id}}>
            {{label}}
          </TabsTrigger>
        ))}}
      </TabsList>
      {{SCREENS.map(({{ id, Screen }}) => (
        <TabsContent key={{id}} value={{id}}>
          <Screen />
        </TabsContent>
      ))}}
    </Tabs>
  );
}}
"""


def theme_css(palette: Dict[str, str], roles: Optional[Dict[str, List[str]]] = None) -> str:
    roles = roles or {}
    light = "\n".join(f"  {var}: {key.replace(FIXED, '')};" for key, var in palette.items())
    changed = [(var, _dark(hexv, roles.get(hexv))) for hexv, var in palette.items() if not hexv.startswith(FIXED)]
    dark = "\n".join(f"  {var}: {value};" for var, value in changed)
    media = "\n".join(f"    {var}: {value};" for var, value in changed)
    return (
        "/* Brand colours from the Figma design that aren't in the AskDiana theme (askdiana figma import).\n"
        "   The dark values are a first guess from how each colour is used; large dark areas keep their\n"
        "   colours. .dark is set by AskDiana, the media query covers the browser preview. */\n"
        f":root {{\n{light}\n}}\n\n.dark {{\n{dark}\n}}\n\n"
        f"@media (prefers-color-scheme: dark) {{\n  :root:not(.light) {{\n{media}\n  }}\n}}\n"
    )


def _dark(hexv: str, roles: Optional[List[str]] = None) -> str:
    r, g, b = (int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, light, s = colorsys.rgb_to_hls(r, g, b)
    if roles == ["text"]:  # must be readable on a dark page
        if light >= 0.6:
            return hexv
        target = 0.72
    elif roles == ["bg"]:  # pale fills turn deep, others stay
        if light <= 0.8:
            return hexv
        target = 0.14
    elif roles == ["border"]:
        if light <= 0.6:
            return hexv
        target = 0.2
    else:  # used in several ways
        if 0.25 <= light <= 0.8:
            return hexv
        target, s = 1 - light, s * 0.8 if light > 0.8 else s
    r, g, b = colorsys.hls_to_rgb(h, target, s)
    return "#" + "".join(f"{round(v * 255):02x}" for v in (r, g, b))


# -- TypeScript check ----------------------------------------------------------

_TS_ERROR = re.compile(r"^(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)$")


def find_tsc(root: str) -> Optional[str]:
    for name in ("tsc.cmd", "tsc") if os.name == "nt" else ("tsc",):
        path = os.path.join(root, "node_modules", ".bin", name)
        if os.path.exists(path):
            return path
    return None


def typecheck(root: str, files: List[str]) -> Optional[Dict[str, List[str]]]:
    """TypeScript errors in the given files (relative paths). None when TypeScript isn't installed."""
    tsc = find_tsc(root)
    if not tsc or not os.path.exists(os.path.join(root, "tsconfig.json")):
        return None
    try:
        proc = subprocess.run(  # noqa: S603 - the project's own tsc
            [tsc, "--noEmit", "-p", "tsconfig.json"], cwd=root, capture_output=True, text=True, timeout=300,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    wanted = {f.replace("\\", "/") for f in files}
    errors: Dict[str, List[str]] = {}
    for line in (proc.stdout + proc.stderr).splitlines():
        m = _TS_ERROR.match(line.strip())
        if not m:
            continue
        rel = m.group(1).replace("\\", "/")
        if rel.startswith("./"):
            rel = rel[2:]
        if rel in wanted:
            errors.setdefault(rel, []).append(f"line {m.group(2)}: {m.group(4)} {m.group(5)}")
    return errors


def has_node_project(root: str) -> bool:
    return os.path.isdir(os.path.join(root, "views")) and os.path.exists(os.path.join(root, "package.json"))
