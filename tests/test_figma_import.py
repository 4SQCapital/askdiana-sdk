import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from askdiana.figma import generate as gen
from askdiana.figma.generate import AIError, LimitReached, bad_imports, extract_code, own_ai
from askdiana.figma.importer import run_import
from askdiana.figma.client import FigmaError
from askdiana.figma.writer import APP_TEMPLATE_MARKER, Project, screens_tsx, theme_css

SCREEN_CODE = """```tsx
import React from "react";
import {{ Stack }} from "askdiana-ui";
// TODO: connect data
export const sample = {{ name: "Asha" }};
export default function {name}({{ data = sample }}: {{ data?: typeof sample }}) {{
  return <Stack>{{data.name}}</Stack>;
}}
```"""


def frame(fid, name, children=None):
    return {"id": fid, "type": "FRAME", "name": name, "layoutMode": "VERTICAL",
            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 400, "height": 800}, "children": children or []}


class FakeFigma:
    def __init__(self, frames, fills=None):
        self.frames = {f["id"]: f for f in frames}
        self.fills = fills or {}

    def file_outline(self, key):
        return {"name": "Sports", "document": {"children": [
            {"type": "CANVAS", "name": "Page 1", "children": list(self.frames.values())}]}}

    def nodes(self, key, ids):
        return {"nodes": {i: {"document": self.frames[i], "components": {}, "styles": {}} for i in ids}}

    def render(self, key, ids, fmt="png", scale=1):
        return {i: f"https://figma/{fmt}/{i}" for i in ids if i != "missing"}

    def image_fills(self, key):
        return self.fills

    def download(self, url):
        return (b"<svg/>", "image/svg+xml") if "/svg/" in url else (b"\x89PNG", "image/png")


