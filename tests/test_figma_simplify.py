import json
import unittest

from askdiana.figma.client import FigmaError, parse_link
from askdiana.figma.simplify import Simplifier, frames_of


def box(x=0, y=0, w=100, h=40):
    return {"x": x, "y": y, "width": w, "height": h}


def solid(r, g, b, a=1.0):
    return [{"type": "SOLID", "color": {"r": r / 255, "g": g / 255, "b": b / 255, "a": a}}]


def text(chars, size=14, weight=400, color=(66, 84, 109), **kw):
    return {"id": kw.pop("id", "t"), "type": "TEXT", "characters": chars, "absoluteBoundingBox": box(),
            "style": {"fontSize": size, "fontWeight": weight, "fontFamily": "Inter"}, "fills": solid(*color), **kw}


def card(n):
    return {"id": f"c{n}", "type": "INSTANCE", "componentId": "comp1", "name": "Athlete card",
            "absoluteBoundingBox": box(w=200, h=120), "layoutMode": "VERTICAL", "itemSpacing": 8,
            "children": [text(f"Athlete {n}", 16, 600), text(f"{10 + n}.2s", 12)]}


class ParseLinkTest(unittest.TestCase):
    def test_design_link_with_a_screen(self):
        self.assertEqual(parse_link("https://www.figma.com/design/AbC123xyz0/Sports?node-id=12-34&t=x"),
                         ("AbC123xyz0", "12:34"))

    def test_file_link_branch_and_bare_key(self):
        self.assertEqual(parse_link("https://figma.com/file/AbC123xyz0/Sports"), ("AbC123xyz0", None))
        self.assertEqual(parse_link("https://www.figma.com/design/AbC123xyz0/branch/BrAnCh12345/Sports"),
                         ("BrAnCh12345", None))
        self.assertEqual(parse_link("AbC123xyz0"), ("AbC123xyz0", None))

    def test_other_links_are_refused(self):
        with self.assertRaises(FigmaError):
            parse_link("https://example.com/design/AbC123xyz0")
        with self.assertRaises(FigmaError):
            parse_link("https://www.figma.com/community/file/123")


class SimplifyTest(unittest.TestCase):
    def screen(self, children, **kw):
        node = {"id": "1:1", "type": "FRAME", "name": "Athlete profile", "absoluteBoundingBox": box(w=1440, h=900),
                "layoutMode": "VERTICAL", "itemSpacing": 24, "paddingTop": 32, "paddingBottom": 32,
                "paddingLeft": 32, "paddingRight": 32, "fills": solid(255, 255, 255), "children": children}
        node.update(kw)
        return node

    def test_auto_layout_becomes_a_layout_with_gap_and_padding(self):
        tree = Simplifier().screen(self.screen([text("Hello")]))
        self.assertEqual(tree["layout"], {"dir": "column", "gap": 24, "pad": 32})
        self.assertEqual((tree["w"], tree["h"]), (1440, 900))
        self.assertEqual(tree["bg"], "bg-card")

    def test_text_gets_tailwind_size_weight_and_a_theme_colour(self):
        tree = Simplifier().screen(self.screen([text("Results", 23, 600, color=(4, 31, 62))]))
        t = tree["children"][0]
        self.assertEqual(t["text"], "Results")
        self.assertEqual(t["tw"], "text-2xl font-semibold")
        self.assertEqual(t["color"], "text-foreground")

    def test_a_brand_colour_becomes_a_css_variable_named_after_its_style(self):
        palette = {}
        node = text("Gold", color=(212, 175, 55))
        node["styles"] = {"fill": "S:1"}
        simp = Simplifier(styles={"S:1": {"name": "Brand/Gold"}}, palette=palette)
        tree = simp.screen(self.screen([node]))
        self.assertEqual(tree["children"][0]["color"], "var(--figma-brand-gold)")
        self.assertEqual(palette, {"#d4af37": "--figma-brand-gold"})

    def test_repeated_items_are_kept_once_with_each_ones_texts(self):
        tree = Simplifier(components={"comp1": {"name": "Athlete card"}}).screen(
            self.screen([{"id": "g", "type": "FRAME", "name": "Grid", "absoluteBoundingBox": box(w=900, h=300),
                          "layoutMode": "HORIZONTAL", "layoutWrap": "WRAP", "children": [card(i) for i in range(5)]}])
        )
        grid = tree["children"][0]
        self.assertEqual(len(grid["children"]), 1)
        first = grid["children"][0]
        self.assertEqual(first["repeat"], 5)
        self.assertEqual(first["component"], "Athlete card")
        self.assertEqual(first["items"][4], ["Athlete 4", "14.2s"])
        self.assertTrue(grid["layout"]["wrap"])

    def test_hidden_layers_are_left_out_and_lines_are_dividers(self):
        hidden = text("secret", visible=False)
        line = {"id": "l", "type": "LINE", "absoluteBoundingBox": box(h=1)}
        tree = Simplifier().screen(self.screen([hidden, line]))
        self.assertEqual(tree["children"], [{"type": "divider"}])

    def test_images_and_icons_are_collected_as_files(self):
        photo = {"id": "p", "type": "RECTANGLE", "name": "Athlete photo", "absoluteBoundingBox": box(w=80, h=80),
                 "fills": [{"type": "IMAGE", "imageRef": "ref1", "scaleMode": "FILL"}], "cornerRadius": 40}
        icon = {"id": "i", "type": "FRAME", "name": "Trophy", "absoluteBoundingBox": box(w=24, h=24),
                "children": [{"id": "v", "type": "VECTOR", "absoluteBoundingBox": box(w=20, h=20)}]}
        simp = Simplifier()
        tree = simp.screen(self.screen([photo, icon]))
        img, ico = tree["children"]
        self.assertEqual((img["type"], img["src"], img["radius"]), ("image", "./assets/athlete-photo", "full"))
        self.assertEqual((ico["type"], ico["src"]), ("icon", "./assets/trophy.svg"))
        self.assertEqual(simp.images, {"ref1": "athlete-photo"})
        self.assertEqual(simp.icons, {"i": "trophy"})

    def test_groups_without_auto_layout_get_positions_and_a_warning(self):
        a = text("A", id="a")
        a["absoluteBoundingBox"] = box(x=10, y=20)
        b = text("B", id="b")
        b["absoluteBoundingBox"] = box(x=10, y=80)
        simp = Simplifier()
        tree = simp.screen(self.screen([a, b], layoutMode="NONE"))
        self.assertEqual([c["pos"] for c in tree["children"]], [[10, 20], [10, 80]])
        self.assertIn("auto layout", simp.warnings[0])

    def test_frames_of_a_page_are_its_top_frames_and_those_in_sections(self):
        page = {"type": "CANVAS", "children": [
            {"id": "1", "type": "FRAME"}, {"id": "2", "type": "TEXT"},
            {"id": "s", "type": "SECTION", "children": [{"id": "3", "type": "FRAME"}]},
            {"id": "4", "type": "FRAME", "visible": False},
        ]}
        self.assertEqual([f["id"] for f in frames_of(page)], ["1", "3"])


