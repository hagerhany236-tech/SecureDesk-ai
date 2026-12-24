"""A tiny OpenAI-compatible server used by the end-to-end tests (no real LLM, no network)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        low = user.lower()
        if "routing step" in system:
            if "open a ticket" in low:
                out = {"intent": "create_ticket", "arguments": {
                    "title": "VPN keeps disconnecting", "description": "It drops every 10 minutes since this morning.",
                    "priority": "high"}}
            else:
                out = {"intent": "knowledge_question", "arguments": {}}
            text = json.dumps(out)
        else:
            text = "Restart the VPN client and re-enter your credentials [1]."
        data = json.dumps({"choices": [{"message": {"content": text}}],
                           "usage": {"prompt_tokens": 50, "completion_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