class FakeAI:
    label = "fake"

    def __init__(self, limit_after=None):
        self.calls = []
        self.limit_after = limit_after

    def write(self, instructions, text, image):
        self.calls.append((instructions, text, image))
        if self.limit_after is not None and len(self.calls) > self.limit_after:
            raise LimitReached("OpenAI 429: quota used up")
        name = text.split("Component name: ")[1].split("\n")[0] if "Component name: " in text else "X"
        return SCREEN_CODE.format(name=name)


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, "views"))
        with open(os.path.join(self.root, "views", "app.tsx"), "w") as f:
            f.write(f'export default function SportsApp() {{ return <p>{APP_TEMPLATE_MARKER}</p>; }}\n')
        self.figma = FakeFigma([frame("1:1", "Athlete profile"), frame("1:2", "Team analytics")])

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_it(self, ai=None, **kw):
        return run_import(self.root, self.figma, ai or FakeAI(), "https://www.figma.com/design/KEY1234567/S?node-id=1-1",
                          check=False, log=lambda _m: None, **kw)

    def read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8") as f:
            return f.read()

    def test_writes_the_screen_the_shared_files_and_the_record(self):
        ai = FakeAI()
        report = self.run_it(ai)
        self.assertEqual(report.screens[0].written, "views/figma/athlete-profile.tsx")
        self.assertIn("export default function AthleteProfile", self.read("views/figma/athlete-profile.tsx"))
        self.assertIn('import AthleteProfile from "./athlete-profile";', self.read("views/figma/screens.tsx"))
        self.assertIn("declare module", self.read("views/figma/assets.d.ts"))
        self.assertIn("<FigmaScreens />", self.read("views/app.tsx"))
        self.assertIn("export default function SportsApp", self.read("views/app.tsx"))
        record = json.loads(self.read("figma-import.json"))
        self.assertEqual(record["file_key"], "KEY1234567")
        self.assertEqual(record["screens"]["1:1"]["component"], "AthleteProfile")
        # The AI got the tree and the screenshot, not the Figma token or the whole file.
        _instructions, text, image = ai.calls[0]
        self.assertIn('"type":"frame"', text)
        self.assertEqual(image, b"\x89PNG")

    def test_a_file_the_developer_changed_is_kept_and_the_new_one_goes_next_to_it(self):
        self.run_it()
        path = os.path.join(self.root, "views", "figma", "athlete-profile.tsx")
        with open(path, "a") as f:
            f.write("// my change\n")
        report = self.run_it(redo=True)
        self.assertEqual(report.kept, [("views/figma/athlete-profile.tsx", "views/figma/athlete-profile.figma.tsx")])
        self.assertIn("my change", self.read("views/figma/athlete-profile.tsx"))
        self.assertTrue(os.path.exists(os.path.join(self.root, "views", "figma", "athlete-profile.figma.tsx")))
        # --force replaces it.
        report = self.run_it(force=True)
        self.assertEqual(report.kept, [])
        self.assertNotIn("my change", self.read("views/figma/athlete-profile.tsx"))

    def test_a_changed_app_view_is_left_alone_with_a_hint(self):
        with open(os.path.join(self.root, "views", "app.tsx"), "w") as f:
            f.write("export default function SportsApp() { return <p>mine</p>; }\n")
        report = self.run_it()
        self.assertIn("FigmaScreens", report.app_hint)
        self.assertIn("mine", self.read("views/app.tsx"))

    def test_the_ai_rate_limit_stops_the_remaining_screens(self):
        report = run_import(self.root, self.figma, FakeAI(limit_after=1), "KEY1234567", wanted=["Athlete profile", "1-2"],
                            check=False, log=lambda _m: None)
        ok, stopped = report.screens
        self.assertTrue(ok.written)
        self.assertFalse(stopped.written)
        self.assertIn("quota used up", report.stopped)
        self.assertNotIn("TeamAnalytics", self.read("views/figma/screens.tsx"))

    def test_a_picture_figma_cant_give_becomes_a_placeholder_note(self):
        photo = {"id": "p", "type": "RECTANGLE", "name": "Photo", "fills": [{"type": "IMAGE", "imageRef": "gone"}],
                 "absoluteBoundingBox": {"x": 0, "y": 0, "width": 80, "height": 80}}
        self.figma = FakeFigma([frame("1:1", "Athlete profile", [photo])], fills={})
        ai = FakeAI()
        self.run_it(ai)
        self.assertIn("picture not available", ai.calls[0][1])

    def test_a_screen_is_still_written_when_figma_gives_no_pictures(self):
        def limited(key, ids, fmt="png", scale=1):
            raise FigmaError("Figma's rate limit was reached.")

        self.figma.render = limited
        ai = FakeAI()
        report = self.run_it(ai)
        screen = report.screens[0]
        self.assertTrue(screen.written)
        self.assertIsNone(ai.calls[0][2])
        self.assertIn("layout only", " ".join(screen.warnings))

    def test_a_temporary_ai_failure_is_tried_once_more(self):
        class Flaky(FakeAI):
            def write(self, instructions, text, image):
                if not self.calls:
                    self.calls.append(None)
                    raise gen.TemporaryError("Anthropic 529: overloaded")
                return super().write(instructions, text, image)

        ai = Flaky()
        report = self.run_it(ai)
        self.assertTrue(report.screens[0].written)
        self.assertEqual(len(ai.calls), 2)

    def test_running_again_only_does_what_is_missing(self):
        self.run_it()
        again = FakeAI()
        self.run_it(again)
        self.assertEqual(again.calls, [])
        self.assertTrue(os.path.exists(os.path.join(self.root, "views", "figma", "athlete-profile.tsx")))
        self.run_it(again, redo=True)
        self.assertEqual(len(again.calls), 1)

    def test_a_screen_written_without_a_picture_is_written_again_once_there_is_one(self):
        render = self.figma.render

        def limited(key, ids, fmt="png", scale=1):
            raise FigmaError("Figma's rate limit was reached.")

        self.figma.render = limited
        self.run_it()
        ai = FakeAI()
        self.run_it(ai)  # still none: kept, no AI tokens spent
        self.assertEqual(ai.calls, [])
        self.figma.render = render
        self.run_it(ai)
        self.assertEqual(ai.calls[0][2], b"\x89PNG")

    def test_a_screen_that_failed_gets_another_round_in_the_same_run(self):
        class Broken(FakeAI):
            def write(self, instructions, text, image):
                if len(self.calls) < 2:  # the try and its immediate retry
                    self.calls.append(None)
                    raise gen.TemporaryError("Anthropic 529: overloaded")
                return super().write(instructions, text, image)

        report = self.run_it(Broken())
        self.assertTrue(report.screens[0].written)
        self.assertEqual(report.screens[0].error, "")

    def test_images_are_downloaded_with_their_real_extension(self):
        photo = {"id": "p", "type": "RECTANGLE", "name": "Photo", "fills": [{"type": "IMAGE", "imageRef": "r1"}],
                 "absoluteBoundingBox": {"x": 0, "y": 0, "width": 80, "height": 80}}
        self.figma = FakeFigma([frame("1:1", "Athlete profile", [photo])], fills={"r1": "https://figma/img/r1"})
        ai = FakeAI()
        self.run_it(ai)
        self.assertTrue(os.path.exists(os.path.join(self.root, "views", "figma", "assets", "photo.png")))
        self.assertIn('"src":"./assets/photo.png"', ai.calls[0][1])

    def test_a_disallowed_import_is_sent_back_once(self):
        class LucideAI(FakeAI):
            def write(self, instructions, text, image):
                self.calls.append(text)
                if len(self.calls) == 1:
                    return '```tsx\nimport { X } from "lucide-react";\nexport default function A() { return null; }\n```'
                return '```tsx\nexport default function A() { return null; }\n```'

        ai = LucideAI()
        self.run_it(ai)
        self.assertIn("import not allowed: lucide-react", ai.calls[1])


