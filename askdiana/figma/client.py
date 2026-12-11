"""Figma REST API: links, token, files, screenshots and images.

Runs on the developer's computer only. The Figma token is sent to Figma and nowhere else.
"""

import hashlib
import json
import os
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

from .progress import duration

API = "https://api.figma.com/v1"
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".askdiana", "figma.json")
CACHE_SECONDS = 3600  # a re-run within the hour doesn't ask Figma again (see --refresh)
_MAX_WAIT = 300  # s; a longer wait is reported instead
_RETRIES = 3


class FigmaError(Exception):
    """A Figma request failed; the message says what to do."""


def parse_link(link: str) -> Tuple[str, Optional[str]]:
    """File key and node id (``12:34``, or None) from a Figma link, or a bare file key."""
    link = link.strip()
    if re.fullmatch(r"[A-Za-z0-9]{10,}", link):
        return link, None
    url = urlparse(link)
    if not url.netloc.endswith("figma.com"):
        raise FigmaError(f"not a Figma link: {link}")
    parts = [p for p in url.path.split("/") if p]
    # /design/<key>/<name>, /file/<key>, /proto/<key>, /board/<key>; a branch: /design/<key>/branch/<branch>/<name>
    if len(parts) < 2 or parts[0] not in ("design", "file", "proto", "board"):
        raise FigmaError(f"can't find the file in this link: {link}")
    key = parts[1]
    if len(parts) >= 4 and parts[2] == "branch":
        key = parts[3]
    node = (parse_qs(url.query).get("node-id") or [None])[0]
    return key, node.replace("-", ":") if node else None


def load_token() -> Optional[str]:
    """FIGMA_TOKEN, or the token saved by ``askdiana figma login``."""
    if os.environ.get("FIGMA_TOKEN"):
        return os.environ["FIGMA_TOKEN"].strip()
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return json.load(f).get("token") or None
    except (OSError, ValueError):
        return None


def save_token(token: Optional[str]) -> None:
    """Save the token for this computer's user, or remove it (None)."""
    if token is None:
        if os.path.exists(TOKEN_FILE):
            os.remove(TOKEN_FILE)
        return
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump({"token": token}, f)
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass  # Windows: the file is already in the user's own profile folder


class FigmaClient:
    def __init__(self, token: str, cache_dir: Optional[str] = None, refresh: bool = False):
        self.session = requests.Session()
        self.session.headers["X-Figma-Token"] = token
        self.cache_dir = cache_dir
        self.refresh = refresh
        self.on_wait = None  # told about a rate limit pause, so it isn't a silent one

    # -- API ---------------------------------------------------------------

    def me(self) -> dict:
        return self._get("/me", cache=False)

    def file_outline(self, key: str) -> dict:
        """The file's name, version and pages with their top-level frames."""
        return self._get(f"/files/{key}", {"depth": 2})

    def nodes(self, key: str, ids: List[str]) -> dict:
        """Full documents of the given nodes, with the components and styles they use."""
        return self._get(f"/files/{key}/nodes", {"ids": ",".join(ids)})

    def render(self, key: str, ids: List[str], fmt: str = "png", scale: float = 1) -> Dict[str, Optional[str]]:
        """Download address of a picture of each node (None when Figma can't draw it)."""
        if not ids:
            return {}
        params = {"ids": ",".join(ids), "format": fmt}
        if fmt == "png":
            params["scale"] = f"{scale:g}"
        return self._get(f"/images/{key}", params).get("images") or {}

    def image_fills(self, key: str) -> Dict[str, str]:
        """Download address of every image used as a fill in the file, by imageRef."""
        return (self._get(f"/files/{key}/images").get("meta") or {}).get("images") or {}

    def download(self, url: str) -> Tuple[bytes, str]:
        """Bytes and content type of a file Figma gave an address for (no token needed)."""
        cached = self._cache_path("dl", url)
        if cached and not self.refresh and _fresh(cached):
            with open(cached, "rb") as f:
                data = f.read()
            with open(cached + ".type", encoding="utf-8") as f:
                return data, f.read()
        try:
            r = requests.get(url, timeout=120)
        except requests.RequestException as e:
            raise FigmaError(f"could not download a picture from Figma: {e}") from e
        if r.status_code != 200:
            raise FigmaError(f"could not download a picture from Figma ({r.status_code})")
        ctype = r.headers.get("Content-Type", "application/octet-stream").split(";")[0]
        if cached:
            with open(cached, "wb") as f:
                f.write(r.content)
            with open(cached + ".type", "w", encoding="utf-8") as f:
                f.write(ctype)
        return r.content, ctype

    # -- plumbing ----------------------------------------------------------

    def _get(self, path: str, params: Optional[dict] = None, cache: bool = True) -> dict:
        cached = self._cache_path("api", path + json.dumps(params or {}, sort_keys=True)) if cache else None
        if cached and not self.refresh and _fresh(cached):
            with open(cached, encoding="utf-8") as f:
                return json.load(f)

        for attempt in range(_RETRIES + 1):
            try:
                r = self.session.get(API + path, params=params, timeout=120)
            except requests.RequestException as e:
                raise FigmaError(f"could not reach Figma: {e}") from e
            if r.status_code == 429 and attempt < _RETRIES and _retry_after(r) <= _MAX_WAIT:
                if self.on_wait:
                    self.on_wait(f"        Figma asks to slow down; waiting {duration(_retry_after(r))}, "
                                 "then carrying on...")
                time.sleep(_retry_after(r))
                continue
            break

        if r.status_code == 403:
            raise FigmaError(
                "Figma refused the token, or it has no access to this file. "
                "Check the token (askdiana figma login) and that the file is shared with you."
            )
        if r.status_code == 404:
            raise FigmaError("Figma can't find this file or screen. Check the link.")
        if r.status_code == 429:
            wait = _retry_after(r)
            if wait > _MAX_WAIT:
                raise FigmaError(
                    f"Figma's rate limit was reached. Try again in about {duration(wait)}. "
                    "The limit depends on the plan of the Figma file and your seat (a free Starter "
                    "plan allows only a few reads a month). A new token doesn't reset it; a file in "
                    "a paid plan, or a copy of the design there, usually has a higher limit."
                )
            raise FigmaError("Figma's rate limit was reached. Try again in a few minutes.")
        if r.status_code != 200:
            raise FigmaError(f"Figma answered {r.status_code}: {r.text[:200]}")
        data = r.json()
        if data.get("err"):
            raise FigmaError(f"Figma: {data['err']}")
        if cached:
            with open(cached, "w", encoding="utf-8") as f:
                json.dump(data, f)
        return data

    def _cache_path(self, kind: str, key: str) -> Optional[str]:
        if not self.cache_dir:
            return None
        os.makedirs(self.cache_dir, exist_ok=True)
        return os.path.join(self.cache_dir, f"{kind}-{hashlib.sha256(key.encode()).hexdigest()[:32]}")


def _retry_after(r) -> int:
    try:
        return int(r.headers.get("Retry-After") or 10)
    except ValueError:
        return 10


def _fresh(path: str) -> bool:
    return os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_SECONDS
