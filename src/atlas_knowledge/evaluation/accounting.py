"""Stage timings, failures and attributable token costs for observed execution attempts."""

import math
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

type Row = dict[str, Any]
_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "embedding_tokens")


def _amount(raw: object) -> Decimal | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Rate card prices must be decimal strings.")
    try:
        result = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("Rate card prices must be decimal strings.") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("A rate must be finite and nonnegative.")
    return result


def _validate_card(card: Row) -> None:
    date.fromisoformat(card["as_of"])
    if (
        card.get("unit") != "million_tokens"
        or not isinstance(card.get("source"), str)
        or not card["source"].strip()
        or not isinstance(card.get("currency"), str)
        or len(card["currency"]) != 3
        or not card["currency"].isascii()
        or not card["currency"].isalpha()
        or not card["currency"].isupper()
    ):
        raise ValueError("A rate card needs an attributable source, currency and token units.")
    seen = set()
    for entry in card["rates"]:
        identity = tuple(entry["model"][key] for key in ("provider", "model", "revision"))
        if not all(isinstance(s, str) and s.strip() for s in identity) or identity in seen:
            raise ValueError("Each rate must name one unique, pinned provider/model/revision.")
        seen.add(identity)
        for key in ("input", "cached_input", "output", "embedding"):
            _amount(entry.get(key))


def _pricing(card: Row | None, model: Row | None) -> Row:
    if not card or not model:
        return {}
    # EmbeddingSpace also reports dimensions and its index fingerprint. Only the pinned
    # provider endpoint, model and revision determine the applicable billing identity.
    identity = {key: model.get(key) for key in ("provider", "model", "revision")}
    return next((r for r in card["rates"] if r["model"] == identity), {})


def _tokens(n: object) -> int | None:
    if n is not None and (type(n) is not int or n < 0):
        raise ValueError("Token counts must be nonnegative integers or null.")
    return n


def _charge(count: int | None, rate: object) -> Decimal | None:
    amount = _amount(rate)
    if count is None or amount is None:
        return None
    return Decimal(count) * amount / 1_000_000


def account_usage(attempt: Row, rate_card: Row | None = None) -> Row:
    """Price a single attempt at the supplied historical rates; preserve missing usage."""
    if rate_card is not None:
        _validate_card(rate_card)
    usage = attempt.get("usage") or {}
    amounts = {key: _tokens(usage.get(key)) for key in _TOKEN_FIELDS[:-1]}
    amounts["embedding_tokens"] = _tokens(attempt.get("embedding_tokens"))
    input_tokens, cached, output = (amounts[key] for key in _TOKEN_FIELDS[:3])
    if input_tokens is not None and cached is not None and cached > input_tokens:
        raise ValueError("Cached input exceeds total input.")
    generation = _pricing(rate_card, attempt.get("model"))
    embedding = _pricing(rate_card, attempt.get("embedding_model"))
    input_fee = None
    if input_tokens is not None:
        if cached is None and generation.get("input") == generation.get("cached_input"):
            # Equal known rates make the total independent of an unreported cache split.
            input_fee = _charge(input_tokens, generation.get("input"))
        elif cached is not None:
            base = _charge(input_tokens - cached, generation.get("input"))
            cache = _charge(cached, generation.get("cached_input"))
            if base is not None and (cache is not None or cached == 0):
                input_fee = base + (cache or Decimal(0))
    output_fee = _charge(output, generation.get("output"))
    gen_fee = None if input_fee is None or output_fee is None else input_fee + output_fee
    emb_fee = _charge(amounts["embedding_tokens"], embedding.get("embedding"))
    return {
        "tokens": amounts,
        "generation_cost": str(gen_fee) if gen_fee is not None else None,
        "embedding_cost": str(emb_fee) if emb_fee is not None else None,
        "currency": rate_card["currency"] if rate_card else None,
    }


