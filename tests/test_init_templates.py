import json
from types import SimpleNamespace

import pytest

from askdiana import cli

# The platform's code review rejects any other type (ExtensionType / code_scanner_service).
PLATFORM_TYPES = {"connector", "erp", "processor", "ai_ml", "workflow", "visualization", "communication"}


@pytest.mark.parametrize("ui", ["schema", "react"])
def test_a_new_project_passes_the_platform_code_review(tmp_path, monkeypatch, ui):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_install_node_dependencies", lambda *a, **k: None)
    cli.cmd_init(SimpleNamespace(name="demo", ui=ui, erp=False, color=None))

    manifest = json.loads((tmp_path / "demo" / "manifest.json").read_text(encoding="utf-8"))
    app_py = (tmp_path / "demo" / "app.py").read_text(encoding="utf-8")
    assert manifest["type"] in PLATFORM_TYPES
    assert "debug=True" not in app_py  # Bandit B201 (HIGH) fails the review
    assert 'os.environ.get("FLASK_DEBUG") == "1"' in app_py