class RepeatTest(unittest.TestCase):
    def test_every_text_of_a_table_reaches_the_tree(self):
        def row(n, cells):
            return {"id": f"r{n}", "type": "FRAME", "name": "row", "layoutMode": "HORIZONTAL",
                    "absoluteBoundingBox": box(w=900), "children": [text(c, id=f"{n}-{c}") for c in cells]}

        rows = [row(n, [f"Event {n}", f"Venue {n}", f"Date {n}"]) for n in range(5)]
        table = {"id": "s", "type": "FRAME", "name": "table", "layoutMode": "VERTICAL",
                 "absoluteBoundingBox": box(w=900, h=400), "children": rows}
        tree = json.dumps(Simplifier().screen(table))
        for n in range(5):
            for word in ("Event", "Venue", "Date"):
                self.assertIn(f"{word} {n}", tree)


class BrandSurfaceTest(unittest.TestCase):
    def test_a_large_dark_area_gets_fixed_colours_and_a_button_stays_themed(self):
        def box(kind, w, h, rgb, children=()):
            return {"id": "n", "type": kind, "name": "n", "children": list(children),
                    "fills": [{"type": "SOLID", "color": dict(zip("rgb", (v / 255 for v in rgb)))}],
                    "absoluteBoundingBox": {"x": 0, "y": 0, "width": w, "height": h}}

        navy, white = (4, 36, 62), (255, 255, 255)
        sidebar = box("FRAME", 224, 800, navy, [box("TEXT", 100, 20, white)])
        screen = box("FRAME", 1280, 800, white, [sidebar, box("FRAME", 120, 36, navy)])
        palette = {}
        tree = Simplifier(palette=palette).screen(screen)
        side, button = tree["children"]
        self.assertEqual(button["bg"], "bg-primary")
        self.assertTrue(side["bg"].startswith("var(--figma-brand-"))
        self.assertTrue(side["children"][0]["color"].startswith("var(--figma-brand-"))
        self.assertNotIn("bg", side["children"][0])  # a text's fill is not a background
        self.assertEqual(set(palette), {"fixed:#04243e", "fixed:#ffffff"})


if __name__ == "__main__":
    unittest.main()
