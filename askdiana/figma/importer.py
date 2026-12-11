"""askdiana figma import: Figma screens -> React views in the extension project."""

import hashlib
import json
import mimetypes
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .client import FigmaClient, FigmaError, parse_link
from .generate import AI, AIError, LimitReached, TemporaryError, bad_imports, extract_code
from .progress import duration
from .prompt import FIX_INSTRUCTIONS, INSTRUCTIONS, PROMPT_VERSION, fix_input, screen_input
from .simplify import Simplifier, frames_of, slug
from .writer import OUT_DIR, Project, component_name, typecheck

SCREENSHOT_MAX_EDGE = 2000  # px; the tree carries the exact numbers, the picture only the look
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}


@dataclass
class Screen:
    node_id: str
    name: str
    doc: dict
    components: dict
    styles: dict
    file: str = ""
    component: str = ""
    tree: dict = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    written: str = ""  # path actually written (the screen file, or its .figma.tsx side file)
    error: str = ""
    stamp: str = ""  # what it was written from: the same stamp means nothing to redo


@dataclass
class Report:
    screens: List[Screen] = field(default_factory=list)
    kept: List[Tuple[str, str]] = field(default_factory=list)
    unchecked: bool = False
    type_errors: Dict[str, List[str]] = field(default_factory=dict)
    app_hint: Optional[str] = None
    stopped: str = ""  # why the run stopped early (the AI's rate limit or quota)


def list_frames(figma: FigmaClient, link: str) -> Tuple[str, List[Tuple[str, str, str]]]:
    """File name and (page, frame id, frame name) of every top-level screen in the file."""
    key, _node = parse_link(link)
    outline = figma.file_outline(key)
    rows = []
    for page in (outline.get("document") or {}).get("children") or []:
        for frame in frames_of(page):
            rows.append((page.get("name", ""), frame["id"], frame.get("name", "")))
    return outline.get("name", ""), rows


def pick_screens(figma: FigmaClient, link: str, wanted: Optional[List[str]],
                 choose: Optional[Callable[[List[Tuple[str, str, str]]], List[str]]]) -> Tuple[str, List[str]]:
    """File key and the ids of the screens to import."""
    key, node = parse_link(link)
    if wanted:
        _name, rows = list_frames(figma, link)
        by_name = {name.strip().lower(): fid for _p, fid, name in rows}
        ids = []
        frame_ids = {fid for _p, fid, _n in rows}
        for w in wanted:
            w = w.strip()
            as_id = w.replace("-", ":") if re.fullmatch(r"\d+[-:]\d+", w) else w
            fid = as_id if as_id in frame_ids else by_name.get(w.lower())
            if not fid:
                raise FigmaError(f"no screen '{w}' in this file. See: askdiana figma list <link>")
            ids.append(fid)
        return key, ids
    if node:
        doc = figma.nodes(key, [node]).get("nodes", {}).get(node) or {}
        frames = frames_of(doc.get("document") or {})
        if not frames:
            raise FigmaError("no screens (frames) at this link.")
        return key, [f["id"] for f in frames]
    _name, rows = list_frames(figma, link)
    if not rows:
        raise FigmaError("this file has no screens (frames).")
    if not choose:
        raise FigmaError("the link points to the whole file. Link to one screen (right-click it -> "
                         "Copy link to selection) or name screens with --screens.")
    ids = choose(rows)
    if not ids:
        raise FigmaError("no screens chosen.")
    return key, ids


