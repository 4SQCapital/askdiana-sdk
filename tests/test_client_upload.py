import pytest

from askdiana import AskDianaClient


class _Response:
    status_code = 202

    def raise_for_status(self):
        pass

    def json(self):
        return {"success": True, "upload_id": "u1", "project_id": "p1"}


def client_recording():
    sent = []
    client = AskDianaClient(api_key="askd_test", base_url="https://ask.example")
    client._session.post = lambda url, **kwargs: sent.append((url, kwargs)) or _Response()
    return client, sent


def test_upload_into_a_project():
    client, sent = client_recording()
    result = client.upload_document("inst-1", b"%PDF", "plan.pdf", project_id="p1")
    url, kwargs = sent[0]
    assert url == "https://ask.example/api/ext/documents/upload"
    assert kwargs["data"] == {"source_type": "extension", "project_id": "p1"}
    assert result["project_id"] == "p1"


def test_without_a_target_nothing_extra_is_sent():
    client, sent = client_recording()
    client.upload_document("inst-1", b"%PDF", "plan.pdf", team_id=None)
    assert sent[0][1]["data"] == {"source_type": "extension"}


def test_project_and_team_together_are_refused_before_sending():
    client, sent = client_recording()
    with pytest.raises(ValueError):
        client.upload_document("inst-1", b"%PDF", "plan.pdf", project_id="p1", team_id="d1")
    assert sent == []


def test_upload_status_is_read_for_the_install():
    calls = []

    class _Status(_Response):
        status_code = 200

        def json(self):
            return {"success": True, "upload_id": "u1", "stage": "embedding", "progress": 40, "done": False}

    client = AskDianaClient(api_key="askd_test", base_url="https://ask.example")
    client._session.request = lambda method, url, **kwargs: calls.append((method, url, kwargs)) or _Status()
    status = client.get_upload_status("inst-1", "u1")
    method, url, kwargs = calls[0]
    assert (method, url) == ("GET", "https://ask.example/api/ext/documents/uploads/u1")
    assert kwargs["headers"]["X-Install-Id"] == "inst-1"
    assert (status["stage"], status["progress"], status["done"]) == ("embedding", 40, False)
