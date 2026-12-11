"""Figma's design JSON -> a small layout tree for the AI.

The predictable parts are decided here, so the AI doesn't have to guess them: auto layout becomes
rows and columns with gaps and padding, colours close to the AskDiana theme become theme classes,
text sizes become Tailwind sizes, images and icons become files, repeated items are counted
once with their texts.
"""

import colorsys
import re
from typing import Dict, List, Optional, Tuple

MAX_NODES = 900
MAX_DEPTH = 14
MAX_TEXT = 300
ICON_MAX_SIZE = 64
REPEAT_MIN = 3

_VECTOR_TYPES = {"VECTOR", "LINE", "STAR", "ELLIPSE", "REGULAR_POLYGON", "BOOLEAN_OPERATION"}
_CONTAINER_TYPES = {"FRAME", "GROUP", "SECTION", "COMPONENT", "COMPONENT_SET", "INSTANCE"}
_SKIP_TYPES = {"SLICE", "STICKY", "CONNECTOR", "SHAPE_WITH_TEXT", "WIDGET", "EMBED", "LINK_UNFURL"}

# AskDiana light theme (askdiana-ui theme.css), as HSL. Dark mode follows from the same classes.
_THEME_HSL = {
    "background": (0, 0, 100),
    "foreground": (209, 88, 13),
    "primary": (209, 88, 13),
    "primary-foreground": (0, 0, 100),
    "secondary": (37, 90, 55),
    "muted": (210, 40, 96.1),
    "muted-foreground": (215.4, 16.3, 46.9),
    "accent": (37, 90, 55),
    "destructive": (0, 84.2, 60.2),
    "border": (214.3, 31.8, 91.4),
}
# A large, dark area (sidebar, header band) keeps its colours in dark mode, and so does all in it.
_BRAND_MIN_AREA = 60_000  # px; a button or a card is smaller
_BRAND_MAX_LIGHT = 0.35
FIXED = "fixed:"  # palette key prefix of colours that are the same in light and dark
# Which tokens make sense for which use.
_ROLE_TOKENS = {
    "bg": ("background", "muted", "primary", "accent", "destructive"),  # "secondary" is grey in dark
    "text": ("foreground", "muted-foreground", "primary-foreground", "destructive"),
    "border": ("border", "primary", "destructive"),
}
_COLOR_MATCH = 26  # max RGB distance (0-441) to treat a design colour as a theme colour

_FONT_SIZES = [(12, "text-xs"), (14, "text-sm"), (16, "text-base"), (18, "text-lg"), (20, "text-xl"),
               (24, "text-2xl"), (30, "text-3xl"), (36, "text-4xl"), (48, "text-5xl"), (60, "text-6xl")]
_FONT_WEIGHTS = {100: "font-thin", 200: "font-extralight", 300: "font-light", 400: "", 500: "font-medium",
                 600: "font-semibold", 700: "font-bold", 800: "font-extrabold", 900: "font-black"}
_ALIGN = {"MIN": "start", "CENTER": "center", "MAX": "end", "SPACE_BETWEEN": "between", "BASELINE": "start"}


def _hsl_to_rgb(h: float, s: float, light: float) -> Tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb(h / 360, light / 100, s / 100)
    return round(r * 255), round(g * 255), round(b * 255)


_THEME_RGB = {name: _hsl_to_rgb(*hsl) for name, hsl in _THEME_HSL.items()}


def slug(text: str, fallback: str = "item") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:48].strip("-") or fallback