def run_import(root: str, figma: FigmaClient, ai: AI, link: str, *, wanted: Optional[List[str]] = None,
               choose=None, force: bool = False, redo: bool = False, check: bool = True, log: Callable[[str], None] = print,
               status: Optional[Callable] = None) -> Report:
    """status: a progress.Status-like factory for a live line while waiting (the CLI passes it).

    A screen written completely before, from the same design, is left alone, so running the command
    again only does what is missing. redo (or force) writes every screen again.
    """
    started = time.monotonic()
    report = Report()
    project = Project(root, force=force)

    log("Reading the design from Figma...")
    figma.on_wait = log
    key, ids = pick_screens(figma, link, wanted, choose)
    data = figma.nodes(key, ids)
    screens = []
    for nid in ids:
        entry = (data.get("nodes") or {}).get(nid)
        if not entry:
            raise FigmaError(f"Figma returned nothing for screen {nid}.")
        screens.append(Screen(nid, entry["document"].get("name", "Screen"), entry["document"],
                              entry.get("components") or {}, entry.get("styles") or {}))
    report.screens = screens

    _name_screens(project, screens)
    images, icons = _simplify(project, screens)
    _download_assets(project, figma, key, images, icons, log)
    for s in screens:
        _drop_missing_assets(project, s.tree)

    # Every screen of the extension, so a menu in one can open another.
    new = {s.node_id for s in screens}
    names = [v["name"] for k, v in project.record["screens"].items() if k not in new] + [s.name for s in screens]
    todo = []
    for s in screens:
        s.stamp = _stamp(s, names)
        done = project.record["screens"].get(s.node_id, {})
        if (not (redo or force) and done.get("stamp") == s.stamp
                and os.path.exists(project.path(f"{OUT_DIR}/{s.file}.tsx"))):
            if done.get("picture"):
                log(f"  {s.name}: already written and unchanged (--redo writes it again)")
                continue
        todo.append(s)

    if todo:
        log(f"Writing {len(todo)} screen(s) with {ai.label}. The Figma token and file stay on this computer;")
        log("only each screen's layout and a picture of it are sent.")
        log("Each screen shows in the preview (npm run dev) as soon as it is written.")
    pictures = _pictures(figma, key, todo, log)

    def write_one(s: Screen, position: str) -> None:
        w, h = s.tree.get("w", 0), s.tree.get("h", 0)
        log(f"  {position} {s.name} ({w}x{h})")
        screen_started = time.monotonic()
        try:
            png = _download_picture(figma, pictures.get(s.node_id))
            done = project.record["screens"].get(s.node_id, {})
            if (png is None and not (redo or force) and done.get("stamp") == s.stamp
                    and os.path.exists(project.path(f"{OUT_DIR}/{s.file}.tsx"))):
                s.warnings.append("still no picture from Figma, so the earlier version is kept; run again later")
                return
            with _waiting(status, "AI is writing the code", ai):
                try:
                    code = _write_screen(ai, s, png, names)
                except TemporaryError as e:
                    log(f"\n        {e}; trying once more")
                    code = _write_screen(ai, s, png, names)
        except LimitReached as e:
            report.stopped = str(e)
            s.error = str(e)
            return
        except (AIError, FigmaError) as e:
            s.error = str(e)
            log(f"        failed: {e}")
            return
        if png is None:
            s.warnings.append("no picture from Figma, so it was written from the layout only; "
                              "the next import writes it again")
        s.error = ""
        s.written = project.write(f"{OUT_DIR}/{s.file}.tsx", code)
        order = project.record["screens"].get(s.node_id, {}).get("order", len(project.record["screens"]))
        project.record["screens"][s.node_id] = {"name": s.name, "file": s.file, "component": s.component,
                                                "order": order, "stamp": s.stamp, "picture": png is not None}
        # Shown at once in a running preview; saved so an interrupted run is remembered.
        project.write_shared()
        report.app_hint = project.hook_app()
        project.save(file_key=key, prompt_version=PROMPT_VERSION, ai=ai.label)
        lines, todos = len(code.splitlines()), code.count("TODO")
        log(f"        done in {duration(time.monotonic() - screen_started)}: {s.written}, "
            f"{lines} lines, {todos} TODO{'' if todos == 1 else 's'}")

    for i, s in enumerate(todo, 1):
        if report.stopped:
            s.error = "not imported: " + report.stopped
            continue
        write_one(s, f"[{i}/{len(todo)}]")

    # What failed gets one more round in this run, so it needn't be started again.
    failed = [s for s in todo if s.error]
    if failed and not report.stopped:
        log(f"Trying the {len(failed)} unfinished screen(s) again...")
        for i, s in enumerate(failed, 1):
            if not report.stopped:
                write_one(s, f"[retry {i}/{len(failed)}]")

    written = [s.written for s in screens if s.written]
    if check and written:
        log("Checking the code with TypeScript...")
        with _waiting(status, "checking"):
            errors = typecheck(root, project.written)
        if errors is None:
            report.unchecked = True
        else:
            for s in screens:
                if s.written in errors and not report.stopped:
                    log(f"  fixing {s.written}")
                    try:
                        with _waiting(status, "AI is fixing it", ai):
                            answer = ai.write(FIX_INSTRUCTIONS,
                                              fix_input(project.read(s.written), errors[s.written]), None)
                        project.rewrite(s.written, extract_code(answer))
                    except LimitReached as e:
                        report.stopped = str(e)
                    except AIError as e:
                        s.warnings.append(f"fix failed: {e}")
            if any(s.written in errors for s in screens):
                errors = typecheck(root, project.written) or {}
            report.type_errors = {f: e for f, e in errors.items() if e}

    project.save(file_key=key, prompt_version=PROMPT_VERSION, ai=ai.label)
    report.kept = project.kept
    used = ""
    if getattr(ai, "tokens_out", 0):
        used = f" AI tokens: {ai.tokens_in:,} in, {ai.tokens_out:,} out."
    log(f"Finished in {duration(time.monotonic() - started)}.{used}")
    return report