class GenerateTest(unittest.TestCase):
    def test_extract_code_takes_the_fenced_block(self):
        self.assertEqual(extract_code("Here:\n```tsx\nexport default function A() {}\n```\nDone"),
                         "export default function A() {}\n")
        with self.assertRaises(AIError):
            extract_code("Sorry, I can't.")

    def test_only_react_askdiana_ui_and_assets_may_be_imported(self):
        code = ('import React from "react";\nimport { Stack } from "askdiana-ui";\n'
                'import logo from "./assets/logo.svg";\nimport { X } from "lucide-react";\nimport "./other.css";\n')
        self.assertEqual(bad_imports(code), ["lucide-react", "./other.css"])

    def test_own_key_picks_the_provider(self):
        self.assertIsInstance(own_ai("sk-ant-1", None, None, None, None), gen.AnthropicAI)
        self.assertIsInstance(own_ai("sk-1", None, None, None, None), gen.OpenAIAI)
        self.assertIsInstance(own_ai(None, None, None, None, "sk-env"), gen.OpenAIAI)
        with self.assertRaises(AIError):
            own_ai(None, None, None, None, None)

    def _reply(self, status, body):
        r = mock.Mock(status_code=status, text=json.dumps(body))
        r.json.return_value = body
        return r

    def test_a_followed_answer_is_streamed_and_counted(self):
        events = [{"type": "message_start", "message": {"usage": {"input_tokens": 10, "output_tokens": 1}}},
                  {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "co"}},
                  {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "de"}},
                  {"type": "message_delta", "usage": {"output_tokens": 5}}]
        reply = mock.Mock(status_code=200)
        reply.iter_lines.return_value = [("data: " + json.dumps(e)).encode() for e in events]
        ai = own_ai("sk-ant-1", None, None, None, None)
        seen = []
        ai.on_text = seen.append
        with mock.patch.object(gen.requests, "post", return_value=reply) as post:
            self.assertEqual(ai.write("i", "t", None), "code")
        self.assertTrue(post.call_args.kwargs["json"]["stream"])
        self.assertEqual((seen, ai.tokens_in, ai.tokens_out), ([2, 4], 10, 5))

    def test_ai_url_uses_an_openai_compatible_service(self):
        ai = own_ai(None, None, "llama3", None, None, "http://localhost:11434/v1/")
        self.assertIsInstance(ai, gen.OpenAIAI)
        with mock.patch.object(gen.requests, "post", return_value=self._reply(
                200, {"choices": [{"message": {"content": "code"}}]})) as post:
            self.assertEqual(ai.write("i", "t", b"png"), "code")
        self.assertEqual(post.call_args.args[0], "http://localhost:11434/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "llama3")
        self.assertIn("base64,cG5n", json.dumps(post.call_args.kwargs["json"]))

    def test_anthropic_sends_the_picture_and_returns_the_text(self):
        ai = own_ai("sk-ant-1", None, None, None, None)
        with mock.patch.object(gen.requests, "post", return_value=self._reply(
                200, {"content": [{"type": "text", "text": "code"}]})) as post:
            self.assertEqual(ai.write("i", "t", b"png"), "code")
        self.assertEqual(post.call_args.kwargs["headers"]["x-api-key"], "sk-ant-1")
        self.assertEqual(post.call_args.kwargs["json"]["messages"][0]["content"][0]["source"]["data"], "cG5n")

    def test_a_cut_off_answer_is_refused(self):
        ai = own_ai("sk-ant-1", None, None, None, None)
        with mock.patch.object(gen.requests, "post", return_value=self._reply(
                200, {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "export default"}]})):
            with self.assertRaisesRegex(gen.TemporaryError, "cut off"):
                ai.write("i", "t", None)

    def test_rate_limit_stops_and_bad_key_says_so(self):
        ai = own_ai("sk-1", None, None, None, None)
        with mock.patch.object(gen.requests, "post", return_value=self._reply(429, {"error": {"message": "quota"}})):
            with self.assertRaisesRegex(LimitReached, "quota"):
                ai.write("i", "t", None)
        with mock.patch.object(gen.requests, "post", return_value=self._reply(401, {"error": {"message": "bad"}})):
            with self.assertRaisesRegex(AIError, "check your AI key"):
                ai.write("i", "t", None)


