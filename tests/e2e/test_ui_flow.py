"""End-to-end: real API server (uvicorn) + real HTTP + the Streamlit UI driven headlessly.
Needs `streamlit` installed (pip install -r ui/requirements.txt); skipped otherwise."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.e2e import mock_llm  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
APP = str(ROOT / "ui" / "app.py")
PASSWORD = "Passw0rd!demo"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def stack():
    tmp = tempfile.mkdtemp(prefix="securedesk-e2e-")
    llm_port, api_port = _free_port(), _free_port()
    llm = mock_llm.start(llm_port)
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{tmp}/e2e.db",
        "SECRET_KEY": "e2e-secret-key-that-is-at-least-32-chars-long",
        "UPLOAD_DIR": f"{tmp}/uploads",
        "QDRANT_URL": ":memory:",
        "EMBEDDING_PROVIDER": "hash",
        "MIN_RELEVANCE_SCORE": "0.2",
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
        "LLM_API_KEY": "e2e-key",
        "LLM_MODEL": "mock-model",
    }
    subprocess.run([sys.executable, "-m", "app.seed"], cwd=ROOT, env=env, check=True, capture_output=True)
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(api_port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{api_port}"
    for _ in range(60):
        try:
            if httpx.get(base + "/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        server.kill()
        pytest.fail("API server did not start")
    os.environ["API_URL"] = base
    sys.path.insert(0, str(ROOT / "ui"))
    yield base
    server.terminate()
    llm.shutdown()


def api_login(base, email, tenant="acme"):
    r = httpx.post(base + "/auth/login", json={"tenant": tenant, "email": email, "password": PASSWORD})
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def ui_login(email, tenant="acme") -> AppTest:
    at = AppTest.from_file(APP, default_timeout=90).run()
    assert not at.exception, at.exception
    at.text_input(key="login_tenant").set_value(tenant)
    at.text_input(key="login_email").set_value(email)
    at.text_input(key="login_password").set_value(PASSWORD)
    at.button(key="login_submit").click().run()
    assert not at.exception, at.exception
    return at


def goto(at: AppTest, page: str) -> AppTest:
    at.radio(key="nav").set_value(page).run()
    assert not at.exception, at.exception
    return at


def buttons(at, prefix):
    return [b for b in at.button if (b.key or "").startswith(prefix)]


def test_bad_login_shows_an_error(stack):
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.text_input(key="login_email").set_value("emp.eng@acme.com")
    at.text_input(key="login_password").set_value("wrong-password")
    at.button(key="login_submit").click().run()
    assert at.error and "Invalid" in at.error[0].value
    assert "token" not in at.session_state


def test_navigation_depends_on_role(stack):
    emp = ui_login("emp.eng@acme.com")
    assert list(emp.radio(key="nav").options) == ["Assistant", "Tickets", "Knowledge base"]
    admin = ui_login("admin@acme.com")
    assert list(admin.radio(key="nav").options) == [
        "Assistant", "Tickets", "Knowledge base", "Users & roles", "Audit log", "LLM usage"]


def test_employee_asks_a_question_and_sees_sources(stack):
    h = api_login(stack, "admin@acme.com")
    httpx.post(stack + "/documents", headers=h, data={"access_level": "tenant"}, files={"file": (
        "vpn-guide.txt", b"VPN troubleshooting: if the VPN client fails to connect, restart the VPN client "
                         b"and re-enter your credentials.")}).raise_for_status()
    at = ui_login("emp.eng@acme.com")
    at.chat_input[0].set_value("My VPN client fails to connect, how do I fix it?").run()
    assert not at.exception, at.exception
    assert any("Restart the VPN client" in m.value for m in at.markdown)
    assert any(e.label.startswith("Sources") for e in at.expander)


def test_chat_ticket_needs_a_click_to_confirm(stack):
    at = ui_login("emp.eng@acme.com")
    at.chat_input[0].set_value("Please open a ticket: my VPN drops every 10 minutes").run()
    assert not at.exception, at.exception
    confirm = buttons(at, "confirm-chat-")
    assert len(confirm) == 1 and not at.success          # proposed, nothing created yet
    assert httpx.get(stack + "/tickets", headers=api_login(stack, "emp.eng@acme.com")).json() == []

    confirm[0].click().run()
    assert not at.exception, at.exception
    assert any("created" in s.value for s in at.success)
    mine = httpx.get(stack + "/tickets", headers=api_login(stack, "emp.eng@acme.com")).json()
    assert len(mine) == 1 and mine[0]["priority"] == "high"
    assert not buttons(at, "confirm-chat-")               # the card is spent: no second confirm possible


def test_cancel_changes_nothing(stack):
    before = len(httpx.get(stack + "/tickets", headers=api_login(stack, "emp.sales@acme.com")).json())
    at = ui_login("emp.sales@acme.com")
    at.chat_input[0].set_value("open a ticket please").run()
    buttons(at, "cancel-chat-")[0].click().run()
    assert any("Cancelled" in i.value for i in at.info)
    assert len(httpx.get(stack + "/tickets", headers=api_login(stack, "emp.sales@acme.com")).json()) == before


def test_it_staff_changes_a_ticket_status_with_confirmation(stack):
    emp = api_login(stack, "emp.eng@acme.com")
    pa = httpx.post(stack + "/actions", headers=emp, json={"tool": "create_ticket", "arguments": {
        "title": "Monitor flickers", "description": "The external monitor flickers every few seconds."}}).json()
    ref = httpx.post(stack + f"/actions/{pa['id']}/confirm", headers=emp).json()["result"]["ticket_ref"]

    at = goto(ui_login("it@acme.com"), "Tickets")
    assert any(ref in str(df.value) for df in at.dataframe)  # IT sees the employee's ticket
    at.selectbox(key="status_ref").set_value(ref)
    at.selectbox(key="status_value").set_value("resolved")
    at.button(key="status_review").click().run()
    assert not at.exception, at.exception
    status_now = {t["ticket_ref"]: t["status"] for t in httpx.get(stack + "/tickets", headers=emp).json()}
    assert status_now[ref] == "open"                      # still unchanged before confirmation
    buttons(at, "confirm-status")[0].click().run()
    assert any("resolved" in s.value for s in at.success)
    status_now = {t["ticket_ref"]: t["status"] for t in httpx.get(stack + "/tickets", headers=emp).json()}
    assert status_now[ref] == "resolved"


def test_employee_cannot_change_status_even_by_calling_the_api_directly(stack):
    emp = api_login(stack, "emp.eng@acme.com")
    ref = httpx.get(stack + "/tickets", headers=emp).json()[0]["ticket_ref"]
    r = httpx.post(stack + "/actions", headers=emp, json={"tool": "update_ticket_status",
                                                          "arguments": {"ticket_ref": ref, "status": "closed"}})
    assert r.status_code == 403


def test_admin_sees_audit_log_and_export(stack):
    at = goto(ui_login("admin@acme.com"), "Audit log")
    assert at.dataframe and len(at.dataframe[0].value) > 5
    assert at.get("download_button")                      # CSV export is offered
    at = goto(ui_login("admin@acme.com"), "Users & roles")
    assert any("emp.eng@acme.com" in str(df.value) for df in at.dataframe)
    at = goto(ui_login("admin@acme.com"), "LLM usage")
    assert at.metric and at.metric[0].label == "LLM calls"
