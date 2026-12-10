from askdiana import AskDianaClient


class _Response:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"success": True, "current": "ps1", "personas": [{"id": "ps1", "name": "Comms", "current": True}]}


def test_list_personas_gets_the_users_personas():
    sent = []
    client = AskDianaClient(api_key="askd_test", base_url="https://ask.example/")
    client._session.request = lambda method, url, **kwargs: sent.append((method, url, kwargs)) or _Response()

    result = client.list_personas("inst-1")

    assert result["current"] == "ps1"
    method, url, kwargs = sent[0]
    assert (method, url) == ("GET", "https://ask.example/api/ext/personas")
    assert kwargs["headers"] == {"X-Install-Id": "inst-1"}
