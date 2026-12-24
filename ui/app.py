"""SecureDesk AI — Streamlit UI (employee assistant + IT/admin screens).

The UI never decides anything about permissions: it only shows what the API returns.
Every write goes through a proposal that the user must explicitly confirm.
"""
import os

import pandas as pd
import streamlit as st

from api import ApiClient, ApiError

API_URL = os.environ.get("API_URL", "http://localhost:8000")
STAFF = {"it_staff", "admin"}
STATUSES = ["open", "in_progress", "resolved", "closed"]
ROLE_LABEL = {"employee": "Employee", "it_staff": "IT staff", "admin": "Admin"}

st.set_page_config(page_title="SecureDesk AI", page_icon="🛡️", layout="wide")


# ------------------------------------------------------------------ helpers
def api() -> ApiClient:
    return ApiClient(API_URL, st.session_state.get("token"))


def logout(message: str | None = None) -> None:
    st.session_state.clear()
    if message:
        st.session_state["flash"] = message


def call(fn, *args, **kwargs):
    """Run an API call; show errors in the UI. Returns (ok, result)."""
    try:
        return True, fn(*args, **kwargs)
    except ApiError as e:
        if e.status == 401 and st.session_state.get("token"):
            logout("Your session expired. Please sign in again.")
            st.rerun()
        st.error(e.message)
        return False, None


def format_result(tool: str, result: dict) -> str:
    if tool == "create_ticket":
        return f'Ticket **{result["ticket_ref"]}** created ({result["priority"]} priority, status: {result["status"]}).'
    if tool == "update_ticket_status":
        return f'Ticket **{result["ticket_ref"]}**: {result["previous_status"]} → **{result["status"]}**.'
    return "Done."


def render_pending_action(pa: dict, holder: dict, key: str) -> None:
    """Confirmation card. `holder` remembers the outcome across Streamlit reruns."""
    state = holder.get("state")
    if state is None:
        st.markdown(f"**{pa['summary']}**")
        st.json(pa["arguments"], expanded=False)
        c1, c2, _ = st.columns([1, 1, 4])
        if c1.button("✅ Confirm", key=f"confirm-{key}"):
            ok, res = call(api().confirm, pa["id"])
            holder.update(state="confirmed" if ok else "failed", result=res)
            st.rerun()
        if c2.button("✖ Cancel", key=f"cancel-{key}"):
            ok, _ = call(api().cancel, pa["id"])
            holder.update(state="cancelled" if ok else "failed")
            st.rerun()
    elif state == "confirmed":
        st.success(format_result(pa["tool"], holder["result"]["result"]))
    elif state == "cancelled":
        st.info("Cancelled — nothing was changed.")
    else:
        st.error("The action could not be completed (it may have expired or already been used).")


# ------------------------------------------------------------------ login
def login_view() -> None:
    st.title("🛡️ SecureDesk AI")
    st.caption("Secure, multi-tenant IT assistant")
    if "flash" in st.session_state:
        st.info(st.session_state.pop("flash"))
    with st.form("login"):
        tenant = st.text_input("Company", value="acme", key="login_tenant")
        email = st.text_input("Email", key="login_email")
        password = st.text_input("Password", type="password", key="login_password")
        submitted = st.form_submit_button("Sign in", key="login_submit")
    with st.expander("Demo accounts"):
        st.markdown(
            "Companies: `acme`, `globex` · password: `Passw0rd!demo`\n\n"
            "`admin@acme.com` (admin) · `it@acme.com` (IT staff) · "
            "`emp.eng@acme.com` / `emp.sales@acme.com` (employees)"
        )
    if submitted:
        try:
            token = ApiClient(API_URL).login(tenant, email, password)
            me = ApiClient(API_URL, token).me()
        except ApiError as e:
            st.error(e.message)
            return
        st.session_state.update(token=token, me=me, messages=[])
        st.rerun()


# ------------------------------------------------------------------ assistant
def render_answer(resp: dict) -> None:
    st.markdown(resp["answer"])
    if resp.get("citations"):
        with st.expander(f"Sources ({len(resp['citations'])})"):
            for c in resp["citations"]:
                st.markdown(f"**[{c['n']}] {c['filename']}** — relevance {c['score']:.2f}")
                st.caption(c["snippet"])
    if resp.get("retrieval_trace"):
        with st.expander("Retrieval trace"):
            st.dataframe(pd.DataFrame(resp["retrieval_trace"]), hide_index=True)
    if resp.get("tool_result"):
        with st.expander("Raw result"):
            st.json(resp["tool_result"])


