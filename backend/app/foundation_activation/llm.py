"""Budgeted Azure JSON-schema output adapter; requests are injected in offline tests."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.foundation_activation.budget import ActivationBudget, Reservation

T = TypeVar("T", bound=BaseModel)
Transport = Callable[[str, dict[str, str], bytes, float], dict[str, Any]]
MAX_REQUEST_BYTES = 5_000
MAX_OUTPUT_TOKENS = 1_000
INPUT_USD_PER_MILLION_TOKENS = Decimal("0.12")
OUTPUT_USD_PER_MILLION_TOKENS = Decimal("0.60")


class AzureTransportError(RuntimeError):
    """Sanitized transport classification without provider response content."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class StrictOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SentenceVerdict(StrictOutput):
    verdict: str = Field(pattern="^(supported|contradicted|unclear)$")
    evidence_quote: str | None = Field(max_length=800)
    reason: str = Field(min_length=1, max_length=600)


class ParameterMappingProposal(StrictOutput):
    research_parameter_id: str | None = Field(max_length=80)
    product_parameter_id: str | None = Field(max_length=80)
    confidence: float = Field(ge=0, le=1)
    rationale: str = Field(min_length=1, max_length=600)


@dataclass(frozen=True, repr=False)
class AzureLLMConfig:
    endpoint: str
    api_key: str = field(repr=False)
    deployment: str
    timeout_seconds: float = 30.0
    max_output_tokens: int = MAX_OUTPUT_TOKENS

    def __post_init__(self) -> None:
        parsed = urlparse(self.endpoint)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Azure endpoint must be credential-free HTTPS")
        if parsed.path.rstrip("/") != "/openai/v1":
            raise ValueError("authorized Judge endpoint must use the OpenAI v1 base path")
        if not self.api_key:
            raise ValueError("authorized Judge API key is required")
        if self.deployment != "gpt-6-luna":
            raise ValueError("only the authorized gpt-6-luna deployment is allowed")
        if self.timeout_seconds <= 0 or not 1 <= self.max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise ValueError("timeout or output-token cap is outside the allowed range")

    @classmethod
    def from_environment(
        cls,
        *,
        dotenv_path: str | Path | None = None,
        environ: dict[str, str] | None = None,
    ) -> AzureLLMConfig:
        """Read only the configured endpoint/deployment/key into memory; never logs values."""
        values = dict(environ if environ is not None else os.environ)
        if dotenv_path is not None:
            values = {**_read_dotenv(Path(dotenv_path)), **values}

        def first(*names: str) -> str | None:
            return next((values[name] for name in names if values.get(name)), None)

        endpoint = first("VALIDATION_JUDGE_FOUNDRY_ENDPOINT")
        api_key = first("VALIDATION_JUDGE_FOUNDRY_API_KEY")
        deployment = first("VALIDATION_JUDGE_FOUNDRY_MODEL")
        if endpoint is None or api_key is None or deployment is None:
            raise ValueError("authorized Judge Foundry endpoint, key, and model are required")
        return cls(
            endpoint=endpoint.rstrip("/"),
            api_key=api_key,
            deployment=deployment,
        )


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


@dataclass(frozen=True)
class StructuredCall:
    value: BaseModel
    reservation: Reservation
    provider_calls: int = 1
    input_tokens: int | None = None
    output_tokens: int | None = None
    settled_cost_usd: Decimal | None = None


class AzureStructuredOutputAdapter:
    """Strict JSON-schema calls with pre-dispatch shared-budget reservation.

    No call occurs during construction. A caller must invoke `complete`; tests inject a
    deterministic transport, and production wiring must receive the approved `.env` path.
    """

    def __init__(
        self,
        config: AzureLLMConfig,
        budget: ActivationBudget,
        *,
        transport: Transport | None = None,
    ) -> None:
        self._config = config
        self._budget = budget
        self._transport = transport or _azure_http_transport

    def complete(
        self,
        *,
        system: str,
        user: str,
        response_model: type[T],
    ) -> StructuredCall:
        if not system.strip() or not user.strip():
            raise ValueError("system and user messages must be non-empty")
        schema_name = response_model.__name__
        body = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "model": self._config.deployment,
            "max_completion_tokens": self._config.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": _strict_response_schema(response_model),
                },
            },
        }
        body_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8")
        if len(body_bytes) > MAX_REQUEST_BYTES:
            raise StructuredOutputError("request_too_large")
        url = f"{self._config.endpoint}/chat/completions"
        headers = {"Content-Type": "application/json", "api-key": self._config.api_key}
        worst_case_usd = _worst_case_cost(len(body_bytes), self._config.max_output_tokens)
        reservation = self._budget.reserve("azure_llm", units=1, worst_case_usd=worst_case_usd)
        settled_cost: Decimal | None = None
        try:
            response = self._transport(url, headers, body_bytes, self._config.timeout_seconds)
            choices = response.get("choices") if isinstance(response, dict) else None
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("response must contain exactly one choice")
            choice = choices[0]
            message = choice.get("message") if isinstance(choice, dict) else None
            if not isinstance(message, dict):
                raise ValueError("response message is missing")
            usage = response.get("usage") if isinstance(response, dict) else None
            settled_cost = self._settle(reservation, usage)
            if message.get("refusal"):
                raise StructuredOutputError("model_refusal")
            if choice.get("finish_reason") == "length":
                raise StructuredOutputError("truncated_response")
            if choice.get("finish_reason") not in {None, "stop"}:
                raise StructuredOutputError("incomplete_response")
            content = message.get("content")
            if not isinstance(content, str):
                raise ValueError("structured response content is not text")
            parsed = json.loads(content)
            value = response_model.model_validate(parsed)
            input_tokens = _nonnegative_int((usage or {}).get("prompt_tokens"))
            output_tokens = _nonnegative_int((usage or {}).get("completion_tokens"))
            return StructuredCall(
                value=value,
                reservation=reservation,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                settled_cost_usd=settled_cost,
            )
        except Exception as exc:
            # Never expose response bodies, headers, request payloads, or secret-bearing errors.
            if settled_cost is None:
                self._budget.settle_conservatively(reservation)
            raise StructuredOutputError(_safe_error_code(exc)) from None

    def _settle(self, reservation: Reservation, usage: Any) -> Decimal:
        actual = _trusted_cost(usage)
        if actual is None:
            self._budget.settle_conservatively(reservation)
            return reservation.reserved_usd
        self._budget.settle(reservation, actual_usd=actual)
        return actual


