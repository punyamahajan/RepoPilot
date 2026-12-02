"""Alert delivery channels against a real local HTTP receiver."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

import pytest

from codeimpact.notify import MAX_ATTEMPTS, WebhookChannel, channel_status, dispatch_pending
from codeimpact.operations import OperationalStore


class Receiver:
    def __init__(self, status=200):
        self.status = status
        self.requests = []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append({"headers": dict(self.headers), "body": body})
                self.send_response(receiver.status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def receiver(monkeypatch):
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")
    server = Receiver()
    yield server
    server.close()


def alert(store, severity="high", title="Disk nearly full"):
    return store.create_alert(severity=severity, category="resources", title=title, message="92% used", source="test")


def test_json_webhook_delivers_once_and_is_recorded(tmp_path, receiver):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    alert(store)
    channel = WebhookChannel(receiver.url, style="json", token="secret-token")
    assert dispatch_pending(store, [channel])[channel.name]["delivered"] == 1
    assert dispatch_pending(store, [channel])[channel.name]["delivered"] == 0  # never re-sent
    assert len(receiver.requests) == 1
    payload = json.loads(receiver.requests[0]["body"])
    assert payload["title"] == "Disk nearly full" and payload["severity"] == "high"
    assert receiver.requests[0]["headers"]["Authorization"] == "Bearer secret-token"
    assert store.delivery_summary() == {"webhook:json": {"delivered": 1}}


def test_ntfy_style_sends_phone_push_headers(tmp_path, receiver):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    alert(store, severity="critical", title="Backup failed")
    dispatch_pending(store, [WebhookChannel(receiver.url, style="ntfy")])
    request = receiver.requests[0]
    assert request["body"] == b"92% used"
    assert request["headers"]["Title"] == "CodeImpact: Backup failed" and request["headers"]["Priority"] == "5"


def test_failures_retry_then_stop_and_are_never_reported_delivered(tmp_path, receiver):
    receiver.status = 503
    store = OperationalStore(tmp_path / "ops.sqlite3")
    alert(store)
    channel = WebhookChannel(receiver.url)
    for _ in range(MAX_ATTEMPTS + 2):
        dispatch_pending(store, [channel])
    assert len(receiver.requests) == MAX_ATTEMPTS
    assert store.delivery_summary() == {"webhook:json": {"failed": 1}}


def test_severity_filter_skips_low_priority(tmp_path, receiver):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    alert(store, severity="low", title="minor")
    counts = dispatch_pending(store, [WebhookChannel(receiver.url, min_severity="high")])
    assert counts["webhook:json"]["skipped"] == 1 and receiver.requests == []


@pytest.mark.parametrize("url", ["http://alerts.example.com/hook", "https://user:pw@alerts.example.com/hook", "ftp://x"])
def test_unsafe_webhook_urls_are_rejected(url):
    with pytest.raises(ValueError):
        WebhookChannel(url)


def test_status_never_claims_web_push(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEIMPACT_ALERT_WEBHOOK_URL", raising=False)
    status = channel_status(OperationalStore(tmp_path / "ops.sqlite3"))
    assert status["web_push"]["implemented"] is False and status["webhook"]["configured"] is False
    monkeypatch.setenv("CODEIMPACT_ALERT_WEBHOOK_URL", "http://insecure.example/hook")
    bad = channel_status(OperationalStore(tmp_path / "ops2.sqlite3"))
    assert bad["webhook"]["configured"] is False and "https" in bad["webhook"]["error"]