class Simplifier:
    """Simplify one screen. Collects the images, icons and brand colours it needs on the way."""

    def __init__(self, components: Optional[dict] = None, styles: Optional[dict] = None,
                 palette: Optional[Dict[str, str]] = None, asset_names: Optional[Dict[str, str]] = None,
                 roles: Optional[Dict[str, List[str]]] = None):
        self.components = components or {}
        self.styles = styles or {}
        # Shared across screens, so the same colour or image gets the same name everywhere.
        self.palette = palette if palette is not None else {}  # hex -> CSS variable
        self.asset_names = asset_names if asset_names is not None else {}  # imageRef / icon key -> file name
        self.roles = roles if roles is not None else {}  # hex -> how it is used: bg, text, border
        self._fixed = False  # inside a brand surface
        self.images: Dict[str, str] = {}  # imageRef -> file name (without extension)
        self.icons: Dict[str, str] = {}  # node id to export as SVG -> file name
        self.warnings: List[str] = []
        self._count = 0
        self._absolute = 0
        self._omitted = 0

    def screen(self, node: dict) -> dict:
        tree = self._node(node, parent_box=None, parent_auto=False, depth=0) or {"type": "frame"}
        tree["w"], tree["h"] = _size(node)
        if self._absolute:
            self.warnings.append(
                f"{self._absolute} group(s) don't use auto layout, so their items have fixed positions. "
                "Auto layout in Figma gives better results."
            )
        if self._omitted:
            self.warnings.append(f"The screen is very large: {self._omitted} deeply nested layer(s) were left out.")
        return tree

    # -- nodes -------------------------------------------------------------

    def _node(self, node: dict, parent_box: Optional[dict], parent_auto: bool, depth: int) -> Optional[dict]:
        ntype = node.get("type", "")
        if node.get("visible") is False or ntype in _SKIP_TYPES:
            return None
        if self._count >= MAX_NODES or depth > MAX_DEPTH:
            self._omitted += 1
            return None
        self._count += 1

        out: dict = {}
        if ntype == "LINE":
            return {"type": "divider"}
        if self._is_icon(node):
            out = {"type": "icon", "name": node.get("name", ""), "src": f"./assets/{self._icon(node)}.svg"}
            out["w"], out["h"] = _size(node)
            self._place(out, node, parent_box, parent_auto)
            return out

        if ntype == "TEXT":
            out = self._text(node)
        elif ntype == "RECTANGLE" and _image_fill(node):
            out = {"type": "image", "name": node.get("name", "")}
        elif ntype in _CONTAINER_TYPES or ntype == "RECTANGLE":
            out = {"type": "frame" if ntype != "INSTANCE" else "instance", "name": node.get("name", "")}
            comp = self._component_name(node)
            if comp:
                out["component"] = comp
        else:
            return None

        outside = self._fixed
        self._fixed = outside or (ntype != "TEXT" and _brand_surface(node))
        self._paint(out, node)
        self._place(out, node, parent_box, parent_auto)
        auto = self._layout(out, node)

        children = node.get("children") or []
        if children and ntype != "TEXT":
            kids = self._children(children, node.get("absoluteBoundingBox"), auto, depth)
            if kids:
                out["children"] = kids
        self._fixed = outside
        return out

    def _children(self, children: List[dict], box: Optional[dict], auto: bool, depth: int) -> List[dict]:
        if not auto and len(children) > 1:
            self._absolute += 1
        simplified = [c for c in (self._node(ch, box, auto, depth + 1) for ch in children) if c]
        return _collapse_repeats(simplified)

    def _text(self, node: dict) -> dict:
        style = node.get("style") or {}
        text = (node.get("characters") or "")[:MAX_TEXT]
        out: dict = {"type": "text", "text": text}
        cls = [_font_size(style.get("fontSize")), _FONT_WEIGHTS.get(_round_weight(style.get("fontWeight")), "")]
        align = (style.get("textAlignHorizontal") or "").lower()
        if align in ("center", "right"):
            cls.append(f"text-{align}")
        if style.get("textCase") == "UPPER":
            cls.append("uppercase")
        if style.get("textDecoration") == "UNDERLINE":
            cls.append("underline")
        out["tw"] = " ".join(c for c in cls if c)
        if style.get("fontFamily"):
            out["font"] = style["fontFamily"]
        color = _solid(node.get("fills"))
        if color:
            out["color"] = self._color(color, "text", node, "fill")
        text_style = (node.get("styles") or {}).get("text")
        if text_style and text_style in self.styles:
            out["style"] = self.styles[text_style].get("name", "")
        return out

    # -- properties --------------------------------------------------------

    def _paint(self, out: dict, node: dict) -> None:
        # A text's fill is its text colour (see _text), not a background.
        fills = [] if node.get("type") == "TEXT" else [f for f in node.get("fills") or [] if f.get("visible", True)]
        image = _image_fill(node)
        if image:
            name = self._image(image, node)
            out["src"] = f"./assets/{name}"
            out["fit"] = "contain" if image.get("scaleMode") == "FIT" else "cover"
        color = _solid(fills)
        if color:
            out["bg"] = self._color(color, "bg", node, "fill")
        elif any(f.get("type", "").startswith("GRADIENT") for f in fills):
            out["bg"] = "gradient"
        stroke = _solid(node.get("strokes"))
        if stroke and node.get("strokeWeight", 0):
            out["border"] = self._color(stroke, "border", node, "stroke")
            if node.get("strokeWeight", 1) > 1:
                out["border_px"] = round(node["strokeWeight"])
        radius = node.get("cornerRadius")
        if radius:
            out["radius"] = "full" if radius >= min(_size(node)) / 2 else round(radius)
        if any(e.get("type") == "DROP_SHADOW" and e.get("visible", True) for e in node.get("effects") or []):
            out["shadow"] = True
        opacity = node.get("opacity")
        if opacity is not None and opacity < 0.98:
            out["opacity"] = round(opacity, 2)

    def _layout(self, out: dict, node: dict) -> bool:
        mode = node.get("layoutMode")
        if mode not in ("HORIZONTAL", "VERTICAL", "GRID"):
            return False
        lay: dict = {"dir": "grid" if mode == "GRID" else ("row" if mode == "HORIZONTAL" else "column")}
        if node.get("itemSpacing"):
            lay["gap"] = round(node["itemSpacing"])
        pad = [round(node.get(k, 0) or 0) for k in ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft")]
        if any(pad):
            lay["pad"] = pad[0] if len(set(pad)) == 1 else pad
        if node.get("primaryAxisAlignItems", "MIN") != "MIN":
            lay["justify"] = _ALIGN.get(node["primaryAxisAlignItems"], "start")
        if node.get("counterAxisAlignItems", "MIN") != "MIN":
            lay["align"] = _ALIGN.get(node["counterAxisAlignItems"], "start")
        if node.get("layoutWrap") == "WRAP":
            lay["wrap"] = True
        out["layout"] = lay
        return True

    def _place(self, out: dict, node: dict, parent_box: Optional[dict], parent_auto: bool) -> None:
        sizing = {}
        for axis, key in (("w", "layoutSizingHorizontal"), ("h", "layoutSizingVertical")):
            value = node.get(key)
            if value in ("FILL", "HUG"):
                sizing[axis] = value.lower()
        if node.get("layoutGrow") == 1 and "w" not in sizing:
            sizing["grow"] = True
        if sizing:
            out["sizing"] = sizing
        if node.get("type") != "TEXT" and "w" not in out:
            out["w"], out["h"] = _size(node)
        if parent_box and not parent_auto:
            box = node.get("absoluteBoundingBox") or {}
            out["pos"] = [round(box.get("x", 0) - parent_box.get("x", 0)), round(box.get("y", 0) - parent_box.get("y", 0))]

    # -- colours, images, icons, components ---------------------------------

    def _color(self, rgba: Tuple[int, int, int, float], role: str, node: dict, style_kind: str) -> str:
        r, g, b, a = rgba
        best, dist = None, 1e9
        for token in () if self._fixed else _ROLE_TOKENS[role]:  # theme classes change in dark
            tr, tg, tb = _THEME_RGB[token]
            d = ((r - tr) ** 2 + (g - tg) ** 2 + (b - tb) ** 2) ** 0.5
            if d < dist:
                best, dist = token, d
        if best and dist <= _COLOR_MATCH:
            cls = f"{role}-{best}" if role != "bg" else f"bg-{'card' if best == 'background' else best}"
            return cls if a >= 0.98 else f"{cls}/{round(a * 100)}"
        hexv = f"#{r:02x}{g:02x}{b:02x}"
        key = FIXED + hexv if self._fixed else hexv
        if not self._fixed and role not in self.roles.setdefault(hexv, []):
            self.roles[hexv].append(role)
        if key not in self.palette:
            style_id = (node.get("styles") or {}).get(style_kind)
            base = slug(self.styles.get(style_id, {}).get("name", ""), "") if style_id else ""
            name = base or f"color-{len(self.palette) + 1}"
            if self._fixed:
                name = f"brand-{base}" if base else f"brand-{len(self.palette) + 1}"
            used = set(self.palette.values())
            var, n = f"--figma-{name}", 2
            while var in used:
                var, n = f"--figma-{name}-{n}", n + 1
            self.palette[key] = var
        var = self.palette[key]
        return f"var({var})" if a >= 0.98 else f"var({var}) {round(a * 100)}%"

    def _image(self, fill: dict, node: dict) -> str:
        ref = fill.get("imageRef") or ""
        if ref not in self.asset_names:
            self.asset_names[ref] = self._unique(slug(node.get("name", ""), "image"))
        self.images[ref] = self.asset_names[ref]
        return self.asset_names[ref]

    def _icon(self, node: dict) -> str:
        key = "icon:" + (node.get("componentId") or f"{node.get('name', '')}:{_size(node)}")
        if key not in self.asset_names:
            self.asset_names[key] = self._unique(slug(node.get("name", ""), "icon"))
        name = self.asset_names[key]
        if name not in self.icons.values():
            self.icons[node["id"]] = name
        return name

    def _unique(self, base: str) -> str:
        used = set(self.asset_names.values())
        name, n = base, 2
        while name in used:
            name, n = f"{base}-{n}", n + 1
        return name

    def _component_name(self, node: dict) -> Optional[str]:
        comp = self.components.get(node.get("componentId") or "")
        if not comp:
            return None
        name = comp.get("name", "")
        # Variants are named "Size=Large, State=Hover"; the set has the real name.
        set_id = comp.get("componentSetId")
        if set_id and set_id in self.components:
            name = f"{self.components[set_id].get('name', '')} ({name})"
        return name

    def _is_icon(self, node: dict) -> bool:
        ntype = node.get("type")
        w, h = _size(node)
        if ntype in _VECTOR_TYPES:
            return True  # any vector shape is exported as an SVG file, whatever its size
        if ntype not in _CONTAINER_TYPES or max(w, h) > ICON_MAX_SIZE:
            return False
        leaves = list(_leaves(node))
        return bool(leaves) and all(leaf.get("type") in _VECTOR_TYPES for leaf in leaves)


# -- helpers -----------------------------------------------------------------


def _size(node: dict) -> Tuple[int, int]:
    box = node.get("absoluteBoundingBox") or {}
    return round(box.get("width", 0) or 0), round(box.get("height", 0) or 0)


def _brand_surface(node: dict) -> bool:
    color = _solid(node.get("fills"))
    w, h = _size(node)
    if not color or color[3] < 0.98 or w * h < _BRAND_MIN_AREA:
        return False
    return colorsys.rgb_to_hls(*(v / 255 for v in color[:3]))[1] <= _BRAND_MAX_LIGHT


def _leaves(node: dict):
    kids = [c for c in node.get("children") or [] if c.get("visible") is not False]
    if not kids:
        yield node
    for c in kids:
        yield from _leaves(c)


def _solid(paints) -> Optional[Tuple[int, int, int, float]]:
    for p in paints or []:
        if p.get("visible", True) and p.get("type") == "SOLID" and "color" in p:
            c = p["color"]
            alpha = c.get("a", 1) * p.get("opacity", 1)
            return round(c["r"] * 255), round(c["g"] * 255), round(c["b"] * 255), alpha
    return None


def _image_fill(node: dict) -> Optional[dict]:
    for p in node.get("fills") or []:
        if p.get("visible", True) and p.get("type") == "IMAGE" and p.get("imageRef"):
            return p
    return None


def _font_size(px) -> str:
    if not px:
        return ""
    return min(_FONT_SIZES, key=lambda s: abs(s[0] - px))[1]


def _round_weight(weight) -> int:
    try:
        return min(_FONT_WEIGHTS, key=lambda w: abs(w - float(weight)))
    except (TypeError, ValueError):
        return 400


def _signature(node: dict) -> str:
    """Same structure and look -> same signature; texts and sizes don't matter.

    The look counts, or a highlighted item would be shown to the AI as one like the others.
    """
    look = "|".join(str(node.get(k, "")) for k in ("component", "bg", "border", "color", "tw", "opacity", "repeat"))
    kids = ",".join(_signature(k) for k in node.get("children") or [])
    return f"{node.get('type')}:{look}[{kids}]"


def _texts(node: dict) -> List[str]:
    if "items" in node:  # a collapsed row inside (cells of a table row): every one's texts
        return [text for item in node["items"] for text in item]
    if node.get("type") == "text":
        return [node.get("text", "")]
    out: List[str] = []
    for k in node.get("children") or []:
        out.extend(_texts(k))
    return out


def _collapse_repeats(nodes: List[dict]) -> List[dict]:
    """3+ items in a row with the same structure: keep the first, count them, keep each one's texts."""
    out: List[dict] = []
    i = 0
    while i < len(nodes):
        sig = _signature(nodes[i])
        j = i + 1
        while j < len(nodes) and _signature(nodes[j]) == sig:
            j += 1
        if j - i >= REPEAT_MIN and nodes[i].get("type") != "text":
            first = dict(nodes[i])
            first["repeat"] = j - i
            first["items"] = [_texts(n) for n in nodes[i:j]][:50]
            out.append(first)
        else:
            out.extend(nodes[i:j])
        i = j
    return out


def frames_of(node: dict) -> List[dict]:
    """The screens in a node: itself if it's a frame, the frames in it if it's a page or section."""
    ntype = node.get("type")
    if ntype in ("CANVAS", "SECTION"):
        out: List[dict] = []
        for child in node.get("children") or []:
            if child.get("visible") is False:
                continue
            if child.get("type") == "SECTION":
                out.extend(frames_of(child))
            elif child.get("type") in ("FRAME", "COMPONENT", "INSTANCE"):
                out.append(child)
        return out
    return [node]
