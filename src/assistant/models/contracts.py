from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Reply(BaseModel):
    """The JSON shape we accept for a structured reply."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    answer: str = Field(min_length=1)


class Usage(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)
    response_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    input_tokens: int = Field(ge=0)
    cached_input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    latency_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def check_cached_tokens(self) -> "Usage":
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("Cached tokens exceed input tokens")
        return self


@dataclass(frozen=True)
class ModelResult:
    text: str
    usage: Usage


class GatewayError(Exception):
    """Keep provider text and prompts out of error messages."""

    def __init__(self, code: str, *, usage: Usage | None = None, retry_after: float | None = None):
        super().__init__(code)
        self.code = code
        self.usage = usage
        self.retry_after = retry_after
