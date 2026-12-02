"""Generation wire adapters. Only fixed system/user roles and the ATLAS answer schema are sent."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from atlas_knowledge.application.answering import (
    GenerationReply,
    GenerationSettings,
    InferenceTimeout,
    InvalidModelOutput,
    ModelIdentity,
    ProviderUnavailable,
    Usage,
    validated_usage,
)
from atlas_knowledge.application.citations import MAX_CONTENT_BYTES, OUTPUT_SCHEMA
from atlas_knowledge.infrastructure.provider_http import (
    WireFailure,
    WireProtocolError,
    WireTimeout,
    check_ollama_digest,
    request_json,
)

MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 512 * 1024


def _content(message: object) -> str:
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise InvalidModelOutput("Provider returned an invalid assistant message.")
    if message.get("refusal") or message.get("tool_calls") or message.get("function_call"):
        raise InvalidModelOutput("Provider returned an unsupported response type.")
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise InvalidModelOutput("Provider returned empty or invalid answer content.")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError as error:
        raise InvalidModelOutput("Provider returned invalid Unicode content.") from error
    if size > MAX_CONTENT_BYTES:
        raise InvalidModelOutput("Provider answer exceeded the content limit.")
    return text


@dataclass(frozen=True, slots=True)
class RemoteGenerator:
    identity: ModelIdentity
    kind: Literal["openai-compatible", "ollama"]
    base_url: str
    api_key_env: str | None
    timeout_seconds: float
    check_profile: Callable[[], None] | None = None

    def _request(
        self,
        path: str,
        body: dict[str, object] | None,
        deadline: float,
        *,
        before_send: Callable[[], None] | None = None,
    ) -> dict[str, object]:
        return request_json(
            self.base_url,
            path,
            body,
            api_key_env=self.api_key_env,
            deadline=deadline,
            max_request=MAX_REQUEST_BYTES,
            max_response=MAX_RESPONSE_BYTES,
            before_send=before_send,
            check_profile=self.check_profile,
        )

    def generate(
        self,
        system: str,
        user: str,
        settings: GenerationSettings,
        *,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        if not system.strip() or not user.strip() or len(system) + len(user) > MAX_REQUEST_BYTES:
            raise ValueError("The generation prompt is empty or exceeds its size limit.")
        deadline = time.monotonic() + self.timeout_seconds
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            if self.kind == "ollama":
                return self._ollama(messages, settings, deadline, before_send)
            return self._openai(messages, settings, deadline, before_send)
        except WireTimeout as error:
            raise InferenceTimeout("Generation provider exceeded its deadline.") from error
        except WireProtocolError as error:
            raise InvalidModelOutput(
                "Generation provider returned an invalid wire response."
            ) from error
        except WireFailure as error:
            raise ProviderUnavailable(str(error)) from error

    def _openai(
        self,
        messages: list[dict[str, str]],
        settings: GenerationSettings,
        deadline: float,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        data = self._request(
            "/chat/completions",
            {
                "model": self.identity.revision,
                "messages": messages,
                "stream": False,
                "max_completion_tokens": settings.max_output_tokens,
                "temperature": settings.temperature,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "atlas_answer",
                        "strict": True,
                        "schema": OUTPUT_SCHEMA,
                    },
                },
            },
            deadline,
            before_send=before_send,
        )
        if data.get("model") != self.identity.revision:
            raise InvalidModelOutput("Provider returned a different model revision.")
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise InvalidModelOutput("Provider must return exactly one completion.")
        choice = choices[0]
        if (
            type(choice.get("index")) is not int
            or choice["index"] != 0
            or choice.get("finish_reason") != "stop"
        ):
            raise InvalidModelOutput("Provider did not finish a single complete answer.")
        content = _content(choice.get("message"))
        usage = data.get("usage")
        if usage is None:
            return GenerationReply(content, Usage())
        if not isinstance(usage, dict):
            raise InvalidModelOutput("Provider returned an invalid token usage record.")
        details = usage.get("prompt_tokens_details")
        if details is not None and not isinstance(details, dict):
            raise InvalidModelOutput("Provider returned invalid prompt token details.")
        return GenerationReply(
            content,
            validated_usage(
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                details.get("cached_tokens") if details else None,
                settings.max_output_tokens,
            ),
        )

    def _ollama(
        self,
        messages: list[dict[str, str]],
        settings: GenerationSettings,
        deadline: float,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        check_ollama_digest(
            self._request("/api/tags", None, deadline, before_send=before_send),
            self.identity.model,
            self.identity.revision,
        )
        data = self._request(
            "/api/chat",
            {
                "model": self.identity.model,
                "messages": messages,
                "stream": False,
                "format": OUTPUT_SCHEMA,
                "options": {
                    "num_predict": settings.max_output_tokens,
                    "temperature": settings.temperature,
                },
            },
            deadline,
            before_send=before_send,
        )
        check_ollama_digest(
            self._request("/api/tags", None, deadline, before_send=before_send),
            self.identity.model,
            self.identity.revision,
        )
        if data.get("model") != self.identity.model:
            raise InvalidModelOutput("Ollama returned a different generation model.")
        if data.get("done") is not True or data.get("done_reason") != "stop":
            raise InvalidModelOutput("Ollama did not finish a complete answer.")
        return GenerationReply(
            _content(data.get("message")),
            validated_usage(
                data.get("prompt_eval_count"),
                data.get("eval_count"),
                None,
                settings.max_output_tokens,
            ),
        )
