from typing import cast

import pytest

from atlas_knowledge.application.answering import (
    GenerationReply,
    InvalidModelOutput,
    Usage,
    validated_reply,
)


@pytest.mark.parametrize(
    "reply",
    [
        None,
        {"content": "answer", "usage": {}},
        GenerationReply(cast(str, []), Usage()),
        GenerationReply("answer", cast(Usage, None)),
        GenerationReply("answer", Usage(input_tokens=True)),
        GenerationReply("answer", Usage(output_tokens=-1)),
        GenerationReply("answer", Usage(cached_input_tokens=2**53)),
        GenerationReply("answer", Usage(input_tokens=cast(int, 4.5))),
        GenerationReply("answer", Usage(input_tokens=2, cached_input_tokens=3)),
        GenerationReply("answer", Usage(output_tokens=9)),
    ],
)
def test_invalid_runtime_reply_is_a_provider_protocol_failure(reply: object) -> None:
    with pytest.raises(InvalidModelOutput):
        validated_reply(reply, max_output_tokens=8)


@pytest.mark.parametrize("usage", [Usage(), Usage(8, 8, 8), Usage(0, 0, 0), Usage(8, None, None)])
def test_validated_reply_preserves_known_and_unknown_usage(usage: Usage) -> None:
    reply = GenerationReply("content is validated separately against the evidence", usage)
    assert validated_reply(reply, 8) == reply
