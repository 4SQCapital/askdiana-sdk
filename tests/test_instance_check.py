from types import SimpleNamespace
from unittest import mock

import pytest

from askdiana import cli

URL = "http://localhost:8080"


def _response(status, body=None, text=""):
    return SimpleNamespace(status_code=status, text=text, json=lambda: body or {})


def _check(monkeypatch, capsys, response):
    monkeypatch.setenv("ASKDIANA_API_KEY", "askd_test")
    monkeypatch.setattr(cli, "_load_env", lambda: None)
    monkeypatch.setattr(cli, "_load_global_config", lambda: {"default": "saas", "instances": {}})
    monkeypatch.setattr(cli, "_load_project_config", lambda: {})
    monkeypatch.setattr(cli, "_resolve_platform", lambda config, name=None: (URL, True, "test"))
    args = SimpleNamespace(instance_command="check", name=None)
    with mock.patch.object(cli.requests, "get", return_value=response):
        try:
            cli.cmd_instance(args)
            code = 0
        except SystemExit as e:
            code = e.code
    out = capsys.readouterr()
    return code, out.out + out.err


def test_check_prints_the_extension_developer_and_workspace(monkeypatch, capsys):
    body = {"extension": {"name": "Ext", "slug": "ext"}, "developer": {"email": "a@b.c"}, "workspace": "Bank"}
    code, out = _check(monkeypatch, capsys, _response(200, body))
    assert code == 0
    assert "Extension: Ext (ext)" in out and "Developer: a@b.c" in out and "Workspace: Bank" in out


def test_an_older_server_gets_a_plain_message_not_its_404_page(monkeypatch, capsys):
    code, out = _check(monkeypatch, capsys, _response(404, text="<!doctype html><title>404 Not Found</title>"))
    assert code == 1
    assert "older than this SDK" in out and "<!doctype" not in out


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_from_another_instance_says_so(monkeypatch, capsys, status):
    code, out = _check(monkeypatch, capsys, _response(status, text='{"error": "invalid key"}'))
    assert code == 1 and "doesn't accept this ASKDIANA_API_KEY" in out


def test_other_errors_still_show_the_status_and_body(monkeypatch, capsys):
    code, out = _check(monkeypatch, capsys, _response(500, text="boom"))
    assert code == 1 and "500 from http://localhost:8080: boom" in out