class WriterTest(unittest.TestCase):
    def test_dark_values_flip_only_very_light_or_dark_colours(self):
        css = theme_css({"#d4af37": "--figma-gold", "#f8fafc": "--figma-bg"})
        light, dark = css.split("\n.dark {")
        self.assertIn("--figma-gold: #d4af37;", dark)
        self.assertNotIn("--figma-bg: #f8fafc;", dark)
        self.assertIn("--figma-bg: #f8fafc;", light)

    def test_an_unknown_existing_file_is_not_overwritten(self):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "views", "figma"))
            with open(os.path.join(root, "views", "figma", "x.tsx"), "w") as f:
                f.write("mine")
            self.assertEqual(Project(root).write("views/figma/x.tsx", "new"), "views/figma/x.figma.tsx")
        finally:
            shutil.rmtree(root)


class DarkThemeAndMenuTest(unittest.TestCase):
    def test_dark_values_follow_how_a_colour_is_used(self):
        css = theme_css({"#526577": "--figma-note", "#fff4df": "--figma-pale", "fixed:#dbe6ef": "--figma-brand-1"},
                        {"#526577": ["text"], "#fff4df": ["bg"]})
        light, dark = css.split("\n.dark {")
        self.assertIn("--figma-brand-1: #dbe6ef;", light)
        self.assertNotIn("--figma-brand-1", dark)  # large dark areas look the same in both
        self.assertNotIn("--figma-note: #526577;", dark)
        self.assertNotIn("--figma-pale: #fff4df;", dark)
        self.assertIn("prefers-color-scheme: dark", dark)

    def test_menus_replace_the_tabs_only_when_they_reach_every_screen(self):
        root = tempfile.mkdtemp()
        try:
            screens = [{"name": "Overview", "file": "overview", "component": "Overview"},
                       {"name": "Athletes", "file": "athletes", "component": "Athletes"}]
            project = Project(root)
            project.write("views/figma/overview.tsx", 'onNavigate?.("Athletes")')
            project.write("views/figma/athletes.tsx", 'onNavigate?.("Overview")')
            self.assertTrue(project._own_navigation(screens))
            self.assertNotIn("Tabs", screens_tsx(screens, True))
            project.write("views/figma/athletes.tsx", "no menu here")
            self.assertFalse(project._own_navigation(screens))
            self.assertIn("TabsList", screens_tsx(screens, False))
            # An edited screens.tsx: the new one is judged by the new screens set aside.
            project.write("views/figma/screens.tsx", "generated")
            with open(project.path("views/figma/screens.tsx"), "w") as f:
                f.write("mine")
            self.assertEqual(project.write("views/figma/athletes.tsx", "new"), "views/figma/athletes.tsx")
            with open(project.path("views/figma/athletes.tsx"), "w") as f:
                f.write("mine, no menu")
            project.write("views/figma/athletes.tsx", 'onNavigate?.("Overview")')
            self.assertTrue(project._own_navigation(screens))
        finally:
            shutil.rmtree(root)


class RateLimitMessageTests(unittest.TestCase):
    def test_duration_uses_hours_and_days(self):
        from askdiana.figma.progress import duration

        self.assertEqual(duration(45), "45s")
        self.assertEqual(duration(125), "2m 05s")
        self.assertEqual(duration(3900), "1h 05m")
        self.assertEqual(duration(5507 * 60), "3d 19h")

    def test_long_wait_explains_the_plan_limit(self):
        from askdiana.figma.client import FigmaClient

        response = mock.Mock(status_code=429, headers={"Retry-After": str(5507 * 60)}, text="")
        client = FigmaClient("token")
        client.session = mock.Mock(get=mock.Mock(return_value=response))
        with self.assertRaises(FigmaError) as raised:
            client._get("/files/x", cache=False)
        message = str(raised.exception)
        self.assertIn("3d 19h", message)
        self.assertIn("plan", message)


if __name__ == "__main__":
    unittest.main()
