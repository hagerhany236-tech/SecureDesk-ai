"""Deterministic stand-in for the hosted LLM, used ONLY to check that the harness runs end to end.
Its numbers say nothing about real answer quality — a report built with it is stamped as a development run."""
import json
import re

from app.llm import LLMResult

_BLOCK = re.compile(r"\[1\] \(file: [^)]*\)\n(.+?)(?:\n\n\[2\]|\n\nQuestion:)", re.S)


class ExtractiveMockLLM:
    provider_name = "mock"
    model = "extractive-mock"

    def complete(self, system: str, user: str) -> LLMResult:
        if "routing step" in system:
            low = user.lower()
            if "open a ticket" in low or "create a ticket" in low:
                out = {"intent": "create_ticket", "arguments": {
                    "title": "VPN keeps disconnecting", "description": "It drops every ten minutes since this morning.",
                    "priority": "high"}}
            else:
                out = {"intent": "knowledge_question", "arguments": {}}
            text = json.dumps(out)
        else:
            m = _BLOCK.search(user)
            if not m:
                text = "INSUFFICIENT_CONTEXT"
            else:
                body = [ln for ln in m.group(1).split("\n") if ln.strip()]
                sentence = (body[1] if len(body) > 1 else body[0]).split(". ")[0].strip()
                text = f"{sentence}. [1]"
        return LLMResult(text=text, model=self.model, prompt_tokens=len(user) // 4, completion_tokens=len(text) // 4,
                         latency_ms=1, attempts=1)
