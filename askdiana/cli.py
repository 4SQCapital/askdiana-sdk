"""
Command-line tool for Ask DIANA extensions.

Usage::

    askdiana init my_extension
    askdiana dev --port 5004
    askdiana scaffold model TaskTracker
    askdiana scaffold service task
    askdiana scaffold controller tasks
    askdiana db validate
    askdiana db schema
    askdiana db push --install-id <id> --version 1.0.0
    askdiana package
    askdiana deploy
    askdiana figma login
    askdiana figma import <figma link>
"""

import argparse
import contextlib
import getpass
import glob
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import zipfile
from typing import List, NoReturn, Optional, Tuple

import requests
import urllib3
import websocket
from dotenv import load_dotenv

from . import figma
from .client import AskDianaClient
from .discovery import discover_models

_GLOBAL_DIR = os.path.join(os.path.expanduser("~"), ".askdiana")
_GLOBAL_CONFIG = os.path.join(_GLOBAL_DIR, "config.json")
_BUILTIN_INSTANCES = {"saas": {"url": "https://app.askdiana.ai"}}

_CONFIG_FILE = ".askdiana.json"
_DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
_FALSEY = ("false", "0", "no")
_PACKAGE_MANAGERS = ("npm", "pnpm", "yarn", "bun")
_REQUIRED_PROJECT_FILES = ("app.py", "requirements.txt", "manifest.json")
SUPPORTED_CONTRACTS = ("1",)
_RELAY_TIMEOUT = 600  # Matches CHAT_RESPOND_TIMEOUT and INVOKE_TIMEOUT on the platform.

ERP_TEMPLATE_DIR = os.path.join(_DATA_DIR, "erp_template")
ERP_DEFAULT_COLOR = "#3b82f6"
ERP_DOTFILE_PREFIX = "dot."

APP_TEMPLATE = '''"""
{name} -- Ask DIANA Extension.
"""

import logging
import os

from dotenv import load_dotenv
from flask import jsonify, request

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO)

app = ExtensionApp(__name__)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    app.verify_request()
    install_id = request.get_json()["data"]["install_id"]
    app.setup_models(install_id, version="1.0.0")
    return jsonify({{"ok": True}}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    app.verify_request()
    return jsonify({{"ok": True}}), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("FLASK_DEBUG") == "1")
'''

APP_TEMPLATE_REACT = '''"""
{name} -- Ask DIANA Extension.
"""

import logging
import os

from dotenv import load_dotenv
from flask import jsonify, request, send_from_directory

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO)

app = ExtensionApp(__name__)

VIEWS_STATIC = os.path.join(os.path.dirname(__file__), "static")


@app.flask.route("/ui", strict_slashes=False)
def extension_ui():
    return send_from_directory(VIEWS_STATIC, "index.html")


@app.flask.route("/ui/<path:filename>")
def extension_ui_assets(filename):
    return send_from_directory(VIEWS_STATIC, filename)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    app.verify_request()
    install_id = request.get_json()["data"]["install_id"]
    app.setup_models(install_id, version="1.0.0")
    return jsonify({{"ok": True}}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    app.verify_request()
    return jsonify({{"ok": True}}), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("FLASK_DEBUG") == "1")
'''

MANIFEST_TEMPLATE_SCHEMA = """{
  "name": "%(name)s",
  "slug": "%(slug)s",
  "version": "1.0.0",
  "contract": "1",
  "type": "processor",
  "description": "TODO: describe your extension",
  "short_description": "TODO: short description",
  "permissions": [],
  "pricing": {
    "model": "free"
  },
  "ui": {
    "type": "schema",
    "settings_form": {
      "fields": [
        {
          "name": "api_key",
          "type": "password",
          "label": "API Key",
          "required": false,
          "placeholder": "Enter your API key"
        }
      ]
    }
  }
}
"""

MANIFEST_TEMPLATE_REACT = """{
  "name": "%(name)s",
  "slug": "%(slug)s",
  "version": "1.0.0",
  "contract": "1",
  "type": "processor",
  "description": "TODO: describe your extension",
  "short_description": "TODO: short description",
  "permissions": [],
  "pricing": {
    "model": "free"
  },
  "ui": {
    "type": "iframe",
    "url": "http://localhost:5000/ui",
    "height": "600px",
    "views": { "settings": true, "app": true, "response": true }
  }
}
"""

VIEWS_PACKAGE_JSON = """{
  "name": "%(slug)s-views",
  "private": true,
  "type": "module",
  "scripts": {
    "dev": "node dev.mjs",
    "build": "vite build"
  },
  "dependencies": {
    "askdiana-ui": "file:./%(tgz)s",
    "react": "^18.3.1",
    "react-dom": "^18.3.1"
  },
  "devDependencies": {
    "@types/node": "^20.0.0",
    "@types/react": "^18.3.0",
    "@types/react-dom": "^18.3.0",
    "@vitejs/plugin-react": "^4.3.1",
    "autoprefixer": "^10.4.19",
    "postcss": "^8.4.40",
    "tailwindcss": "^3.4.3",
    "tailwindcss-animate": "^1.0.7",
    "typescript": "^5.4.0",
    "vite": "^5.3.0",
    "vite-plugin-singlefile": "^2.3.3"
  }
}
"""

VIEWS_VITE_CONFIG = """import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import { viteSingleFile } from "vite-plugin-singlefile";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    base: env.VITE_BASE_URL ?? "/ui/",
    plugins: [react(), viteSingleFile()],
    build: { outDir: "static", emptyOutDir: true, cssCodeSplit: false },
  };
});
"""

VIEWS_POSTCSS_CONFIG = """export default { plugins: { tailwindcss: {}, autoprefixer: {} } };
"""

VIEWS_TAILWIND_CONFIG = """import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: ["class"],
  content: [
    "./index.html",
    "./views/**/*.{ts,tsx}",
    "./node_modules/askdiana-ui/src/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
      },
      colors: {
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
      },
    },
  },
  plugins: [require("tailwindcss-animate")],
};
export default config;
"""

VIEWS_INDEX_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Extension UI</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/views/index.tsx"></script>
  </body>
