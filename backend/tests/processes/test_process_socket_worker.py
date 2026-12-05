"""WS /api/ws/processes with the real process hub and the fake server: the browser gets a live, labelled table whose
sshd is locked, its changes every 2 seconds, and the details of sshd."""

import json

import pytest
from auth_helpers import signed_in
from collector_helpers import pinned_server
from logs_helpers import receive_type
from socket_helpers import connect, serving
from test_process_hub import hub_running

from app.auth.sessions import COOKIE
from app.core.valkey import valkey_client
from app.main import create_app

PATH = "/api/ws/processes"
OWNER = "owner@example.com"


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


async def test_a_live_labelled_table_with_changes_and_the_details_of_sshd(
    api, clock, socket_base, client, logs_sessions, fake_server
):
    server = await pinned_server(fake_server, "psocket-live")
    async with hub_running(logs_sessions, client), signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(json.dumps({"type": "watch", "server_id": str(server.id)}))
            watching = await receive_type(ws, "watching", timeout=15)
            assert watching["server_id"] == str(server.id)
            assert watching["ctl"] == 2
            assert watching["memory_total"] > 0
            rows = watching["processes"]
            assert rows and all("label" in row for row in rows)
            sshds = [row for row in rows if row["name"] == "sshd"]
            assert sshds and all(row["protected"] in ("pid_1", "sshd") for row in sshds)
            sshd = min(sshds, key=lambda row: row["pid"])

            changes = await receive_type(ws, "changes", timeout=10)
            assert changes["time"] > watching["time"]

            await ws.send(json.dumps({"type": "details", "pid": sshd["pid"], "start": sshd["start"]}))
            details = await receive_type(ws, "details", timeout=15)
            assert (details["pid"], details["start"]) == (sshd["pid"], sshd["start"])
            assert {"address": "0.0.0.0", "port": 22} in details["ports"]
            assert details["files"] > 0
