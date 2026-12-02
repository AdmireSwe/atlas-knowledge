"""Generate the original Apache-2.0 Workshop Register v1 load inputs without randomness."""

import hashlib


def document(number: int) -> tuple[str, bytes]:
    if not 0 <= number < 384:
        raise ValueError("Unknown Workshop Register record.")
    name = f"register-{number:03d}"
    if number == 0:
        paragraphs = [
            "Question: At what time does the reading room close? "
            "Answer: The reading room closes at 18:30."
        ]
    else:
        stations = ("orchard", "quarry", "meadow", "harbor", "summit", "valley", "canyon", "grove")
        tasks = ("survey", "packing", "sorting", "mending", "cleaning", "weighing")
        station, task = stations[number % 8], tasks[(number // 8) % 6]
        paragraphs = [
            f"Record {number:03d}, panel {panel}, describes {task} at the {station} station. "
            f"The coordinator checks tray {number + panel:03d} against the blue ledger, "
            f"records a count of {(number * 7 + panel) % 97 + 1} items, and seals the label."
            for panel in range(1, 7)
        ]
    return name, "\n\n".join(paragraphs).encode("utf-8")


def query(index: int) -> str:
    subject = (
        "orchard survey",
        "quarry packing",
        "meadow sorting",
        "harbor mending",
        "summit cleaning",
        "valley weighing",
        "canyon station",
        "grove ledger",
    )
    return subject[index % len(subject)]


def corpus_digest() -> str:
    digest = hashlib.sha256()
    for i in range(384):
        name, body = document(i)
        digest.update(name.encode("ascii") + b"\0" + hashlib.sha256(body).digest())
    return digest.hexdigest()
