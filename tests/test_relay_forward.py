from types import SimpleNamespace
from unittest import mock

from askdiana import cli


def test_relayed_requests_go_to_ipv4_loopback_not_localhost():
    response = SimpleNamespace(status_code=200, json=lambda: {"response": "ok"})
    with mock.patch.object(cli.requests, "request", return_value=response) as request:
        body, status = cli._forward_to_local(5001, "askd_x", {"path": "/api/chat", "body": {"message": "hi"}})
    assert (body, status) == ({"response": "ok"}, 200)
    assert request.call_args.kwargs["url"] == "http://127.0.0.1:5001/api/chat"