class StructuredOutputError(RuntimeError):
    """Sanitized structured-output failure; details intentionally omit provider text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _nonnegative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _strict_response_schema(response_model: type[BaseModel]) -> dict[str, Any]:
    """Check Azure strict-schema requirements before reserving or dispatching."""
    schema = response_model.model_json_schema()
    definitions = schema.get("$defs", {})

    def check_object(node: dict[str, Any]) -> None:
        if "$ref" in node:
            reference = node["$ref"]
            prefix = "#/$defs/"
            if not reference.startswith(prefix) or reference[len(prefix) :] not in definitions:
                raise StructuredOutputError("unsupported_schema_reference")
            check_object(definitions[reference[len(prefix) :]])
            return
        if "properties" in node:
            properties = node["properties"]
            if node.get("additionalProperties") is not False:
                raise StructuredOutputError("schema_not_strict")
            if set(node.get("required", ())) != set(properties):
                raise StructuredOutputError("schema_fields_must_be_required")
            for child in properties.values():
                check_object(child)
        if "items" in node and isinstance(node["items"], dict):
            check_object(node["items"])
        for key in ("anyOf", "oneOf", "allOf"):
            for child in node.get(key, ()):
                if isinstance(child, dict):
                    check_object(child)

    check_object(schema)
    for definition in definitions.values():
        if isinstance(definition, dict):
            check_object(definition)
    return schema


def _trusted_cost(usage: Any) -> Decimal | None:
    if not isinstance(usage, dict):
        return None
    prompt = _nonnegative_int(usage.get("prompt_tokens"))
    completion = _nonnegative_int(usage.get("completion_tokens"))
    if prompt is None or completion is None:
        return None
    return (
        Decimal(prompt) * INPUT_USD_PER_MILLION_TOKENS
        + Decimal(completion) * OUTPUT_USD_PER_MILLION_TOKENS
    ) / Decimal(1_000_000)


def _worst_case_cost(request_bytes: int, output_tokens: int) -> Decimal:
    return (
        Decimal(request_bytes) * INPUT_USD_PER_MILLION_TOKENS
        + Decimal(output_tokens) * OUTPUT_USD_PER_MILLION_TOKENS
    ) / Decimal(1_000_000)


def _safe_error_code(exc: Exception) -> str:
    if isinstance(exc, StructuredOutputError):
        return exc.code
    if isinstance(exc, AzureTransportError):
        return exc.code
    if isinstance(exc, ValidationError):
        return "schema_validation_failed"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json_response"
    if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
        return "transport_failed"
    if isinstance(exc, (KeyError, TypeError, ValueError)):
        return "invalid_provider_response"
    return "provider_call_failed"


def _azure_http_transport(
    url: str, headers: dict[str, str], body: bytes, timeout: float
) -> dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(1_000_001)
    except urllib.error.HTTPError as exc:
        # Do not include provider response text or headers; they may contain secrets.
        known_status_codes = {
            401: "authentication_failed",
            403: "access_denied",
            404: "endpoint_not_found",
            408: "request_timeout",
            422: "request_schema_rejected",
            429: "rate_limited",
        }
        code = known_status_codes.get(exc.code)
        if code is None:
            code = (
                f"provider_unavailable_http_{exc.code}"
                if exc.code >= 500
                else f"provider_rejected_http_{exc.code}"
            )
        try:
            payload = json.loads(exc.read(4_096))
            error = payload.get("error") if isinstance(payload, dict) else None
            provider_code = error.get("code") if isinstance(error, dict) else None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            provider_code = None
        allowed_provider_codes = {
            "invalid_json_schema",
            "invalid_request_error",
            "unsupported_value",
            "unsupported_parameter",
            "model_not_found",
            "DeploymentNotFound",
            "OperationNotSupported",
            "OperationNotSupportedForModel",
            "max_tokens_exceeded",
            "context_length_exceeded",
            "content_filter",
        }
        if provider_code in allowed_provider_codes:
            if exc.code not in known_status_codes:
                code = f"provider_rejected_{provider_code}"
            else:
                code = f"{code}_{provider_code}"
        raise AzureTransportError(code) from None
    if len(raw) > 1_000_000:
        raise ValueError("provider response too large")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("provider response must be a JSON object")
    return parsed