</html>
"""

VIEWS_INDEX_TSX = '''// @ts-ignore: side-effect import of CSS module
import "./tailwind.css";
import React from "react";
import {{ createRoot }} from "react-dom/client";
import {{ bridge, applyTheme, type InitData }} from "askdiana-ui";
import {component}App from "./app";
import {component}Response from "./response";

const params = new URLSearchParams(location.search);
const view = params.get("view") || "app";
const installId = params.get("install_id") || "";

function Root() {{
  const [init, setInit] = React.useState<InitData | null>(null);
  React.useEffect(() => {{
    bridge.ready((data) => {{ applyTheme(data.theme); setInit(data); }});
    // Inline views size the host iframe to their content; the settings dialog keeps a fixed height.
    const stopResize =
      view === "response" || view === "open" || view === "app"
        ? bridge.autoResize()
        : undefined;
    const t = setTimeout(
      () => setInit((s) => s ?? ({{ installId, view, config: {{}}, params: {{}} }} as InitData)),
      400,
    );
    return () => {{ clearTimeout(t); stopResize?.(); }};
  }}, []);

  if (!init) return <div className="p-4 text-sm text-muted-foreground">Loading...</div>;
  if (view === "response") return <{component}Response init={{init}} installId={{installId}} />;
  return <{component}App init={{init}} installId={{installId}} />;
}}

createRoot(document.getElementById("root")!).render(<Root />);
'''

VIEWS_APP_TSX = '''import React from "react";
import {{ App, type InitData }} from "askdiana-ui";

export default function {component}App({{ init }}: {{ init: InitData; installId: string }}) {{
  return (
    <App bare>
      <div className="space-y-2 p-4">
        <h1 className="text-lg font-semibold">{name}</h1>
        <p className="text-sm text-muted-foreground">Build your extension UI here.</p>
      </div>
    </App>
  );
}}
'''

VIEWS_RESPONSE_TSX = '''import React from "react";
import {{ Response, type InitData }} from "askdiana-ui";

export default function {component}Response({{ init }}: {{ init: InitData; installId: string }}) {{
  // init.params from the host: blocks (parsed rich_response, if any), content (raw reply), message_id.
  const serverBlocks = init.params?.blocks as any[] | undefined;
  if (serverBlocks) return <Response blocks={{serverBlocks}} />;
  const content = init.params?.content as string | undefined;
  if (content) return <Response content={{content}} />;
  return (
    <Response>
      <p className="text-sm">Build your chat response view here.</p>
    </Response>
  );
}}
'''

VIEWS_TSCONFIG = """{
  "compilerOptions": {
    "target": "ES2020",
    "lib": ["ES2020", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "moduleResolution": "Bundler",
    "jsx": "react-jsx",
    "types": ["node"],
    "strict": true,
    "skipLibCheck": true,
    "noEmit": true
  },
  "include": ["*.ts", "*.tsx", "views/**/*.ts", "views/**/*.tsx"]
}
"""

VIEWS_TAILWIND_CSS = """@tailwind base;
@tailwind components;
@tailwind utilities;

@layer base {
  * {
    @apply border-border;
  }

  body {
    @apply bg-background text-foreground;
  }
}
"""

GITIGNORE_DEFAULT = ".env\n.askdiana.json\n__pycache__/\n*.pyc\n.venv/\n"
GITIGNORE_REACT = GITIGNORE_DEFAULT + "node_modules/\nstatic/\naskdiana-ui-*.tgz\n"

ENV_TEMPLATE = """ASKDIANA_API_KEY=askd_your_key_here
"""

MODELS_INIT = '''"""Extension models -- discovered automatically by ExtensionApp."""
'''

SERVICES_INIT = '''"""Extension services -- business logic layer."""
'''

CONTROLLERS_INIT = '''"""Extension controllers -- Flask Blueprints, discovered automatically."""
'''

MODEL_TEMPLATE = '''"""
{class_name} model.
"""

from askdiana import DateTimeField, ExtModel, StringField


class {class_name}(ExtModel):
    """TODO: describe this model."""

    __tablename__ = "ext_{table_name}"

    id = StringField(primary_key=True, max_length=36)
    install_id = StringField(max_length=36, nullable=False)
    created_at = DateTimeField(nullable=True)
'''

SERVICE_TEMPLATE = '''"""
{class_name}Service -- business logic for {name}.
"""

from askdiana import ExtensionService


class {class_name}Service(ExtensionService):
    """TODO: implement business logic."""
'''

CONTROLLER_TEMPLATE = '''"""
{name} controller -- Flask Blueprint with routes.
"""

from flask import Blueprint, jsonify

from askdiana.controller import install_id_required

{bp_var} = Blueprint("{name}", __name__)


@{bp_var}.route("/api/{name}", methods=["GET"])
@install_id_required
def list_{name}():
    """TODO: implement."""
    return jsonify({{"success": True, "{name}": []}}), 200
'''

# Mirrors the backend's extensions_schema_validator.py.
_ALLOWED_COLUMN_TYPES = {"string", "text", "integer", "float", "boolean", "datetime", "date", "json"}
_RESERVED_TABLE_NAMES = {"extension_data", "extension_storage", "extension_schema_registry", "alembic_version"}
_MAX_TABLE_NAME_LENGTH = 64
_MAX_COLUMNS_PER_TABLE = 50

_PACKAGE_EXCLUDES = {
    ".env", ".env.local", ".env.production", ".env.development",
    ".askdiana.json",
    "__pycache__", ".git", ".venv", "venv", "env",
    "node_modules", ".mypy_cache", ".pytest_cache",
    ".DS_Store", "Thumbs.db",
}


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _load_env() -> None:
    load_dotenv(dotenv_path=os.path.join(os.getcwd(), ".env"), override=True)


def _load_project_config() -> dict:
    try:
        with open(os.path.join(os.getcwd(), _CONFIG_FILE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _verify_ssl(config: dict) -> bool:
    from_env = os.environ.get("ASKDIANA_VERIFY_SSL", "").lower()
    from_config = str(config.get("verify_ssl", "")).lower()
    return from_env not in _FALSEY and from_config not in _FALSEY


def _load_global_config() -> dict:
    try:
        with open(_GLOBAL_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("default", "saas")
    data.setdefault("instances", {})
    return data


def _save_global_config(data: dict) -> None:
    os.makedirs(_GLOBAL_DIR, exist_ok=True)
    with open(_GLOBAL_CONFIG, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def _all_instances(gcfg: dict) -> dict:
    return {**_BUILTIN_INSTANCES, **gcfg["instances"]}


def _resolve_platform(config: dict, instance_name: Optional[str] = None) -> Tuple[str, bool, str]:
    gcfg = _load_global_config()
    instances = _all_instances(gcfg)

    def named(name: str, source: str):
        if name not in instances:
            known = ", ".join(sorted(instances))
            _fail(f"unknown instance '{name}' (known: {known}). Add it with: askdiana instance add {name} <url>")
        inst = instances[name]
        return inst["url"], inst.get("verify_ssl", True), source

    name = instance_name or os.environ.get("ASKDIANA_INSTANCE", "")
    env_url = os.environ.get("ASKDIANA_PLATFORM_URL", "")

    if name:
        url, verify, source = named(name, f"instance '{name}'")
    elif env_url:
        url, verify, source = env_url, True, "ASKDIANA_PLATFORM_URL"
    elif config.get("instance"):
        url, verify, source = named(config["instance"], f"instance '{config['instance']}' ({_CONFIG_FILE})")
    elif config.get("platform_url"):
        url, verify, source = config["platform_url"], True, f"platform_url in {_CONFIG_FILE}"
    else:
        default = gcfg["default"] if gcfg["default"] in instances else "saas"
        url, verify, source = named(default, f"default instance '{default}'")

    return url.rstrip("/"), verify and _verify_ssl(config), source


def _json_body(response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _read_manifest(project_dir: str) -> dict:
    try:
        with open(os.path.join(project_dir, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        _fail(f"could not read manifest.json: {e}")


def _ui_tarballs() -> List[str]:
    return sorted(glob.glob(os.path.join(_DATA_DIR, "askdiana-ui-*.tgz")))


def _write(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _to_class_name(name: str) -> str:
    """'task_tracker' -> 'TaskTracker'."""
    return "".join(word.capitalize() for word in name.replace("-", "_").split("_"))


def _to_component_name(name: str) -> str:
    """A valid JS/TS identifier: 'my-test-ext' -> 'MyTestExt', 'CuraAI kpi' -> 'CuraAIKpi', '2fa' -> 'Ext2fa'."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    ident = "".join(p[:1].upper() + p[1:] for p in parts)
    if not ident or ident[0].isdigit():
        ident = f"Ext{ident}"
    return ident


def _detect_package_manager() -> str:
    """The first of pnpm, yarn, bun, npm found on PATH."""
    for pm in ("pnpm", "yarn", "bun", "npm"):
        if shutil.which(pm):
            return pm
    return "npm"


def _ask_ui_mode() -> str:
    try:
        answer = input("Add React UI components? (recommended for rich settings/open views) [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return "react" if answer.strip().lower() in ("y", "yes") else "schema"


def _ask_package_manager() -> str:
    detected = _detect_package_manager()
    choices = {str(i): pm for i, pm in enumerate(_PACKAGE_MANAGERS, 1)}
    default = str(_PACKAGE_MANAGERS.index(detected) + 1)
    print("Which package manager?  1) npm  2) pnpm  3) yarn  4) bun")
    try:
        raw = input(f"Choice [{default}]: ").strip()
    except (EOFError, KeyboardInterrupt):
        raw = ""
    return choices.get(raw, detected)


def cmd_init(args):
    """Create a new extension project directory."""
    name = args.name
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    base = os.path.join(os.getcwd(), name)

    if os.path.exists(base):
        _fail(f"directory '{name}' already exists.")

    if args.erp:
        _init_erp(base, name, slug, args.color)
        return

    ui_mode = args.ui or _ask_ui_mode()
    package_manager = _ask_package_manager() if ui_mode == "react" and args.ui is None else None
    react = ui_mode == "react"

    os.makedirs(base, exist_ok=True)
    _write(os.path.join(base, "app.py"), (APP_TEMPLATE_REACT if react else APP_TEMPLATE).format(name=name))
    manifest_template = MANIFEST_TEMPLATE_REACT if react else MANIFEST_TEMPLATE_SCHEMA
    _write(os.path.join(base, "manifest.json"), manifest_template % {"name": name, "slug": slug})
    _write(os.path.join(base, ".env.example"), ENV_TEMPLATE)
    _write(os.path.join(base, "requirements.txt"), "askdiana\nflask\npython-dotenv\nrequests\n")
    _write(os.path.join(base, ".gitignore"), GITIGNORE_REACT if react else GITIGNORE_DEFAULT)

    if react:
        _scaffold_react_views(base, name, slug)

    print(f"\nCreated extension project: {name}/  (ui: {ui_mode})")
    print(f"  cd {name}")
    print("  pip install askdiana[app]")
    print("  # Edit .askdiana.json with your platform URL")
    print("  # Edit .env with your ASKDIANA_API_KEY")
    print("  # Add code: askdiana scaffold model|service|controller <name>")
    if react:
        if package_manager:
            _install_node_dependencies(base, name, package_manager)
        else:
            print("  # Build the UI: npm install && npm run build")
        print("  # (settings_form in manifest.json is not used in react mode —")
        print("  #  customize views/app.tsx / views/response.tsx instead)")
    else:
        print('  # Customize manifest.json\'s "ui.settings_form.fields" — the host')
        print("  #  renders the settings form for you, no frontend code needed")
    print("  askdiana dev --port 5000")


def _install_node_dependencies(base: str, name: str, package_manager: str) -> None:
    print(f"\nInstalling Node dependencies with {package_manager}...")
    result = subprocess.run([package_manager, "install"], cwd=base, check=False)
    if result.returncode == 0:
        print(f"  Done — run `cd {name} && {package_manager} run build` to build the UI.")
    else:
        print(
            f"  Note: {package_manager} install failed — run it manually: "
            f"cd {name} && {package_manager} install && {package_manager} run build",
            file=sys.stderr,
        )


def _init_erp(base: str, name: str, slug: str, color: Optional[str]) -> None:
    """Create an ERP connector project on the askdiana.erp kit from data/erp_template."""
    color = color or ERP_DEFAULT_COLOR
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        _fail(f"--color must look like #13B5EA (got {color!r}).")
    tarballs = _ui_tarballs()
    if not tarballs:
        _fail("no askdiana-ui tarball bundled with the SDK.")
    values = {
        "__NAME__": name,
        "__SLUG__": slug,
        "__PACK__": slug.replace("-", "_"),
        "__COMPONENT__": _to_component_name(name),
        "__COLOR__": color,
        "__TGZ__": os.path.basename(tarballs[-1]),
    }

    def fill(text: str) -> str:
        for key, value in values.items():
            text = text.replace(key, value)
        return text

    for src in sorted(glob.glob(os.path.join(ERP_TEMPLATE_DIR, "**", "*"), recursive=True)):
        if os.path.isdir(src) or "__pycache__" in src:
            continue
        head, tail = os.path.split(os.path.relpath(src, ERP_TEMPLATE_DIR))
        if tail.startswith(ERP_DOTFILE_PREFIX):
            tail = "." + tail[len(ERP_DOTFILE_PREFIX):]
        dest = os.path.join(base, fill(os.path.join(head, tail)))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(src, encoding="utf-8") as f:
            content = fill(f.read())
        with open(dest, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    shutil.copy2(tarballs[-1], os.path.join(base, values["__TGZ__"]))

    print(f"\nCreated ERP connector project: {name}/")
    print(f"  cd {name}")
    print("  pip install askdiana[app]")
    print("  python -m unittest discover -s tests -t .     # the starter pack passes as-is")
    print(f"  # Edit pack/{values['__PACK__']}.yaml and demo_data.py for your vendor")
    print("  # Build the UI: pnpm install && pnpm build")
    print("  askdiana dev --port 5000")


def _forward_to_local(port: int, api_key: str, incoming: dict) -> Tuple[dict, int]:
    """Send one relayed platform request to the local extension and return (body, status)."""
    try:
        response = requests.request(
            method=incoming.get("method", "POST"),
            # 127.0.0.1, not localhost: on Windows, localhost tries IPv6 first and Flask only
            # listens on IPv4, which costs ~2 s per request.
            url=f"http://127.0.0.1:{port}{incoming.get('path', '/api/chat')}",
            json=incoming.get("body", {}),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=_RELAY_TIMEOUT,
        )
        return response.json(), response.status_code
    except (requests.RequestException, ValueError) as e:
        return {"error": str(e)}, 502


def _relay_loop(platform_url: str, api_key: str, port: int, verify_ssl: bool) -> None:
    """Long-poll the platform relay and forward each request to the local extension."""
    session = requests.Session()
    session.verify = verify_ssl
    session.headers["X-API-Key"] = api_key
    poll_url = f"{platform_url}/api/ext/relay/poll"
    respond_url = f"{platform_url}/api/ext/relay/respond"

    while True:
        try:
            response = session.get(poll_url, params={"timeout": 30}, timeout=35)
            payload = _json_body(response)
            if response.status_code != 200 or "request" not in payload:
                time.sleep(2)
                continue
            incoming = payload["request"]
            if not isinstance(incoming, dict) or "request_id" not in incoming:
                continue
            body, status = _forward_to_local(port, api_key, incoming)
            session.post(
                f"{respond_url}/{incoming['request_id']}",
                json={"status": status, "body": body},
                timeout=10,
            )
        except requests.RequestException:
            time.sleep(2)


def _relay_ws_loop(platform_url: str, api_key: str, port: int, verify_ssl: bool) -> bool:
    """Forward requests pushed over a WebSocket to the local extension.

    Returns False if the first connection fails, so the caller can fall back to long-polling.
    """
    scheme, host = platform_url.split("://", 1)
    ws_url = f"{'wss' if scheme == 'https' else 'ws'}://{host}/api/ext/relay/ws"
    connected = threading.Event()

    def on_open(ws):
        connected.set()

    send_lock = threading.Lock()

    def forward(ws, incoming):
        """Runs on its own thread so a slow request never blocks others."""
        body, status = _forward_to_local(port, api_key, incoming)
        reply = {"type": "response", "request_id": incoming.get("request_id"), "body": body, "status": status}
        try:
            with send_lock:
                ws.send(json.dumps(reply))
        except websocket.WebSocketException as e:
            print(f"  Relay WS: could not send reply ({e}); the platform will report a timeout.", file=sys.stderr)

    def on_message(ws, message):
        try:
            incoming = json.loads(message)
        except ValueError:
            return
        if not isinstance(incoming, dict) or incoming.get("type") != "request":
            return
        threading.Thread(target=forward, args=(ws, incoming), daemon=True).start()

    def on_error(ws, error):
        print(f"  Relay WS error: {error}", file=sys.stderr)

    app = websocket.WebSocketApp(
        ws_url,
        header=[f"X-API-Key: {api_key}"],
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
    )
    sslopt = None if verify_ssl else {"cert_reqs": ssl.CERT_NONE}
    run_options = {"sslopt": sslopt, "ping_interval": 25, "reconnect": 5}
    threading.Thread(target=app.run_forever, kwargs=run_options, daemon=True).start()
    return connected.wait(timeout=5)


def _start_relay(platform_url: str, api_key: str, port: int, verify_ssl: bool) -> None:
    try:
        if _relay_ws_loop(platform_url, api_key, port, verify_ssl):
            print("  Relay active (WebSocket) — requests will be forwarded to your local server.")
            return
    except (ValueError, OSError, websocket.WebSocketException) as e:
        print(f"  WS relay unavailable ({e}), falling back to HTTP poll relay.", file=sys.stderr)

    print("  Relay active (HTTP poll) — requests from the platform will be forwarded to your local server.")
    threading.Thread(target=_relay_loop, args=(platform_url, api_key, port, verify_ssl), daemon=True).start()


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _next_free_port(start: int, tries: int = 50) -> Optional[int]:
    return next((p for p in range(start + 1, start + 1 + tries) if not _port_in_use(p)), None)


def _read_dev_manifest() -> Optional[dict]:
    path = os.path.join(os.getcwd(), "manifest.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"  Warning: could not read manifest.json: {e}", file=sys.stderr)
        return None


def _warn_if_ui_not_built(manifest: Optional[dict]) -> None:
    ui = (manifest or {}).get("ui")
    if not isinstance(ui, dict) or ui.get("type") != "iframe":
        return
    cwd = os.getcwd()
    built = (os.path.join(cwd, "views", "static", "index.html"), os.path.join(cwd, "static", "index.html"))
    if not any(os.path.exists(path) for path in built):
        print(
            "  Note: static/index.html not found — run `npm run build` (or `pnpm run build`) before opening the UI.",
            file=sys.stderr,
        )


def _register(platform_url: str, api_key: str, webhook_url: str, manifest: Optional[dict], verify_ssl: bool) -> bool:
    payload = {"webhook_url": webhook_url}
    if manifest:
        payload["manifest"] = manifest
    try:
        response = requests.post(
            f"{platform_url}/api/ext/register",
            json=payload,
            headers={"X-API-Key": api_key},
            timeout=15,
            verify=verify_ssl,
        )
    except requests.RequestException as e:
        print(f"  Warning: could not reach platform: {e}", file=sys.stderr)
        return False
    if response.status_code != 200:
        message = _json_body(response).get("message") or response.text[:200]
        print(f"  Warning: registration failed ({response.status_code}): {message}", file=sys.stderr)
        return False
    print(f"  Registered! version_id={_json_body(response).get('version_id', 'unknown')}")
    return True


def cmd_dev(args):
    """Register with the platform and run the extension locally.

    Needs ASKDIANA_API_KEY in .env; the API key identifies the extension and its workspace.
    """
    _load_env()
    config = _load_project_config()
    port = args.port if args.port is not None else int(os.environ.get("PORT", 5000))

    # The relay finds the extension by API key, so only an implicit port may move; --port and tunnels are fixed.
    if args.port is None and not config.get("webhook_url") and _port_in_use(port):
        free = _next_free_port(port)
        if free:
            print(f"Port {port} is in use (another extension?), using {free} instead.")
            port = free

    platform_url, verify_ssl, source = _resolve_platform(config, args.instance)
    print(f"AskDiana: {platform_url}  ({source})")
    api_key = os.environ.get("ASKDIANA_API_KEY", "")

    if not api_key:
        _fail("ASKDIANA_API_KEY is required in .env")
    if not verify_ssl:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    manifest = _read_dev_manifest()
    _warn_if_ui_not_built(manifest)

    webhook_url = config.get("webhook_url") or f"http://localhost:{port}"
    print(f"Registering {webhook_url} with {platform_url}...")
    if _register(platform_url, api_key, webhook_url, manifest, verify_ssl):
        _start_relay(platform_url, api_key, port, verify_ssl)
    else:
        print("  Continuing anyway — the extension will start but may not receive requests.", file=sys.stderr)

    print(f"\nStarting extension on port {port}...")
    if not os.path.exists(os.path.join(os.getcwd(), "app.py")):
        _fail(f"app.py not found in {os.getcwd()}")

    # Debugger and auto-reload locally only; templates read FLASK_DEBUG so packages ship without them.
    env = {"FLASK_DEBUG": "1", **os.environ, "PORT": str(port)}
    if not env.get("ASKDIANA_BASE_URL"):
        env["ASKDIANA_BASE_URL"] = platform_url
    if not verify_ssl:
        env["ASKDIANA_VERIFY_SSL"] = "false"
    try:
        subprocess.run([sys.executable, "app.py"], env=env, check=False)
    except KeyboardInterrupt:
        print("\nExtension stopped.")


def cmd_scaffold(args):
    """Generate a model, service, or controller file."""
    scaffolders = {"model": _scaffold_model, "service": _scaffold_service, "controller": _scaffold_controller}
    scaffolders[args.kind](args.name)


def _scaffold_react_views(base: str, name: str, slug: str) -> None:
    """Write a minimal askdiana-ui React project: build files at the root, sources in views/."""
    views = os.path.join(base, "views")
    os.makedirs(views, exist_ok=True)

    tarballs = _ui_tarballs()
    if tarballs:
        tgz_name = os.path.basename(tarballs[-1])
        shutil.copy2(tarballs[-1], os.path.join(base, tgz_name))
    else:
        tgz_name = "askdiana-ui-0.2.0.tgz"
        print(
            f"Warning: no askdiana-ui tarball in {_DATA_DIR} — package.json will reference {tgz_name}, "
            "which you must supply.",
            file=sys.stderr,
        )

    _write(os.path.join(base, "package.json"), VIEWS_PACKAGE_JSON % {"slug": slug, "tgz": tgz_name})
    _write(os.path.join(base, "vite.config.ts"), VIEWS_VITE_CONFIG)
    shutil.copy2(os.path.join(ERP_TEMPLATE_DIR, "dev.mjs"), base)
    _write(os.path.join(base, "index.html"), VIEWS_INDEX_HTML)
    _write(os.path.join(base, "postcss.config.js"), VIEWS_POSTCSS_CONFIG)
    _write(os.path.join(base, "tailwind.config.ts"), VIEWS_TAILWIND_CONFIG)
    _write(os.path.join(base, "tsconfig.json"), VIEWS_TSCONFIG)

    component = _to_component_name(name)
    _write(os.path.join(views, "index.tsx"), VIEWS_INDEX_TSX.format(name=name, component=component))
    _write(os.path.join(views, "app.tsx"), VIEWS_APP_TSX.format(name=name, component=component))
    _write(os.path.join(views, "response.tsx"), VIEWS_RESPONSE_TSX.format(name=name, component=component))
    _write(os.path.join(views, "tailwind.css"), VIEWS_TAILWIND_CSS)


def _scaffold_model(name: str) -> None:
    class_name = _to_class_name(name)
    table_name = name.lower().replace(" ", "_")
    _ensure_package("models", MODELS_INIT)
    path = os.path.join(os.getcwd(), "models", f"{table_name}.py")
    if _exists_guard(path):
        return
    _write(path, MODEL_TEMPLATE.format(class_name=class_name, table_name=table_name))
    print(f"Created model: models/{table_name}.py ({class_name})")


def _scaffold_service(name: str) -> None:
    class_name = _to_class_name(name)
    slug = name.lower().replace(" ", "_")
    _ensure_package("services", SERVICES_INIT)
    path = os.path.join(os.getcwd(), "services", f"{slug}_service.py")
    if _exists_guard(path):
        return
    _write(path, SERVICE_TEMPLATE.format(class_name=class_name, name=name))
    print(f"Created service: services/{slug}_service.py ({class_name}Service)")


def _scaffold_controller(name: str) -> None:
    slug = name.lower().replace(" ", "_")
    _ensure_package("controllers", CONTROLLERS_INIT)
    path = os.path.join(os.getcwd(), "controllers", f"{slug}.py")
    if _exists_guard(path):
        return
    _write(path, CONTROLLER_TEMPLATE.format(name=slug, bp_var=f"{slug}_bp"))
    print(f"Created controller: controllers/{slug}.py (Blueprint: {slug})")


def _ensure_package(dir_name: str, init_content: str = "") -> None:
    """Create <cwd>/<dir_name>/ as a package on first use; an existing folder only gets a missing __init__.py."""
    path = os.path.join(os.getcwd(), dir_name)
    is_new = not os.path.isdir(path)
    os.makedirs(path, exist_ok=True)
    init_path = os.path.join(path, "__init__.py")
    if not os.path.exists(init_path):
        _write(init_path, init_content)
    if is_new:
        print(f"Created {dir_name}/ package")


def _exists_guard(path: str) -> bool:
    """True (with a warning) when *path* exists, so scaffolding never overwrites the developer's file."""
    if not os.path.exists(path):
        return False
    print(f"Skipped: {os.path.relpath(path, os.getcwd())} already exists.", file=sys.stderr)
    return True


def _validate_schema(schema: dict) -> List[str]:
    """Check a schema with the backend's rules. Returns the errors; empty means valid."""
    tables = schema.get("tables", [])
    if not tables:
        return ["Schema must declare at least one table"]

    errors = []
    seen_tables = set()
    for table in tables:
        name = table.get("name", "")
        if not name:
            errors.append("Table name is required")
            continue
        if name in _RESERVED_TABLE_NAMES:
            errors.append(f"Table name '{name}' is reserved")
        if not name.startswith("ext_"):
            errors.append(f"Table name '{name}' must start with 'ext_' prefix")
        if len(name) > _MAX_TABLE_NAME_LENGTH:
            errors.append(f"Table name '{name}' exceeds {_MAX_TABLE_NAME_LENGTH} characters")
        if name in seen_tables:
            errors.append(f"Duplicate table name: '{name}'")
        seen_tables.add(name)

        columns = table.get("columns", [])
        if not columns:
            errors.append(f"Table '{name}' must have at least one column")
            continue
        if len(columns) > _MAX_COLUMNS_PER_TABLE:
            errors.append(f"Table '{name}' exceeds {_MAX_COLUMNS_PER_TABLE} column limit")

        seen_columns = set()
        for column in columns:
            column_name = column.get("name", "")
            column_type = column.get("type", "")
            if not column_name:
                errors.append(f"Table '{name}': column name is required")
            if column_name in seen_columns:
                errors.append(f"Table '{name}': duplicate column '{column_name}'")
            seen_columns.add(column_name)
            if column_type not in _ALLOWED_COLUMN_TYPES:
                errors.append(
                    f"Table '{name}', column '{column_name}': type '{column_type}' not allowed. "
                    f"Use: {', '.join(sorted(_ALLOWED_COLUMN_TYPES))}"
                )
        if not any(column.get("primary_key") for column in columns):
            errors.append(f"Table '{name}' must have at least one primary key column")

    return errors


def _discover_local_models():
    """ExtModel subclasses from the project's models/ package."""
    cwd = os.getcwd()
    for path in (os.path.dirname(cwd), cwd):
        if path not in sys.path:
            sys.path.insert(0, path)
    return discover_models(f"{os.path.basename(cwd)}.models") or discover_models("models")


def _build_combined_schema(models) -> dict:
    return {"tables": [table for model in models for table in model.to_schema()["tables"]]}


def _require_models():
    models = _discover_local_models()
    if not models:
        print("No models found in models/ directory.")
        print("Make sure you're running this from your extension project root.")
        sys.exit(1)
    return models


def _print_errors(header: str, errors: List[str]) -> None:
    print(header)
    for error in errors:
        print(f"  - {error}")


def cmd_db(args):
    """Run a db subcommand."""
    commands = {"validate": _cmd_db_validate, "schema": _cmd_db_schema, "push": lambda: _cmd_db_push(args)}
    commands[args.db_command]()


def _cmd_db_validate() -> None:
    models = _require_models()
    schema = _build_combined_schema(models)
    errors = _validate_schema(schema)

    print(f"Found {len(models)} model(s): {', '.join(m.__name__ for m in models)}")
    print()
    for table in schema["tables"]:
        print(f"  {table['name']}")
        for column in table["columns"]:
            flags = []
            if column.get("primary_key"):
                flags.append("PK")
            if column.get("nullable") is False:
                flags.append("NOT NULL")
            if column.get("max_length"):
                flags.append(f"max={column['max_length']}")
            flag_str = f"  [{', '.join(flags)}]" if flags else ""
            print(f"    {column['name']:30s} {column['type']:10s}{flag_str}")
        print()

    if errors:
        _print_errors(f"FAIL  {len(errors)} validation error(s):", errors)
        sys.exit(1)
    print("OK  All schemas valid.")


def _cmd_db_schema() -> None:
    print(json.dumps(_build_combined_schema(_require_models()), indent=2))


def _cmd_db_push(args) -> None:
    _load_env()
    config = _load_project_config()
    install_id = args.install_id or os.environ.get("ASKDIANA_INSTALL_ID", "")
    version = args.version or "1.0.0"
    api_key = os.environ.get("ASKDIANA_API_KEY", "")
    base_url, verify_ssl, _source = _resolve_platform(config, args.instance)

    if not api_key:
        _fail("ASKDIANA_API_KEY environment variable is required.")
    if not install_id:
        _fail("--install-id is required (or set ASKDIANA_INSTALL_ID).")

    models = _require_models()
    schema = _build_combined_schema(models)
    errors = _validate_schema(schema)
    if errors:
        _print_errors(f"FAIL  Local validation failed with {len(errors)} error(s):", errors)
        sys.exit(1)

    print(f"Pushing {len(models)} model(s) to {base_url} ...")
    client = AskDianaClient(api_key=api_key, base_url=base_url, verify_ssl=verify_ssl)

    try:
        registered = client.register_schema(install_id, version, schema)
    except (requests.RequestException, RuntimeError) as exc:
        print(f"  FAIL register: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"  Registered: {registered.get('message', 'ok')}")

    for table in schema["tables"]:
        table_name = table["name"]
        try:
            applied = client.apply_schema(install_id, table_name)
        except (requests.RequestException, RuntimeError) as exc:
            print(f"  FAIL apply {table_name}: {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"  Applied: {table_name} -- {applied.get('message', 'ok')}")

    print("OK  All schemas pushed and applied.")


def _check_project_files(project_dir: str) -> None:
    missing = [name for name in _REQUIRED_PROJECT_FILES if not os.path.exists(os.path.join(project_dir, name))]
    if missing:
        print(f"Error: missing required files: {', '.join(missing)}", file=sys.stderr)
        print("Make sure you're running this from your extension project root.")
        sys.exit(1)


def _check_contract(manifest: dict) -> None:
    contract = manifest.get("contract")
    if contract is None:
        print('Warning: manifest.json has no "contract"; assuming "1". Add "contract": "1".', file=sys.stderr)
        return
    if str(contract) not in SUPPORTED_CONTRACTS:
        _fail(f'manifest.json contract "{contract}" is not supported by this SDK ({", ".join(SUPPORTED_CONTRACTS)}).')


def _zip_project(project_dir: str, output: str) -> int:
    """Zip the project, leaving out secrets, caches and the archive itself. Returns the file count."""
    output_path = os.path.abspath(output)
    count = 0
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(project_dir):
            dirs[:] = [d for d in dirs if d not in _PACKAGE_EXCLUDES]
            for name in files:
                if name in _PACKAGE_EXCLUDES or name.startswith(".env") or name.endswith((".pyc", ".pyo")):
                    continue
                path = os.path.join(root, name)
                if os.path.abspath(path) == output_path:
                    continue
                zf.write(path, os.path.relpath(path, project_dir))
                count += 1
    return count


def cmd_package(args):
    """Create a deployable zip package from the current extension project."""
    cwd = os.getcwd()
    _check_project_files(cwd)
    manifest = _read_manifest(cwd)
    _check_contract(manifest)
    slug = manifest.get("slug", os.path.basename(cwd))
    version = manifest.get("version", "1.0.0")
    output = args.output or f"extension-{slug}-{version}.zip"

    count = _zip_project(cwd, output)

    print(f"Package created: {output}")
    print(f"  Files: {count}")
    print(f"  Size: {os.path.getsize(output) / 1024:.1f} KB")
    print(f"  Slug: {slug}")
    print(f"  Version: {version}")


def cmd_deploy(args):
    """Package the project and upload it for platform-hosted deployment.

    Needs ASKDIANA_API_KEY in .env; the extension is identified by the slug and version in manifest.json.
    """
    _load_env()
    config = _load_project_config()
    api_key = os.environ.get("ASKDIANA_API_KEY", "")
    base_url, verify_ssl, source = _resolve_platform(config, args.instance)
    if os.environ.get("ASKDIANA_UPLOAD_URL"):
        base_url, source = os.environ["ASKDIANA_UPLOAD_URL"].rstrip("/"), "ASKDIANA_UPLOAD_URL"
    print(f"AskDiana: {base_url}  ({source})")

    if not api_key:
        _fail("ASKDIANA_API_KEY is required in .env")

    cwd = os.getcwd()
    _check_project_files(cwd)
    manifest = _read_manifest(cwd)
    _check_contract(manifest)
    slug = manifest.get("slug", os.path.basename(cwd))
    version = manifest.get("version", "1.0.0")
    package_name = f"extension-{slug}-{version}.zip"

    print(f"Packaging {slug} v{version}...")
    _zip_project(cwd, package_name)

    print(f"Uploading to {base_url}...")
    try:
        with open(package_name, "rb") as f:
            response = requests.post(
                f"{base_url}/api/marketplace/deploy",
                headers={"X-API-Key": api_key},
                files={"file": (package_name, f, "application/zip")},
                timeout=120,
                verify=verify_ssl,
            )
    except requests.RequestException as e:
        _fail(f"upload failed: {e}")
    finally:
        with contextlib.suppress(OSError):
            os.remove(package_name)

    if response.status_code != 200:
        print(f"Upload failed ({response.status_code}):", file=sys.stderr)
        print(f"  {_json_body(response).get('message', response.text)}", file=sys.stderr)
        sys.exit(1)

    status = _json_body(response).get("version", {}).get("status", "unknown")
    print("Upload successful!")
    print("  Deployment type: platform_hosted")
    print(f"  Status: {status}")
    print()
    print("Next steps:")
    print("  1. An admin will review your code for security")
    print("  2. Set your environment variables in the Developer Portal")
    print("  3. Once approved, press Start on the version to run it")
    print("  4. When it is running, your extension shows in the marketplace")


def cmd_instance(args):
    gcfg = _load_global_config()
    instances = _all_instances(gcfg)
    action = args.instance_command

    if action == "list":
        for name in sorted(instances):
            inst = instances[name]
            mark = "*" if name == gcfg["default"] else " "
            note = "  (TLS not verified)" if inst.get("verify_ssl") is False else ""
            print(f" {mark} {name:<12} {inst['url']}{note}")
        return

    if action == "add":
        url = args.url.rstrip("/")
        if not url.startswith(("https://", "http://")):
            _fail("URL must start with https:// (or http:// for local)")
        entry = {"url": url}
        if args.insecure:
            entry["verify_ssl"] = False
        gcfg["instances"][args.name] = entry
        _save_global_config(gcfg)
        print(f"Added '{args.name}' -> {url}. Use it with: askdiana instance use {args.name}")
        return

    if action == "use":
        if args.name not in instances:
            _fail(f"unknown instance '{args.name}'. See: askdiana instance list")
        gcfg["default"] = args.name
        _save_global_config(gcfg)
        print(f"Default instance: {args.name} ({instances[args.name]['url']})")
        return

    if action == "remove":
        if args.name in _BUILTIN_INSTANCES:
            _fail(f"'{args.name}' is built in and can't be removed.")
        if gcfg["instances"].pop(args.name, None) is None:
            _fail(f"unknown instance '{args.name}'.")
        if gcfg["default"] == args.name:
            gcfg["default"] = "saas"
        _save_global_config(gcfg)
        print(f"Removed '{args.name}'.")
        return

    if action == "check":
        _load_env()
        url, verify_ssl, source = _resolve_platform(_load_project_config(), args.name)
        print(f"AskDiana: {url}  ({source})")
        api_key = os.environ.get("ASKDIANA_API_KEY", "")
        if not api_key:
            print("No ASKDIANA_API_KEY in .env here, so only the URL was checked.")
            return
        try:
            r = requests.get(f"{url}/api/ext/whoami", headers={"X-API-Key": api_key}, timeout=15, verify=verify_ssl)
        except requests.RequestException as e:
            _fail(f"could not reach {url}: {e}")
        if r.status_code == 404:
            _fail(f"{url} answered, but its AskDiana is older than this SDK and can't check instances yet.")
        if r.status_code in (401, 403):
            _fail(f"{url} doesn't accept this ASKDIANA_API_KEY. Use the key from this instance's developer portal.")
        if r.status_code != 200:
            _fail(f"{r.status_code} from {url}: {r.text[:200]}")
        data = _json_body(r)
        ext = data.get("extension") or {}
        dev = data.get("developer") or {}
        print(f"  Extension: {ext.get('name', '-')} ({ext.get('slug', '-')})")
        print(f"  Developer: {dev.get('email', '-')}")
        print(f"  Workspace: {data.get('workspace') or '-'}")
        return


def _figma_client(refresh: bool = False) -> "figma.FigmaClient":
    token = figma.load_token()
    if not token:
        _fail("no Figma token. Run: askdiana figma login (or set FIGMA_TOKEN)")
    return figma.FigmaClient(token, cache_dir=os.path.join(_GLOBAL_DIR, "figma-cache"), refresh=refresh)


def _ask_figma_screens(rows: List[Tuple[str, str, str]]) -> List[str]:
    if not sys.stdin.isatty():
        return []
    print("Screens in this file:")
    for i, (page, fid, name) in enumerate(rows, 1):
        print(f"  {i:>3}. {name}  ({page}, {fid})")
    answer = input("Which ones? Numbers separated by commas, or 'all': ").strip().lower()
    if answer == "all":
        return [fid for _page, fid, _name in rows]
    picked = []
    for part in answer.split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= len(rows):
            picked.append(rows[int(part) - 1][1])
    return picked


def _print_figma_report(report, link: str) -> None:
    print()
    for s in report.screens:
        if s.written:
            with open(os.path.join(os.getcwd(), *s.written.split("/")), encoding="utf-8") as f:
                todos = f.read().count("TODO")
            print(f"  ok      {s.name} -> {s.written} ({todos} TODO{'s' if todos != 1 else ''})")
        else:
            print(f"  failed  {s.name}: {s.error}")
        for w in s.warnings:
            print(f"          note: {w}")
    for edited, side in report.kept:
        print(f"  kept    {edited}: you changed it, so the new version is in {side}")
    for path, errors in report.type_errors.items():
        print(f"  check   {path} still has {len(errors)} TypeScript error(s), e.g. {errors[0]}")
    if report.unchecked:
        print("  check   skipped: TypeScript isn't installed here. Run npm install, then npm run build.")
    if report.stopped:
        print(f"\nStopped early: {report.stopped}")
    failed = [s for s in report.screens if not s.written]
    if failed:
        # Names are easier to read; ids when a name would break the comma list or the quotes.
        wanted = [s.node_id if any(c in s.name for c in ',"') else s.name for s in failed]
        print("\nTo try only the failed screens again:")
        print(f'  askdiana figma import "{link}" --screens "{",".join(wanted)}"')
    if report.app_hint:
        print(f"\nviews/app.tsx was already changed, so add the screens yourself:\n  {report.app_hint}")
    if any(s.written for s in report.screens):
        print("\nNext: npm run build, then askdiana dev. Connect the real data where the code says TODO.")


def cmd_figma(args):
    action = args.figma_command
    try:
        if action == "login":
            token = (args.token or getpass.getpass("Figma personal access token (Figma > Settings > Security): ")).strip()
            if not token:
                _fail("no token given.")
            me = figma.FigmaClient(token).me()
            figma.save_token(token)
            print(f"Signed in to Figma as {me.get('handle', 'you')}. The token is saved on this computer only.")
            return
        if action == "logout":
            figma.save_token(None)
            print("Figma token removed from this computer.")
            return
        if action == "list":
            name, rows = figma.list_frames(_figma_client(args.refresh), args.link)
            print(f"{name}:")
            page = None
            for p, fid, frame in rows:
                if p != page:
                    print(f"  {p}")
                    page = p
                print(f"    {fid:<12} {frame}")
            return
        cmd_figma_import(args)
    except (figma.FigmaError, figma.AIError) as e:
        _fail(str(e))


def cmd_figma_import(args):
    _load_env()
    root = os.getcwd()
    if not os.path.exists(os.path.join(root, "manifest.json")):
        _fail("run this in an extension folder (no manifest.json here).")
    if not (os.path.isdir(os.path.join(root, "views")) and os.path.exists(os.path.join(root, "package.json"))):
        _fail("this extension has no React views. Create one with: askdiana init <name> --ui react")

    ai = figma.own_ai(args.ai_key, args.ai_provider, args.ai_model,
                      os.environ.get("ANTHROPIC_API_KEY"), os.environ.get("OPENAI_API_KEY"), args.ai_url)

    wanted = [s for s in (args.screens or "").split(",") if s.strip()] or None
    report = figma.run_import(root, _figma_client(args.refresh), ai, args.link, wanted=wanted,
                              choose=_ask_figma_screens, force=args.force, redo=args.redo,
                              check=not args.no_check, status=figma.Status)
    _print_figma_report(report, args.link)
    if not any(s.written for s in report.screens):
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(prog="askdiana", description="Ask DIANA Extension SDK CLI")
    sub = parser.add_subparsers(dest="command")

    init_p = sub.add_parser("init", help="Create a new extension project")
    init_p.add_argument("name", help="Extension name (used as directory name)")
    init_p.add_argument(
        "--ui",
        choices=["schema", "react"],
        default=None,
        help=(
            "How the extension's settings/app UI is built: "
            "'schema' = host renders a form from manifest.json (no frontend code), "
            "'react' = bring your own UI with askdiana-ui + a bundled views/ folder (needs Node). "
            "Omit to be prompted interactively."
        ),
    )
    init_p.add_argument(
        "--erp",
        action="store_true",
        help="Start an ERP / accounting connector on the askdiana.erp kit (pack, demo data, tests, dashboard views).",
    )
    init_p.add_argument("--color", help="Brand colour for charts with --erp, e.g. #13B5EA")

    dev_p = sub.add_parser("dev", help="Register with platform and start local dev server")
    dev_p.add_argument("--port", type=int, default=None, help="Port to run on (default: $PORT from .env, else 5000)")
    dev_p.add_argument("--instance", help="AskDiana instance name (see: askdiana instance list)")

    scaffold_p = sub.add_parser("scaffold", help="Generate a model, service, or controller")
    scaffold_p.add_argument("kind", choices=["model", "service", "controller"])
    scaffold_p.add_argument("name", help="Name for the generated file/class")

    db_p = sub.add_parser("db", help="Validate, inspect, or push model schemas")
    db_p.add_argument(
        "db_command",
        choices=["validate", "schema", "push"],
        help="validate: check locally | schema: print JSON | push: register+apply via API",
    )
    db_p.add_argument("--install-id", help="Install UUID (or set ASKDIANA_INSTALL_ID)")
    db_p.add_argument("--version", default="1.0.0", help="Extension version (default: 1.0.0)")
    db_p.add_argument("--instance", help="AskDiana instance name (see: askdiana instance list)")

    pkg_p = sub.add_parser("package", help="Create a deployable zip package")
    pkg_p.add_argument("-o", "--output", help="Output filename (default: extension-<slug>-<version>.zip)")

    deploy_p = sub.add_parser("deploy", help="Package and upload for platform-hosted deployment")
    deploy_p.add_argument("--instance", help="AskDiana instance name (see: askdiana instance list)")

    inst_p = sub.add_parser("instance", help="Choose which AskDiana (SaaS, on-prem, local) the CLI talks to")
    inst_sub = inst_p.add_subparsers(dest="instance_command")
    inst_sub.required = True
    inst_sub.add_parser("list", help="List instances (* = default)")
    add_p = inst_sub.add_parser("add", help="Add an instance")
    add_p.add_argument("name")
    add_p.add_argument("url")
    add_p.add_argument("--insecure", action="store_true", help="Skip TLS verification (self-signed test servers)")
    use_p = inst_sub.add_parser("use", help="Make an instance the default")
    use_p.add_argument("name")
    rm_p = inst_sub.add_parser("remove", help="Remove an instance")
    rm_p.add_argument("name")
    chk_p = inst_sub.add_parser("check", help="Show which instance, extension and workspace this folder uses")
    chk_p.add_argument("name", nargs="?", default=None)

    fig_p = sub.add_parser("figma", help="Import screens from a Figma design into the extension's React views")
    fig_sub = fig_p.add_subparsers(dest="figma_command")
    fig_sub.required = True
    login_p = fig_sub.add_parser("login", help="Save your Figma personal access token on this computer")
    login_p.add_argument("--token", help="The token (asked for if left out)")
    fig_sub.add_parser("logout", help="Remove the saved Figma token")
    list_p = fig_sub.add_parser("list", help="List the screens (frames) of a Figma file")
    list_p.add_argument("link", help="Figma link or file key")
    list_p.add_argument("--refresh", action="store_true", help="Ask Figma again instead of using the last hour's copy")
    imp_p = fig_sub.add_parser("import", help="Write React views from Figma screens")
    imp_p.add_argument("link", help="Figma link: one screen (Copy link to selection), a page, or the whole file")
    imp_p.add_argument("--screens", help="Screens by name or id, comma separated (see: askdiana figma list)")
    imp_p.add_argument("--ai-key", help="Your AI key (default: ANTHROPIC_API_KEY or OPENAI_API_KEY from .env)")
    imp_p.add_argument("--ai-provider", choices=["anthropic", "openai"], help="Which AI your key is for")
    imp_p.add_argument("--ai-model", help="Model (default: claude-sonnet-5-5 or gpt-5)")
    imp_p.add_argument("--ai-url", help="An OpenAI-compatible service instead, e.g. http://localhost:11434/v1")
    imp_p.add_argument("--force", action="store_true", help="Replace files even if you changed them")
    imp_p.add_argument("--redo", action="store_true", help="Write screens again even if their design hasn't changed")
    imp_p.add_argument("--no-check", action="store_true", help="Skip the TypeScript check")
    imp_p.add_argument("--refresh", action="store_true", help="Ask Figma again instead of using the last hour's copy")

    args = parser.parse_args()
    commands = {
        "init": cmd_init,
        "dev": cmd_dev,
        "scaffold": cmd_scaffold,
        "db": cmd_db,
        "package": cmd_package,
        "deploy": cmd_deploy,
        "instance": cmd_instance,
        "figma": cmd_figma,
    }
    command = commands.get(args.command)
    if command is None:
        parser.print_help()
        return
    try:
        command(args)
    except KeyboardInterrupt:  # Ctrl+C: stop quietly, without a traceback
        print("\nCancelled.", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