# -- steps ---------------------------------------------------------------------


@contextmanager
def _waiting(status: Optional[Callable], label: str, ai: Optional[AI] = None):
    """A live status line around a slow step; with ``ai``, it follows the answer as it arrives."""
    if status is None:
        yield
        return
    with status(label) as line:
        if ai is not None:
            ai.on_text = line.received
        try:
            yield
        finally:
            if ai is not None:
                ai.on_text = None


def _stamp(s: Screen, names: List[str]) -> str:
    """What a screen is written from: the design, the other screens' names and our instructions."""
    source = json.dumps([PROMPT_VERSION, sorted(names), s.tree], sort_keys=True)
    return hashlib.sha256(source.encode()).hexdigest()[:16]


def _name_screens(project: Project, screens: List[Screen]) -> None:
    """Same Figma screen -> same file and component as last time; new ones get free names."""
    previous = project.record["screens"]
    used_files = {v["file"] for k, v in previous.items() if k not in {s.node_id for s in screens}}
    used_components = {v["component"] for k, v in previous.items() if k not in {s.node_id for s in screens}}
    used_components.update({"FigmaScreens", "React"})
    for s in screens:
        old = previous.get(s.node_id)
        if old and old["file"] not in used_files and old["component"] not in used_components:
            s.file, s.component = old["file"], old["component"]
            used_files.add(s.file)
            used_components.add(s.component)
            continue
        base, name, n = slug(s.name, "screen"), slug(s.name, "screen"), 2
        while name in used_files or name in ("screens", "assets"):
            name, n = f"{base}-{n}", n + 1
        used_files.add(name)
        s.file = name
        s.component = component_name(s.name, used_components)


def _simplify(project: Project, screens: List[Screen]) -> Tuple[Dict[str, str], Dict[str, str]]:
    images: Dict[str, str] = {}
    icons: Dict[str, str] = {}
    for s in screens:
        simp = Simplifier(s.components, s.styles, project.record["palette"], project.record["assets"],
                          project.record["roles"])
        s.tree = simp.screen(s.doc)
        s.warnings.extend(simp.warnings)
        images.update(simp.images)
        icons.update(simp.icons)
    return images, icons