def _summary(values: list[int | Decimal | None], *, monetary: bool) -> Row:
    present = [v for v in values if v is not None]
    subtotal = sum(present)
    known_sum = (str(subtotal) if monetary else subtotal) if present else None
    return {
        "known_sum": known_sum,
        "known": len(present),
        "unknown": len(values) - len(present),
        "total": known_sum if len(present) == len(values) else None,
    }


def _timings(rows: list[Row]) -> Row:
    timings: defaultdict[str, list[float]] = defaultdict(list)
    for row in rows:
        stage = dict(row.get("latency_ms") or {})
        if "retrieval" in stage:
            stage["retrieval_including_reranking"] = stage["retrieval"] + stage.get("reranking", 0)
        if row.get("wall_ms") is not None:
            stage["wall"] = row["wall_ms"]
        for name, value in stage.items():
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Stage latency must be finite nonnegative milliseconds.")
            timings[name].append(float(value))
    result = {}
    for name in sorted(set(timings) | {"wall", "retrieval_including_reranking", "generation"}):
        values = sorted(timings[name])
        item: Row = {"n": len(values)}
        for percent in (50, 95):
            # Hyndman–Fan type 7: interpolate adjacent samples at zero-based index (n-1)p.
            pos = (len(values) - 1) * percent / 100
            item[f"p{percent}"] = (
                values[math.floor(pos)]
                + (pos % 1) * (values[math.ceil(pos)] - values[math.floor(pos)])
                if values
                else None
            )
        result[name] = item
    return result


def summarize_execution(attempts: list[Row], rate_card: Row | None = None) -> Row:
    """Report each stage's observed samples and keep indexing costs separate from query costs."""
    if rate_card is not None:
        _validate_card(rate_card)
    if any(
        row["phase"] not in ("indexing", "query") or row["status"] not in ("ok", "error", "timeout")
        for row in attempts
    ):
        raise ValueError("Unknown attempt phase or outcome.")
    output: Row = {}
    for phase in ("query", "indexing"):
        rows = [r for r in attempts if r["phase"] == phase]
        successful = [r for r in rows if r["status"] == "ok"]
        n = len(rows)
        errors = n - len(successful)
        timeouts = sum(r["status"] == "timeout" for r in rows)
        counts: dict[str, list[int | Decimal | None]] = {k: [] for k in _TOKEN_FIELDS}
        costs: dict[str, list[int | Decimal | None]] = {
            k: [] for k in ("generation_cost", "embedding_cost", "total_cost")
        }
        for r in rows:
            observation = account_usage(r, rate_card)
            usage = observation["tokens"]
            components: list[Decimal | None] = []
            for component, applies, keys in (
                ("generation", r.get("generation_applicable", phase == "query"), _TOKEN_FIELDS[:3]),
                (
                    "embedding",
                    r.get(
                        "embedding_applicable",
                        phase == "indexing"
                        or r.get("embedding_model") is not None
                        or r.get("embedding_tokens") is not None,
                    ),
                    _TOKEN_FIELDS[3:],
                ),
            ):
                if applies:
                    for k in keys:
                        counts[k].append(usage[k])
                    name = component + "_cost"
                    value = observation[name]
                    fee = Decimal(value) if value is not None else None
                    costs[name].append(fee)
                    components.append(fee)
            if components:
                costs["total_cost"].append(
                    None if None in components else sum(v for v in components if v is not None)
                )
        output[phase] = {
            "attempts": n,
            "successes": len(successful),
            "errors": errors,
            "timeouts": timeouts,
            "error_rate": errors / n if n else None,
            "timeout_rate": timeouts / n if n else None,
            "latency_ms": _timings(rows),
            "successful_latency_ms": _timings(successful),
            "tokens": {k: _summary(v, monetary=False) for k, v in counts.items()},
            **{k: _summary(v, monetary=True) for k, v in costs.items()},
            "currency": rate_card["currency"] if rate_card else None,
        }
    return output