def assistant_page() -> None:
    st.header("Assistant")
    st.caption("Ask about IT problems, or say e.g. “open a ticket: my VPN drops every 10 minutes”. "
               "I answer only from documents you have access to, and I never change anything without your confirmation.")
    messages = st.session_state.setdefault("messages", [])
    for i, m in enumerate(messages):
        with st.chat_message(m["role"]):
            if m["role"] == "user":
                st.markdown(m["content"])
                continue
            resp = m["resp"]
            if resp["type"] == "confirmation_required":
                st.markdown(resp["answer"])
                render_pending_action(resp["pending_action"], m["holder"], key=f"chat-{i}")
            else:
                render_answer(resp)

    prompt = st.chat_input("Ask a question…")
    if prompt:
        messages.append({"role": "user", "content": prompt})
        with st.spinner("Thinking…"):
            ok, resp = call(api().chat, prompt)
        if ok:
            messages.append({"role": "assistant", "resp": resp, "holder": {}})
        else:
            messages.pop()
        st.rerun()


# ------------------------------------------------------------------ tickets
def tickets_page(me: dict) -> None:
    staff = me["role"] in STAFF
    st.header("Ticket queue" if staff else "My tickets")
    ok, rows = call(api().tickets)
    if ok:
        if rows:
            df = pd.DataFrame(rows)
            if "requester" in df and not staff:
                df = df.drop(columns=["requester"])
            st.dataframe(df, hide_index=True)
        else:
            st.info("No tickets yet.")

    st.subheader("Open a ticket")
    with st.form("create_ticket"):
        title = st.text_input("Title", key="ticket_title")
        description = st.text_area("Description", key="ticket_description")
        priority = st.selectbox("Priority", ["low", "medium", "high"], index=1, key="ticket_priority")
        go = st.form_submit_button("Review", key="ticket_review")
    if go:
        ok, pa = call(api().propose, "create_ticket", {"title": title, "description": description, "priority": priority})
        if ok:
            st.session_state["create_action"] = {"pa": pa, "holder": {}}
    if "create_action" in st.session_state:
        a = st.session_state["create_action"]
        render_pending_action(a["pa"], a["holder"], key="create")

    if staff and rows:
        st.subheader("Change ticket status")
        with st.form("change_status"):
            ref = st.selectbox("Ticket", [r["ticket_ref"] for r in rows], key="status_ref")
            new_status = st.selectbox("New status", STATUSES, key="status_value")
            go = st.form_submit_button("Review change", key="status_review")
        if go:
            ok, pa = call(api().propose, "update_ticket_status", {"ticket_ref": ref, "status": new_status})
            if ok:
                st.session_state["status_action"] = {"pa": pa, "holder": {}}
        if "status_action" in st.session_state:
            a = st.session_state["status_action"]
            render_pending_action(a["pa"], a["holder"], key="status")


# ------------------------------------------------------------------ documents
def documents_page(me: dict) -> None:
    role = me["role"]
    st.header("Knowledge base")
    ok, docs = call(api().documents)
    if ok:
        if docs:
            df = pd.DataFrame(docs)[["id", "filename", "file_type", "access_level", "team", "size_bytes", "created_at"]]
            st.dataframe(df, hide_index=True)
        else:
            st.info("No documents available to you yet.")

    if role in STAFF:
        st.subheader("Upload a document")
        levels = ["tenant", "team", "admin"] if role == "admin" else ["tenant", "team"]
        with st.form("upload"):
            f = st.file_uploader("PDF, DOCX or TXT", type=["pdf", "docx", "txt"], key="upload_file")
            level = st.selectbox("Who can see it?", levels, key="upload_level",
                                 help="tenant = everyone in the company · team = one team · admin = admins only")
            team = st.text_input("Team (for team documents)", value=me.get("team") or "", key="upload_team")
            go = st.form_submit_button("Upload", key="upload_submit")
        if go:
            if f is None:
                st.error("Choose a file first.")
            else:
                with st.spinner("Reading, chunking and indexing…"):
                    ok, doc = call(api().upload, f.name, f.getvalue(), level, team if level == "team" else None)
                if ok:
                    st.success(f"Uploaded {doc['filename']} (id {doc['id']}).")
                    st.rerun()

    if role == "admin" and docs:
        st.subheader("Delete a document")
        labels = {f"{d['id']} · {d['filename']}": d["id"] for d in docs}
        pick = st.selectbox("Document", list(labels), key="delete_pick")
        sure = st.checkbox("I understand this also removes it from search", key="delete_sure")
        if st.button("Delete", key="delete_go", disabled=not sure):
            ok, _ = call(api().delete_document, labels[pick])
            if ok:
                st.success("Deleted.")
                st.rerun()


