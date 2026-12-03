"""Test-only HTTP provider, bound inside the API container's loopback namespace."""

import importlib
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The release harness copies the shared, redistributable M5 HTTP fixture beside this script.
model_fixture = importlib.import_module("providers")


class ReleaseProvider(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024 * 1024:
            self.send_error(413)
            return
        body = json.loads(self.rfile.read(size))
        model = body.get("model")
        if self.path == "/v1/embeddings" and model == model_fixture.EMBEDDING:
            reply = {
                "model": model,
                "data": [
                    {"index": n, "embedding": model_fixture.vector(t)}
                    for n, t in enumerate(body["input"])
                ],
            }
        elif self.path == "/v1/chat/completions" and model in {
            model_fixture.GENERATOR,
            "fixture-slow",
        }:
            prompt = json.loads(body["messages"][1]["content"])
            if prompt["question"] == "reference desk":
                if any(
                    "ReleasePrivateDocumentMarker" in passage["text"]
                    for passage in prompt["passages"]
                ):
                    self.send_error(400)
                    return
            if model == "fixture-slow":
                time.sleep(2)
            reply = model_fixture.completion(body)
        elif self.path == "/v1/chat/completions" and model == "fixture-failure":
            self.send_error(503, "ReleasePrivateProviderMarker")
            return
        else:
            self.send_error(404)
            return
        payload = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8186), ReleaseProvider).serve_forever()
