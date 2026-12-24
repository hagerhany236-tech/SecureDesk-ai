"""Thin HTTP client for the SecureDesk API (used by the Streamlit UI)."""
import httpx


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _parse_error(r: httpx.Response) -> ApiError:
    code, message = "error", f"Request failed (HTTP {r.status_code})"
    try:
        detail = r.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, str):
        message = detail
    elif isinstance(detail, dict):
        code, message = detail.get("code", code), detail.get("message", message)
    elif isinstance(detail, list):  # FastAPI validation errors
        message = "; ".join(f'{".".join(str(p) for p in d.get("loc", [])[1:])}: {d.get("msg", "")}' for d in detail)
    return ApiError(r.status_code, code, message)


class ApiClient:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 120):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            r = httpx.request(method, self.base_url + path, headers=headers, timeout=self.timeout, **kw)
        except httpx.HTTPError:
            raise ApiError(0, "unreachable", "Cannot reach the API server. Is it running?")
        if r.status_code >= 400:
            raise _parse_error(r)
        return r

    # --- auth
    def login(self, tenant: str, email: str, password: str) -> str:
        r = self._req("POST", "/auth/login", json={"tenant": tenant, "email": email, "password": password})
        return r.json()["access_token"]

    def me(self) -> dict:
        return self._req("GET", "/auth/me").json()

    # --- assistant & actions
    def chat(self, question: str) -> dict:
        return self._req("POST", "/chat", json={"question": question}).json()

    def propose(self, tool: str, arguments: dict) -> dict:
        return self._req("POST", "/actions", json={"tool": tool, "arguments": arguments}).json()

    def confirm(self, action_id: str) -> dict:
        return self._req("POST", f"/actions/{action_id}/confirm").json()

    def cancel(self, action_id: str) -> dict:
        return self._req("POST", f"/actions/{action_id}/cancel").json()

    # --- tickets & documents
    def tickets(self) -> list[dict]:
        return self._req("GET", "/tickets").json()

    def documents(self) -> list[dict]:
        return self._req("GET", "/documents").json()

    def upload(self, filename: str, data: bytes, access_level: str, team: str | None) -> dict:
        form = {"access_level": access_level}
        if team:
            form["team"] = team
        return self._req("POST", "/documents", files={"file": (filename, data)}, data=form).json()

    def delete_document(self, doc_id: int) -> None:
        self._req("DELETE", f"/documents/{doc_id}")

    # --- admin
    def users(self) -> list[dict]:
        return self._req("GET", "/admin/users").json()

    def create_user(self, **body) -> dict:
        return self._req("POST", "/admin/users", json=body).json()

    def update_user(self, user_id: int, **body) -> dict:
        return self._req("PATCH", f"/admin/users/{user_id}", json=body).json()

    def audit(self, **params) -> list[dict]:
        return self._req("GET", "/admin/audit", params={k: v for k, v in params.items() if v not in (None, "")}).json()

    def audit_csv(self, **params) -> bytes:
        return self._req("GET", "/admin/audit/export", params={k: v for k, v in params.items() if v not in (None, "")}).content

    def llm_usage(self) -> dict:
        return self._req("GET", "/admin/llm-usage").json()

    def reindex(self) -> dict:
        return self._req("POST", "/admin/reindex").json()
