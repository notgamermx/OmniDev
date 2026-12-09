"""Provider catalog and small shared adapters for chat-completion APIs."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import random
import re
from typing import Any, AsyncIterator

import httpx

from app.core.config import Settings, settings


@dataclass(frozen=True)
class ProviderDefinition:
    id: str
    name: str
    category: str
    base_url: str
    env_key: str | None
    api_style: str
    free_access: str
    docs_url: str
    connect_url: str
    account_id_env: str | None = None


PROVIDERS = (
    ProviderDefinition("google_gemini", "Google Gemini", "cloud", "https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY", "openai_compatible", "free_tier", "https://ai.google.dev/gemini-api/docs", "https://aistudio.google.com/apikey"),
    ProviderDefinition("groq", "Groq", "cloud", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai_compatible", "free_tier", "https://console.groq.com/docs", "https://console.groq.com/keys"),
    ProviderDefinition("openrouter", "OpenRouter", "aggregator", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "openai_compatible", "free_models_available", "https://openrouter.ai/docs", "https://openrouter.ai/settings/keys"),
    ProviderDefinition("ollama", "Ollama", "local", "http://localhost:11434/v1", None, "openai_compatible", "fully_local_free", "https://docs.ollama.com/", "https://ollama.com/download"),
    ProviderDefinition("mistral", "Mistral AI", "cloud", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "openai_compatible", "check_current_plan", "https://docs.mistral.ai/", "https://console.mistral.ai/api-keys/"),
    ProviderDefinition("cloudflare", "Cloudflare Workers AI", "cloud", "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1", "CLOUDFLARE_API_TOKEN", "openai_compatible", "daily_free_allowance", "https://developers.cloudflare.com/workers-ai/", "https://dash.cloudflare.com/", "CLOUDFLARE_ACCOUNT_ID"),
    ProviderDefinition("cohere", "Cohere", "cloud", "https://api.cohere.com/v2", "COHERE_API_KEY", "native", "trial_limited", "https://docs.cohere.com/", "https://dashboard.cohere.com/api-keys"),
    ProviderDefinition("nvidia_nim", "NVIDIA NIM", "cloud", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "openai_compatible", "free_developer_credits_check", "https://docs.api.nvidia.com/nim/", "https://build.nvidia.com/"),
    ProviderDefinition("cerebras", "Cerebras", "cloud", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", "openai_compatible", "free_tier", "https://inference-docs.cerebras.ai/", "https://cloud.cerebras.ai/"),
    ProviderDefinition("huggingface", "Hugging Face Inference Providers", "aggregator", "https://router.huggingface.co/v1", "HF_TOKEN", "openai_compatible", "monthly_free_credits", "https://huggingface.co/docs/inference-providers/", "https://huggingface.co/settings/tokens"),
    ProviderDefinition("deepinfra", "DeepInfra", "cloud", "https://api.deepinfra.com/v1/openai", "DEEPINFRA_API_KEY", "openai_compatible", "check_current_pricing", "https://docs.deepinfra.com/", "https://deepinfra.com/dash/api_keys"),
    ProviderDefinition("together_ai", "Together AI", "cloud", "https://api.together.xyz/v1", "TOGETHER_API_KEY", "openai_compatible", "check_trial_credits", "https://docs.together.ai/", "https://api.together.ai/settings/api-keys"),
    ProviderDefinition("sambanova", "SambaNova Cloud", "cloud", "https://api.sambanova.ai/v1", "SAMBANOVA_API_KEY", "openai_compatible", "payment_method_or_credits", "https://docs.sambanova.ai/", "https://cloud.sambanova.ai/"),
    ProviderDefinition("openai", "OpenAI", "cloud", "https://api.openai.com/v1", "OPENAI_API_KEY", "openai_compatible", "paid_or_trial", "https://platform.openai.com/docs/", "https://platform.openai.com/api-keys"),
)

PROVIDER_BY_ID = {provider.id: provider for provider in PROVIDERS}


class ProviderError(Exception):
    """Sanitized provider error suitable for mapping to an API response."""


class ProviderRateLimitError(ProviderError):
    pass


class MissingProviderCredential(ProviderError):
    pass


def _retry_after(value: str | None, attempt: int) -> float:
    if value:
        try:
            return min(30.0, max(0.0, float(value)))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return min(30.0, max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(30.0, (0.5 * (2**attempt)) + random.uniform(0.0, 0.2))


class OpenAICompatibleProvider:
    def __init__(
        self,
        definition: ProviderDefinition,
        api_key: str | None,
        *,
        account_id: str | None = None,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 2,
    ) -> None:
        if definition.env_key and not (api_key and api_key.strip()):
            raise MissingProviderCredential(f"Configure {definition.env_key} to use {definition.name}")
        if definition.account_id_env and not (account_id and account_id.strip()):
            raise MissingProviderCredential(f"Configure {definition.account_id_env} to use {definition.name}")
        clean_key = api_key.strip() if isinstance(api_key, str) else None
        clean_account = account_id.strip() if isinstance(account_id, str) else ""
        base_url = definition.base_url.format(account_id=clean_account)
        headers = {"Authorization": f"Bearer {clean_key}"} if clean_key else {}
        self.definition = definition
        self.max_retries = max_retries
        client_timeout = (
            timeout
            if isinstance(timeout, httpx.Timeout)
            else httpx.Timeout(timeout, connect=min(10.0, float(timeout)))
        )
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            timeout=client_timeout,
            headers=headers,
            transport=transport,
            trust_env=transport is None,
        )

    def _error_message(self, response: httpx.Response, body: Any = None) -> str:
        """Expose a bounded explanation, never raw response bodies or credentials."""
        detail = ""
        try:
            body = response.json() if body is None else body
            error = body.get("error", body) if isinstance(body, dict) else {}
            if isinstance(error, dict):
                detail = error.get("message") or error.get("detail") or ""
            elif isinstance(error, str):
                detail = error
        except (ValueError, TypeError):
            pass
        if not isinstance(detail, str):
            detail = ""
        # Providers sometimes echo the rejected request, including its prompt or key.
        secrets = [self._client.headers.get("Authorization", "").removeprefix("Bearer ")]
        try:
            payload = json.loads(response.request.content)
            secrets += [m.get("content", "") for m in payload.get("messages", [])]
        except (ValueError, TypeError, AttributeError):
            pass
        for secret in sorted((x for x in secrets if isinstance(x, str) and x), key=len, reverse=True):
            detail = detail.replace(secret, "[redacted]")
        detail = re.sub(r"(?i)(?:bearer\s+|(?:api[_ -]?key|token)[=: ]+)[^\s,;]+", "[redacted]", detail)
        detail = " ".join(detail.split())[:400]
        hints = {
            400: "Check that the selected model supports chat and your request fits its context limit.",
            401: "Update this provider's API key in Models.",
            402: "Check your provider's credits or choose a free model.",
            403: "Check your key permissions and model access with the provider.",
            404: "Refresh Models and choose an available chat model.",
            413: "Start a new conversation or shorten the attached text.",
            422: "Check the selected model and request options.",
            429: "Your provider's quota or rate limit was reached. Try later or choose another model.",
        }
        hint = hints.get(response.status_code, "Try again or choose another provider.")
        status = f"HTTP {response.status_code}" if response.is_error else "stream error"
        return f"{self.definition.name} · {status}: {detail + ' ' if detail else ''}{hint}"

    @staticmethod
    def _adapt_rejected_options(response: httpx.Response, payload: dict[str, Any]) -> bool:
        """Retry only explicit option rejections, before any answer is generated.

        Keep model/messages and explicitly selected temperature values unchanged.
        Each option can change once, independently of transient retries.
        """
        if response.status_code != 400:
            return False
        try:
            error = response.json().get("error", {})
            if not isinstance(error, dict):
                return False
            message = str(error.get("message", "")).lower()
            param = error.get("param")
            rejected = error.get("code") in ("unsupported_parameter", "unsupported_value") or any(
                word in message for word in ("not supported", "unsupported", "does not support")
            )
            if not rejected:
                return False
            if (param == "temperature" or "'temperature'" in message) and payload.get("temperature") in (0.0, 1.0):
                payload.pop("temperature")
                return True
            if (param == "max_tokens" or "'max_tokens'" in message) and "max_completion_tokens" in message and "max_tokens" in payload:
                payload["max_completion_tokens"] = payload.pop("max_tokens")
                return True
        except (ValueError, AttributeError):
            pass
        return False

    async def _post(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        attempt = 0
        while attempt <= self.max_retries:
            try:
                response = await self._client.post(path, json=payload)
            except httpx.HTTPError as exc:
                if attempt >= self.max_retries or not isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
                    raise ProviderError(f"Could not connect to {self.definition.name}. Check your network and provider address.") from exc
                await asyncio.sleep(_retry_after(None, attempt))
                attempt += 1
                continue
            if response.status_code == 429 and attempt < self.max_retries:
                await asyncio.sleep(_retry_after(response.headers.get("Retry-After"), attempt))
                attempt += 1
                continue
            if response.status_code >= 500 and attempt < self.max_retries:
                await asyncio.sleep(_retry_after(response.headers.get("Retry-After"), attempt))
                attempt += 1
                continue
            if self._adapt_rejected_options(response, payload):
                continue
            if response.status_code == 429:
                raise ProviderRateLimitError(self._error_message(response))
            if response.is_error:
                raise ProviderError(self._error_message(response))
            return response
        raise ProviderError("Provider request failed")

    async def chat_completion(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 1.0,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = {"model": model, "messages": messages, "temperature": temperature, **kwargs}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response = await self._post("chat/completions", payload)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.definition.name} returned invalid JSON. Try another model.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
            raise ProviderError(f"{self.definition.name} returned an invalid completion. Check the model supports chat.")
        return data

    async def chat_completion_stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 1.0,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        payload = {"model": model, "messages": messages, "temperature": temperature, "stream": True, **kwargs}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        attempt = 0
        while attempt <= self.max_retries:
            emitted = False
            retry_delay: float | None = None
            adapt_retry = False
            try:
                async with self._client.stream("POST", "chat/completions", json=payload) as response:
                    if response.status_code == 429 and attempt < self.max_retries:
                        retry_delay = _retry_after(response.headers.get("Retry-After"), attempt)
                    elif response.status_code >= 500 and attempt < self.max_retries:
                        retry_delay = _retry_after(response.headers.get("Retry-After"), attempt)
                    else:
                        if response.is_error:
                            await response.aread()
                        if self._adapt_rejected_options(response, payload):
                            adapt_retry = True
                        elif response.status_code == 429:
                            raise ProviderRateLimitError(self._error_message(response))
                        elif response.is_error:
                            raise ProviderError(self._error_message(response))
                        else:
                            data_lines: list[str] = []
                            non_sse_lines: list[str] = []
                            saw_done = False

                            def _flush_event():
                                if not data_lines:
                                    return None
                                joined = "\n".join(data_lines).strip()
                                data_lines.clear()
                                if not joined:
                                    return None
                                if joined == "[DONE]":
                                    return "[DONE]"
                                try:
                                    chunk = json.loads(joined)
                                except json.JSONDecodeError as exc:
                                    raise ProviderError("Provider returned an invalid stream event") from exc
                                if not isinstance(chunk, dict) or "error" in chunk:
                                    raise ProviderError(self._error_message(response, chunk))
                                return chunk

                            async for line in response.aiter_lines():
                                if not line.strip():
                                    event_obj = _flush_event()
                                    if event_obj == "[DONE]":
                                        saw_done = True
                                        return
                                    if event_obj is not None:
                                        emitted = True
                                        yield event_obj
                                    continue
                                if line.startswith(":"):
                                    continue
                                if line.startswith("data:"):
                                    data_lines.append(line[5:].lstrip())
                                    continue
                                if not line.startswith(("event:", "id:", "retry:")):
                                    non_sse_lines.append(line)

                            # Handle streams that omit a final blank line before EOF
                            trailing = _flush_event()
                            if trailing == "[DONE]":
                                saw_done = True
                                return
                            if trailing is not None:
                                emitted = True
                                yield trailing

                            if not emitted and not saw_done and non_sse_lines:
                                raw_body = "\n".join(non_sse_lines).strip()
                                try:
                                    parsed_err = json.loads(raw_body)
                                except ValueError:
                                    parsed_err = None
                                raise ProviderError(self._error_message(response, parsed_err))
                if retry_delay is not None:
                    await asyncio.sleep(retry_delay)
                    attempt += 1
                    continue
                if adapt_retry:
                    continue
                return
            except httpx.HTTPError as exc:
                if emitted or attempt >= self.max_retries or not isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
                    raise ProviderError(f"{self.definition.name} connection was interrupted. Try again or choose another provider.") from exc
                await asyncio.sleep(_retry_after(None, attempt))
                attempt += 1

    async def close(self) -> None:
        await self._client.aclose()


class CohereProvider(OpenAICompatibleProvider):
    """Cohere's native v2 chat API, normalized to the common chat shape."""

    async def chat_completion(self, model: str, messages: list[dict[str, Any]], temperature: float = 1.0, max_tokens: int | None = None, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature, **kwargs}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response = await self._post("chat", payload)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.definition.name} returned invalid JSON. Try another model.") from exc
        if not isinstance(data, dict):
            raise ProviderError(f"{self.definition.name} returned an invalid completion.")
        message = data.get("message") or {}
        content = message.get("content") or []
        text = "".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
        tokens = (data.get("usage") or {}).get("tokens") or {}
        prompt_tokens = int(tokens.get("input_tokens", 0) or 0)
        completion_tokens = int(tokens.get("output_tokens", 0) or 0)
        return {
            "id": data.get("id", ""),
            "object": "chat.completion",
            "created": int(datetime.now(timezone.utc).timestamp()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": data.get("finish_reason")}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens},
        }

    async def chat_completion_stream(self, model: str, messages: list[dict[str, Any]], temperature: float = 1.0, max_tokens: int | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature, "stream": True, **kwargs}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        async for event in self._cohere_events(payload):
            yield event

    def _cohere_events(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        async def events() -> AsyncIterator[dict[str, Any]]:
            for attempt in range(self.max_retries + 1):
                emitted = False
                retry_delay: float | None = None
                try:
                    async with self._client.stream("POST", "chat", json=payload) as response:
                        if response.status_code == 429 and attempt < self.max_retries:
                            retry_delay = _retry_after(response.headers.get("Retry-After"), attempt)
                        elif response.status_code >= 500 and attempt < self.max_retries:
                            retry_delay = _retry_after(response.headers.get("Retry-After"), attempt)
                        else:
                            if response.is_error:
                                await response.aread()
                            if response.status_code == 429:
                                raise ProviderRateLimitError(self._error_message(response))
                            if response.is_error:
                                raise ProviderError(self._error_message(response))
                            async for line in response.aiter_lines():
                                if not line.startswith("data:"):
                                    continue
                                raw_data = line[5:].strip()
                                if not raw_data:
                                    continue
                                if raw_data == "[DONE]":
                                    return
                                try:
                                    data = json.loads(raw_data)
                                except json.JSONDecodeError as exc:
                                    raise ProviderError("Provider returned an invalid stream event") from exc
                                if not isinstance(data, dict):
                                    raise ProviderError("Provider returned an invalid stream event")
                                event_type = data.get("type")
                                if event_type == "error" or "error" in data:
                                    raise ProviderError(self._error_message(response, data))
                                if event_type == "content-delta":
                                    delta = data.get("delta") or {}
                                    text = ((delta.get("message") or {}).get("content") or {}).get("text", "")
                                    emitted = True
                                    yield {"id": data.get("id", ""), "object": "chat.completion.chunk", "created": int(datetime.now(timezone.utc).timestamp()), "model": payload["model"], "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
                                elif event_type == "message-end":
                                    delta = data.get("delta") or {}
                                    tokens = ((delta.get("usage") or {}).get("tokens") or {})
                                    chunk: dict[str, Any] = {
                                        "id": data.get("id", ""),
                                        "object": "chat.completion.chunk",
                                        "created": int(datetime.now(timezone.utc).timestamp()),
                                        "model": payload["model"],
                                        "choices": [{"index": 0, "delta": {}, "finish_reason": delta.get("finish_reason")}],
                                    }
                                    if tokens:
                                        in_t = int(tokens.get("input_tokens", 0) or 0)
                                        out_t = int(tokens.get("output_tokens", 0) or 0)
                                        chunk["usage"] = {"prompt_tokens": in_t, "completion_tokens": out_t, "total_tokens": in_t + out_t}
                                    emitted = True
                                    yield chunk
                    if retry_delay is not None:
                        await asyncio.sleep(retry_delay)
                        continue
                    return
                except httpx.HTTPError as exc:
                    if emitted or attempt >= self.max_retries or not isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
                        raise ProviderError(f"{self.definition.name} connection was interrupted. Try again or choose another provider.") from exc
                    await asyncio.sleep(_retry_after(None, attempt))
        return events()


def has_provider(provider_id: str) -> bool:
    from app.services.connector_service import load_connectors
    return provider_id == "builtin" or provider_id in PROVIDER_BY_ID or provider_id in load_connectors()["providers"]


def make_provider(provider_id: str, config: Settings = settings, *, transport: httpx.AsyncBaseTransport | None = None) -> OpenAICompatibleProvider:
    if provider_id == "builtin":
        from app.services.model_router import ModelPool
        return ModelPool(config, transport)
    definition = PROVIDER_BY_ID.get(provider_id)
    if definition is None:
        from app.services.connector_service import load_connectors
        connection = load_connectors()["providers"].get(provider_id)
        if connection is None:
            raise KeyError(provider_id)
        definition = ProviderDefinition(provider_id, connection["name"], "connector", connection["base_url"], None,
                                        "openai_compatible", "check_gateway_plan", "", "")
        raw_key = (connection.get("api_key") or "").strip() or None
        return OpenAICompatibleProvider(
            definition,
            raw_key,
            timeout=config.OPENAI_TIMEOUT,
            max_retries=config.OPENAI_MAX_RETRIES,
            transport=transport,
        )
    credential = getattr(config, definition.env_key) if definition.env_key else None
    api_key = credential.get_secret_value().strip() or None if credential else None
    account_id = getattr(config, definition.account_id_env) if definition.account_id_env else None
    from app.services.connector_service import load_connectors
    saved = load_connectors()["providers"].get(provider_id, {})
    saved_key = (saved.get("api_key") or "").strip()
    saved_account = (saved.get("account_id") or "").strip()
    api_key = saved_key or api_key
    account_id = saved_account or account_id
    provider_type = CohereProvider if definition.api_style == "native" else OpenAICompatibleProvider
    if provider_id == "openai" or provider_id in config.PROVIDER_URLS:
        from dataclasses import replace
        definition = replace(definition, base_url=config.PROVIDER_URLS.get(provider_id, config.OPENAI_BASE_URL))
    return provider_type(
        definition,
        api_key,
        account_id=account_id,
        timeout=config.OPENAI_TIMEOUT,
        max_retries=config.OPENAI_MAX_RETRIES,
        transport=transport,
    )
