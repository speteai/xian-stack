"""The payout watcher against a pretended node and Alertmanager on loopback."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

SCRIPT = Path(__file__).parents[1] / "monitoring/alertmanager/payout_alert.py"
ALICE = "a" * 64


def payout(status, **changes):
    return {
        "amount": {"__fixed__": "2500000.5"},
        "contract_name": "currency",
        "payable_at": "2027-01-03 12:07:54.808522",
        "status": status,
        "to": ALICE,
        **changes,
    }


class Server:
    def __init__(self):
        self.payouts = {"1": payout("paid"), "2": payout("waiting"), "3": payout("cancelled")}
        self.page = 2
        self.code = 0
        self.alerts = []
        self.accepts = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/status":
                    return self.answer(200, {"result": {"node_info": {"network": "xian-test"}}})
                path = json.loads(parse_qs(url.query)["path"][0])
                value = json.dumps(outer.read(path)).encode()
                response = {
                    "code": outer.code,
                    "log": "busy",
                    "value": base64.b64encode(value).decode(),
                }
                return self.answer(200, {"result": {"response": response}})

            def do_POST(self):
                assert self.path == "/api/v2/alerts"
                assert self.headers["Content-Type"] == "application/json"
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.alerts.append(json.loads(body))
                return self.answer(outer.accepts, {})

            def log_message(self, *_args):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def read(self, path):
        if path.startswith("/get/"):
            return self.payouts[path.removeprefix("/get/dao.payouts:")]
        names = sorted(self.payouts)
        prefix, options = path.split(":/")
        assert prefix == "/keys/dao.payouts"
        after = dict(option.split("=") for option in options.split("/")).get("after")
        rest = names[names.index(after) + 1 :] if after else names
        page = rest[: self.page]
        more = len(rest) > len(page)
        return {"items": page, "has_more": more, "next_after": page[-1] if more else None}


@pytest.fixture
def server():
    server = Server()
    thread = threading.Thread(target=server.http.serve_forever, daemon=True)
    thread.start()
    yield server
    server.http.shutdown()
    server.http.server_close()
    thread.join()


def watch(server, *options):
    command = [sys.executable, SCRIPT, "--rpc-url", server.url, *options]
    return subprocess.run(command, capture_output=True, text=True, timeout=20)


def test_a_waiting_payout_becomes_an_alert_with_everything_needed_to_judge_it(server):
    done = watch(server, "--alertmanager-url", server.url)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    [[alert]] = server.alerts
    assert alert["labels"] == {
        "alertname": "XianTreasuryPayoutWaiting",
        "severity": "warning",
        "profile": "shared_network",
        "chain": "xian-test",
        "proposal_id": "2",
    }
    text = alert["annotations"]["description"]
    for part in (
        "2500000.5 currency",
        ALICE,
        "not before 2027-01-03 12:07:54 UTC",
        "cancel_payout(2)",
    ):
        assert part in text
    # Without a start, Alertmanager dates the alert to its end, an hour ahead.
    assert datetime.fromisoformat(alert["startsAt"]) <= datetime.now(UTC)
    # It outlives a missed run, and ends by itself once the payout no longer waits.
    left = datetime.fromisoformat(alert["endsAt"]) - datetime.now(UTC)
    assert timedelta(minutes=50) < left <= timedelta(hours=1)


def test_every_page_of_payouts_is_read(server):
    server.payouts = {str(number): payout("waiting", amount=number) for number in range(1, 6)}
    watch(server, "--alertmanager-url", server.url)
    assert [alert["labels"]["proposal_id"] for alert in server.alerts[0]] == list("12345")


def test_without_an_alertmanager_it_prints_what_cron_can_mail(server):
    done = watch(server)
    assert done.returncode == 0
    assert "2500000.5 currency" in done.stdout and ALICE in done.stdout
    assert server.alerts == []


@pytest.mark.parametrize("payouts", [{}, {"1": payout("paid"), "2": payout("cancelled")}])
def test_it_is_silent_when_nothing_waits(server, payouts):
    server.payouts = payouts
    done = watch(server, "--alertmanager-url", server.url)
    assert (done.returncode, done.stdout, done.stderr, server.alerts) == (0, "", "", [])


@pytest.mark.parametrize("break_it", ["node refuses", "alertmanager refuses", "unknown record"])
def test_a_check_that_failed_never_looks_like_no_payout(server, break_it):
    if break_it == "node refuses":
        server.code = 1
    elif break_it == "alertmanager refuses":
        server.accepts = 503
    else:
        server.payouts = {"2": None}
    done = watch(server, "--alertmanager-url", server.url)
    assert done.returncode != 0
    assert done.stderr