# ------------------------------------------------------------------ admin
def users_page(me: dict) -> None:
    st.header("Users & roles")
    users_ok, users = call(api().users)
    if users_ok:
        st.dataframe(pd.DataFrame(users), hide_index=True)
    st.subheader("Add a user")
    with st.form("new_user"):
        email = st.text_input("Email", key="nu_email")
        name = st.text_input("Full name", key="nu_name")
        pw = st.text_input("Temporary password (min 8 chars)", type="password", key="nu_pw")
        role = st.selectbox("Role", ["employee", "it_staff", "admin"], key="nu_role")
        team = st.text_input("Team", key="nu_team")
        go = st.form_submit_button("Create user", key="nu_submit")
    if go:
        ok, u = call(api().create_user, email=email, full_name=name, password=pw, role=role, team=team or None)
        if ok:
            st.success(f"Created {u['email']}.")
            st.rerun()
    if users_ok and users:
        st.subheader("Change a user")
        with st.form("edit_user"):
            labels = {f"{u['email']} ({u['role']})": u for u in users}
            pick = st.selectbox("User", list(labels), key="eu_pick")
            role = st.selectbox("Role", ["employee", "it_staff", "admin"], key="eu_role")
            team = st.text_input("Team", key="eu_team")
            active = st.checkbox("Active", value=True, key="eu_active")
            go = st.form_submit_button("Save changes", key="eu_submit")
        if go:
            ok2, _ = call(api().update_user, labels[pick]["id"], role=role, team=team or None, is_active=active)
            if ok2:
                st.success("Saved. The user's existing sessions stop working if their role changed or they were deactivated.")
                st.rerun()


AUDIT_TYPES = ["", "auth.login", "chat.query", "tool.propose", "tool.execute", "action.cancel",
               "document.upload", "document.delete", "admin.reindex"]
AUDIT_OUTCOMES = ["", "success", "denied", "invalid", "not_found", "error", "failure"]


def audit_page(me: dict) -> None:
    st.header("Audit log")
    c1, c2, c3 = st.columns(3)
    event_type = c1.selectbox("Event type", AUDIT_TYPES, key="audit_type", format_func=lambda x: x or "all")
    outcome = c2.selectbox("Outcome", AUDIT_OUTCOMES, key="audit_outcome", format_func=lambda x: x or "all")
    limit = c3.number_input("Rows", min_value=10, max_value=200, value=50, step=10, key="audit_limit")
    ok, events = call(api().audit, event_type=event_type, outcome=outcome, limit=int(limit))
    if ok:
        if events:
            df = pd.DataFrame(events)
            df["details"] = df["details"].apply(lambda d: ", ".join(f"{k}={v}" for k, v in d.items()))
            st.dataframe(df[["id", "created_at", "event_type", "outcome", "user_id", "tool", "resource", "details"]],
                         hide_index=True)
        else:
            st.info("No events match.")
    ok, csv_bytes = call(api().audit_csv, event_type=event_type, outcome=outcome)
    if ok:
        st.download_button("⬇️ Export CSV", csv_bytes, file_name="audit-log.csv", mime="text/csv", key="audit_export")


def usage_page(me: dict) -> None:
    st.header("LLM usage & indexing")
    ok, usage = call(api().llm_usage)
    if ok:
        t = usage["totals"]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("LLM calls", t["calls"])
        c2.metric("Errors", t["errors"])
        c3.metric("Tokens (in/out)", f'{t["prompt_tokens"]} / {t["completion_tokens"]}')
        c4.metric("Avg latency", f'{t["avg_latency_ms"]:.0f} ms' if t["avg_latency_ms"] is not None else "–")
        if usage["recent"]:
            st.dataframe(pd.DataFrame(usage["recent"]).drop(columns=["id"]), hide_index=True)
    st.subheader("Re-index documents")
    st.caption("Rebuilds the search index for every document of your company (use after changing the embedding model or chunking).")
    if st.button("Re-index now", key="reindex"):
        with st.spinner("Re-indexing…"):
            ok, res = call(api().reindex)
        if ok:
            st.success(f"Re-indexed {res['documents']} documents ({res['chunks']} chunks).")


# ------------------------------------------------------------------ main
def main() -> None:
    if "token" not in st.session_state:
        login_view()
        return
    me = st.session_state["me"]
    pages = {
        "Assistant": lambda: assistant_page(),
        "Tickets": lambda: tickets_page(me),
        "Knowledge base": lambda: documents_page(me),
    }
    if me["role"] == "admin":
        pages.update({"Users & roles": lambda: users_page(me), "Audit log": lambda: audit_page(me),
                      "LLM usage": lambda: usage_page(me)})
    with st.sidebar:
        st.markdown(f"### 🛡️ SecureDesk AI")
        st.markdown(f"**{me['full_name']}**  \n{ROLE_LABEL.get(me['role'], me['role'])} · {me['tenant']['name']}"
                    + (f" · team {me['team']}" if me.get("team") else ""))
        page = st.radio("Navigate", list(pages), key="nav")
        if st.button("Sign out", key="signout"):
            logout()
            st.rerun()
    pages[page]()


main()