def _download_assets(project: Project, figma: FigmaClient, key: str, images: Dict[str, str],
                     icons: Dict[str, str], log) -> None:
    if not getattr(figma, "refresh", False):
        files = project.record.get("asset_files", {})
        images = {ref: name for ref, name in images.items()
                  if not (name in files and project.asset_exists(files[name]))}
    if images:
        log(f"Downloading {len(images)} image(s)...")
        try:
            urls = figma.image_fills(key)
            for ref, name in images.items():
                if not urls.get(ref):
                    continue
                body, ctype = figma.download(urls[ref])
                ext = _EXT.get(ctype) or (mimetypes.guess_extension(ctype) or ".png").lstrip(".")
                project.write_asset(f"{name}.{ext}", body)
                project.record["assets"][ref] = name
                project.record.setdefault("asset_files", {})[name] = f"{name}.{ext}"
        except FigmaError as e:
            log(f"Some images are left as placeholders: {e}")
    # Icons already downloaded are kept (--refresh fetches them again).
    if not getattr(figma, "refresh", False):
        icons = {nid: name for nid, name in icons.items() if not project.asset_exists(f"{name}.svg")}
    if icons:
        log(f"Downloading {len(icons)} icon(s)...")
        try:
            urls = figma.render(key, list(icons), fmt="svg")
            for nid, name in icons.items():
                if urls.get(nid):
                    body, _ctype = figma.download(urls[nid])
                    project.write_asset(f"{name}.svg", body)
        except FigmaError as e:
            log(f"Some icons are left as placeholders: {e}")


def _drop_missing_assets(project: Project, node: dict) -> None:
    """Point image sources at the downloaded files; drop the ones Figma couldn't give."""
    src = node.get("src")
    if src:
        name = src[len("./assets/"):]
        files = project.record.get("asset_files", {})
        if not name.endswith(".svg") and name in files:
            name = files[name]
        if project.asset_exists(name):
            node["src"] = f"./assets/{name}"
        else:
            del node["src"]
            node["note"] = "picture not available from Figma: leave a muted placeholder box"
    for child in node.get("children") or []:
        _drop_missing_assets(project, child)


def _pictures(figma: FigmaClient, key: str, screens: List[Screen], log) -> Dict[str, str]:
    """Download addresses of the screens' pictures: one request per scale, not one per screen.

    The picture only helps the AI with the look, so a screen without one is still written.
    """
    by_scale: Dict[float, List[str]] = {}
    for s in screens:
        edge = max(s.tree.get("w", 0), s.tree.get("h", 0), 1)
        by_scale.setdefault(round(max(0.1, min(1.0, SCREENSHOT_MAX_EDGE / edge)), 2), []).append(s.node_id)
    urls: Dict[str, str] = {}
    for scale, ids in by_scale.items():
        try:
            urls.update(figma.render(key, ids, fmt="png", scale=scale))
        except FigmaError as e:
            log(f"No screen pictures: {e}")
            break
    return urls


def _download_picture(figma: FigmaClient, url: Optional[str]) -> Optional[bytes]:
    if not url:
        return None
    try:
        return figma.download(url)[0]
    except FigmaError:
        return None


def _write_screen(ai: AI, s: Screen, png: Optional[bytes], names: List[str]) -> str:
    answer = ai.write(INSTRUCTIONS, screen_input(s.component, s.name, s.tree, names), png)
    code = extract_code(answer)
    bad = bad_imports(code)
    if bad:
        errors = [f"import not allowed: {m} (only react, askdiana-ui and ./assets files)" for m in bad]
        code = extract_code(ai.write(FIX_INSTRUCTIONS, fix_input(code, errors), None))
        if bad_imports(code):
            s.warnings.append("still imports packages the extension doesn't have: " + ", ".join(bad_imports(code)))
    return code
