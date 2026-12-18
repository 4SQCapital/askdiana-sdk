import smtplib
from unittest import mock

import pytest

from askdiana import AskDianaClient, SmtpNotConfigured, SmtpSettings
from askdiana.notify_email import build_message, send_emails

SMTP_ENV = {"SMTP_HOST": "smtp.dev.test", "SMTP_USER": "bot@dev.test", "SMTP_PASSWORD": "pw"}
EMAIL = {
    "to": ["sam@x.test", "lee@x.test"],
    "subject": "Social Post Drafter: Waiting for your approval",
    "extension_name": "Social Post Drafter",
    "title": "Waiting for your approval",
    "message": "Launch <post>",
    "open_url": "https://acme.askdiana.ai/?open_extension=social-post-drafter",
}


class _Response:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class FakeSMTP:
    """Stands in for smtplib.SMTP; records what was sent."""

    instances = []
    refuse = set()

    def __init__(self, host, port, timeout=None, **kwargs):
        self.host, self.port, self.sent, self.calls = host, port, [], []
        FakeSMTP.instances.append(self)

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        if msg["To"] in self.refuse:
            raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no such user")})
        self.sent.append(msg)

    def quit(self):
        self.calls.append("quit")


@pytest.fixture(autouse=True)
def fake_smtp():
    FakeSMTP.instances, FakeSMTP.refuse = [], set()
    with mock.patch("smtplib.SMTP", FakeSMTP):
        yield


def client_replying(body):
    sent = []
    client = AskDianaClient(api_key="askd_test", base_url="https://ask.example")
    client._session.request = lambda method, url, **kwargs: sent.append((method, url, kwargs)) or _Response(body)
    return client, sent


def test_without_email_nothing_is_sent_and_no_smtp_is_needed():
    client, sent = client_replying({"success": True, "notified": 1, "unknown": []})
    with mock.patch.dict("os.environ", {}, clear=True):
        result = client.notify("inst-1", title="Hi", user_ids=["sam"])
    assert result == {"success": True, "notified": 1, "unknown": [], "emailed": 0}
    assert sent[0][2]["json"] == {"title": "Hi", "email": False, "user_ids": ["sam"]}
    assert FakeSMTP.instances == []


def test_email_without_smtp_settings_fails_before_anyone_is_notified():
    client, sent = client_replying({})
    with mock.patch.dict("os.environ", {}, clear=True), pytest.raises(SmtpNotConfigured):
        client.notify("inst-1", title="Hi", user_ids=["sam"], email=True)
    assert sent == []


def test_email_goes_through_the_developers_own_server():
    client, _ = client_replying({"success": True, "notified": 2, "unknown": [], "email": EMAIL})
    with mock.patch.dict("os.environ", SMTP_ENV, clear=True):
        result = client.notify("inst-1", title="Waiting for your approval", emails=["sam@x.test", "lee@x.test"],
                               email=True)
    assert result == {"success": True, "notified": 2, "unknown": [], "emailed": 2, "email_failed": []}
    server = FakeSMTP.instances[0]
    assert (server.host, server.port) == ("smtp.dev.test", 587)
    assert server.calls[:2] == ["starttls", ("login", "bot@dev.test", "pw")]
    msg = server.sent[0]
    assert msg["To"] == "sam@x.test"  # one email each: recipients don't see each other
    assert msg["From"] == "Social Post Drafter <bot@dev.test>"
    assert msg["Subject"] == "Social Post Drafter: Waiting for your approval"
    html = msg.get_body(("html",)).get_content()
    assert "Launch &lt;post&gt;" in html and EMAIL["open_url"] in html


def test_settings_passed_in_code_and_a_refused_address():
    client, _ = client_replying({"success": True, "notified": 2, "unknown": [], "email": EMAIL})
    smtp = SmtpSettings(host="mail.dev.test", user="u", password="p", from_address="hello@dev.test",
                        from_name="Acme Posts")
    FakeSMTP.refuse = {"lee@x.test"}
    result = client.notify("inst-1", title="t", user_ids=["sam", "lee"], email=True, smtp=smtp)
    assert (result["emailed"], result["email_failed"]) == (1, ["lee@x.test"])
    assert "550" in result["email_error"]
    assert FakeSMTP.instances[0].sent[0]["From"] == "Acme Posts <hello@dev.test>"


def test_a_server_that_cant_be_reached_doesnt_raise():
    def unreachable(*args, **kwargs):
        raise ConnectionRefusedError("refused")

    with mock.patch("smtplib.SMTP", unreachable):
        sent, failed, error = send_emails(SmtpSettings(host="h", user="u", password="p"), EMAIL)
    assert (sent, failed) == (0, EMAIL["to"])
    assert error.startswith("Can't connect")


def test_ssl_port_and_bad_settings():
    assert SmtpSettings(host="h", user="u", password="p", security="ssl").port == 465
    with pytest.raises(SmtpNotConfigured):
        SmtpSettings.from_env({**SMTP_ENV, "SMTP_PORT": "abc"})
    with pytest.raises(SmtpNotConfigured):
        SmtpSettings.from_env({**SMTP_ENV, "SMTP_SECURITY": "tls1"})


def test_the_subject_stays_on_one_line():
    msg = build_message(SmtpSettings(host="h", user="u@d.test", password="p"), "sam@x.test",
                        {**EMAIL, "subject": "A\r\nBcc: evil@x.test"})
    assert msg["Subject"] == "A Bcc: evil@x.test"
    assert msg["Bcc"] is None
