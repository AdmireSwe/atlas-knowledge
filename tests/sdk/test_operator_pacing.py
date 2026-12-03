"""Deterministic dispatch checks for the installed operator evaluation client."""

import io
from email.message import Message
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from atlas_knowledge.evaluation.runtime import LocalAPI
from atlas_knowledge.sdk import operator


class Clock:
    def __init__(self) -> None:
        self.now = 12.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_paces_dispatch_once_after_refusals_and_leaves_slow_calls_unblocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(operator, "time", clock)
    monkeypatch.setenv("ATLAS_REQUESTS_PER_MINUTE", "600")
    pacer = operator._DispatchPacer()
    client = LocalAPI("http://127.0.0.1", before_send=pacer.wait)
    sent: list[tuple[str, float]] = []

    def rejected(request: Request, *, timeout: float) -> None:
        sent.append((request.get_method(), clock.now))
        raise HTTPError(request.full_url, 429, "Limited", Message(), io.BytesIO(b"{}"))

    monkeypatch.setattr(client.opener, "open", rejected)
    assert client.request("PUT", "/ingest", content=b"one").status_code == 429
    assert sent == [("PUT", 12.0)] and clock.sleeps == []
    clock.now += 0.025
    assert client.request("POST", "/embeddings", json={}).status_code == 429
    clock.now += 0.5
    assert client.request("GET", "/documents").status_code == 429
    assert sent == [("PUT", 12.0), ("POST", 12.125), ("GET", 12.625)]
    assert clock.sleeps == pytest.approx([0.1])


def test_window_budget_and_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    assert LocalAPI("http://127.0.0.1").before_send is None
    monkeypatch.delenv("ATLAS_REQUESTS_PER_MINUTE", raising=False)
    assert operator._DispatchPacer().interval == 0.25
    monkeypatch.setenv("ATLAS_REQUESTS_PER_MINUTE", "120")
    assert operator._DispatchPacer().interval == 0.5
    monkeypatch.setenv("ATLAS_REQUESTS_PER_MINUTE", "0")
    with pytest.raises(ValueError):
        operator._DispatchPacer()
