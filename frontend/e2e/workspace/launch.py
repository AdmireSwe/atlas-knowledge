"""Start the real ATLAS API and production web build for independent Chromium journeys."""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

import uvicorn
from fixture import ROOT, configure, load_trials, provision
from providers import RERANKER, FixtureReranker, ProviderHandler

from atlas_knowledge.api import app
from atlas_knowledge.presentation import answers, management


def fixture_api(port: int) -> None:
    def resolve(alias: str) -> FixtureReranker:
        if alias != RERANKER:
            raise ValueError("Unknown browser fixture reranker")
        return FixtureReranker()

    app.dependency_overrides[answers.get_reranker] = lambda: resolve
    with patch.object(management.reranking, "configured_aliases", return_value=[RERANKER]):
        uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def ready(url: str, process: subprocess.Popen[bytes]) -> None:
    opener = build_opener(ProxyHandler({}))
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError(f"Test service exited before serving {url}")
        try:
            with opener.open(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError):
            time.sleep(0.1)
    raise RuntimeError(f"Test service timed out for {url}")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--api", type=int)
    cli.add_argument("--scratch", type=Path)
    cli.add_argument("--serve", action="store_true")
    args = cli.parse_args()
    if args.api:
        fixture_api(args.api)
        return
    folder: Path = args.scratch
    if not folder or not folder.is_dir():
        cli.error("Supply the private scratch directory.")
    for key, file in (
        ("ATLAS_ACCESS_FILE", "access"),
        ("ATLAS_PROVIDER_ENDPOINTS_FILE", "endpoints"),
        ("ATLAS_EMBEDDING_PROFILES_FILE", "embeddings"),
        ("ATLAS_GENERATION_PROFILES_FILE", "generation"),
    ):
        os.environ[key] = str(folder / (file + ".json"))
    with ExitStack() as stack:
        http = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
        stack.callback(http.server_close)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        stack.callback(http.shutdown)
        provider = f"http://127.0.0.1:{http.server_port}"
        trials = load_trials()
        tokens = configure(folder, provider, trials)

        def start_api(rpm: int) -> str:
            port = available_port()
            origin = f"http://127.0.0.1:{port}"
            process = subprocess.Popen(
                [sys.executable, __file__, "--api", str(port)],
                env={**os.environ, "ATLAS_REQUESTS_PER_MINUTE": str(rpm)},
            )
            stack.callback(stop, process)
            ready(origin + "/api/v1/health", process)
            return origin

        origin = start_api(600)
        # Readiness validates the actual operator files, current schema and pgvector surface.
        with build_opener(ProxyHandler({})).open(origin + "/api/v1/ready", timeout=5) as response:
            if json.load(response) != {"status": "ready"}:
                raise RuntimeError("The production-mode workspace API is unavailable.")
        state = provision(origin, tokens["admin"], trials)
        # An isolated fixed window exercises admission with exactly two authorized reads.
        limited_origin = start_api(1) if not args.serve else None
        web_port = available_port()
        web = f"http://127.0.0.1:{web_port}"
        frontend = ROOT / "frontend"
        preview = subprocess.Popen(
            [
                str(frontend / "node_modules/.bin/vite"),
                "preview",
                "--bypass-lock",
                "--host",
                "127.0.0.1",
                "--port",
                str(web_port),
                "--strictPort",
            ],
            cwd=frontend,
            env={**os.environ, "ATLAS_API_ORIGIN": origin},
        )
        stack.callback(stop, preview)
        ready(web + "/api/v1/health", preview)
        file = folder / "browser.json"
        with file.open("x", encoding="utf-8") as handle:
            json.dump(
                {**state, **tokens, "web": web, "api": origin, "limited": limited_origin}, handle
            )
        print(f"Workspace browser state: {file}\nApplication: {web}", flush=True)
        if args.serve:
            # Release child services and the enclosing Compose volume on Ctrl-C / shutdown.
            done = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: done.set())
            signal.signal(signal.SIGINT, lambda *_: done.set())
            done.wait()
        else:
            subprocess.run(
                [
                    str(frontend / "node_modules/.bin/playwright"),
                    "test",
                    "--config",
                    "e2e/workspace/playwright.config.ts",
                ],
                check=True,
                cwd=frontend,
                env={**os.environ, "ATLAS_BROWSER_STATE": str(file)},
            )


if __name__ == "__main__":
    main()
