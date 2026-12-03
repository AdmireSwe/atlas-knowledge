"""Public exceptions. Only stable classifications and validated retry delays are retained."""


class AtlasError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after


class AuthenticationError(AtlasError):
    """The service rejected the bearer credential."""


class AuthorizationError(AtlasError):
    """The current credential lacks the required scope or role."""


class ConflictError(AtlasError):
    """A revision or index prerequisite changed."""


class InvalidInputError(AtlasError):
    """An input or upload could not be accepted."""


class AtlasTimeoutError(AtlasError):
    """The client, service, or selected provider reached its deadline."""


class RateLimitError(AtlasError):
    """The request was rejected by a rate or capacity limit."""


class ProviderError(AtlasError):
    """A configured inference provider failed or returned invalid output."""


class NotFoundError(AtlasError):
    """The scoped record was not found."""


class TransportError(AtlasError):
    """The service connection could not complete."""


class ProtocolError(AtlasError):
    """The reply does not satisfy the public protocol."""


class EvaluationError(AtlasError):
    """The trusted local evaluation did not complete."""
