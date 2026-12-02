"""Loopback-only test models. Production adapters use the ordinary HTTP wire contracts."""

import hashlib
import json
import re
from collections import Counter
from http.server import BaseHTTPRequestHandler
from typing import Any

from atlas_knowledge.application.answering import ModelIdentity

EMBEDDING = "fixture-embedding"
GENERATOR = "fixture-generator"
RERANKER = "fixture-reranker"


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def vector(text: str) -> list[float]:
    counts = [0.0] * 24
    for word in words(text):
        counts[hashlib.sha256(word.encode()).digest()[0] % len(counts)] += 1
    counts[0] += 0.01
    return counts


def overlap(query: str, passage: str) -> int:
    return sum((Counter(words(query)) & Counter(words(passage))).values())


class FixtureReranker:
    identity = ModelIdentity("browser-test-fixture", RERANKER, "word-overlap-v1")
    max_pair_tokens = 256

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        return tuple(float(overlap(query, p)) for p in passages)


def completion(request: dict[str, Any]) -> dict[str, object]:
    prompt = json.loads(request["messages"][1]["content"])
    sentences = (
        (overlap(prompt["question"], text), text, passage["evidence_id"])
        for passage in prompt["passages"]
        for text in re.findall(r"[^.!?\n]+[.!?]?", passage["text"])
        if text.strip()
    )
    score, quote, evidence_id = max(sentences, default=(0, "", ""))
    quote = quote.strip()
    answer: dict[str, object] = {"status": "insufficient_evidence", "claims": []}
    if score and quote:
        answer = {
            "status": "answered",
            "claims": [
                {"text": quote, "citations": [{"evidence_id": evidence_id, "quote": quote}]}
            ],
        }
    return {
        "model": request["model"],
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(answer)},
            }
        ],
    }


class ProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024 * 1024:
            self.send_error(413)
            return
        body = json.loads(self.rfile.read(size))
        if self.path == "/v1/embeddings" and body["model"] == EMBEDDING:
            reply = {
                "model": EMBEDDING,
                "data": [
                    {"index": n, "embedding": vector(text)} for n, text in enumerate(body["input"])
                ],
            }
        elif self.path == "/v1/chat/completions" and body["model"] == GENERATOR:
            reply = completion(body)
        else:
            self.send_error(404)
            return
        payload = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        pass
