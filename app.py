from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import sys
import threading
import time
import traceback
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from db import DB
from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field


APP_NAME = "api2anthropic"
APP_VERSION = "2.0.0"


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    proxy_host = os.getenv("PROXY_HOST", "0.0.0.0")
    proxy_port = int(os.getenv("PROXY_PORT", "8000"))
    proxy_api_key = os.getenv("PROXY_API_KEY", "")

    router_config_path = Path(os.getenv("ROUTER_CONFIG_PATH", "./router.json"))
    allow_model_override = env_bool("ALLOW_MODEL_OVERRIDE", False)
    verify_ssl = env_bool("VERIFY_SSL", True)
    request_timeout = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "300"))
    upstream_retry_attempts = int(os.getenv("UPSTREAM_RETRY_ATTEMPTS", "2"))
    upstream_retry_base_delay_seconds = float(os.getenv("UPSTREAM_RETRY_BASE_DELAY_SECONDS", "1"))
    response_context_limit_tokens = int(os.getenv("RESPONSE_CONTEXT_LIMIT_TOKENS", "24000"))
    response_keep_recent_messages = int(os.getenv("RESPONSE_KEEP_RECENT_MESSAGES", "8"))
    response_summary_max_output_tokens = int(os.getenv("RESPONSE_SUMMARY_MAX_OUTPUT_TOKENS", "1200"))

    upstream_url = os.getenv(
        "UPSTREAM_URL",
        "https://your-upstream-provider.example.com/api/v1/chat",
    )
    upstream_api_key = os.getenv("UPSTREAM_API_KEY", "")
    upstream_model = os.getenv("UPSTREAM_MODEL", "GPT-5.4")

    log_dir = Path(os.getenv("LOG_DIR", "./logs"))
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    redact_secrets = env_bool("REDACT_SECRETS", True)
    api_manager_db_path = Path(os.getenv("API_MANAGER_DB_PATH", "./data/apimanager.sqlite3"))
    breaker_failure_threshold = int(os.getenv("BREAKER_FAILURE_THRESHOLD", "5"))
    breaker_open_seconds = float(os.getenv("BREAKER_OPEN_SECONDS", "30"))
    usage_queue_size = int(os.getenv("USAGE_QUEUE_SIZE", "10000"))


settings = Settings()
settings.log_dir.mkdir(parents=True, exist_ok=True)


def configure_logging() -> logging.Logger:
    logger = logging.getLogger(APP_NAME)
    logger.setLevel(getattr(logging, settings.log_level, logging.INFO))
    logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    file_handler = RotatingFileHandler(
        settings.log_dir / "service.log",
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger


logger = configure_logging()
db = DB(settings.api_manager_db_path)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self.histograms: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(lambda: [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0])
        self.hist_counts: dict[tuple[str, tuple[tuple[str, str], ...]], list[int]] = defaultdict(lambda: [0] * 11)
        self.hist_sum: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self.gauges: dict[str, float] = defaultdict(float)

    @staticmethod
    def _norm_labels(labels: dict[str, Any] | None) -> tuple[tuple[str, str], ...]:
        if not labels:
            return tuple()
        return tuple(sorted((str(k), str(v)) for k, v in labels.items()))

    def inc(self, name: str, value: float = 1.0, labels: dict[str, Any] | None = None) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            self.counters[key] += value

    def observe(self, name: str, value: float, labels: dict[str, Any] | None = None) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            buckets = self.histograms[key]
            counts = self.hist_counts[key]
            for i, bound in enumerate(buckets):
                if value <= bound:
                    counts[i] += 1
            self.hist_sum[key] += value

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.gauges[name] = value

    @staticmethod
    def _labels_text(labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return ""
        inner = ",".join(f'{k}="{v}"' for k, v in labels)
        return "{" + inner + "}"

    def export_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), value in sorted(self.counters.items(), key=lambda item: (item[0][0], item[0][1])):
                lines.append(f"{name}{self._labels_text(labels)} {value}")
            for (name, labels), buckets in sorted(self.histograms.items(), key=lambda item: (item[0][0], item[0][1])):
                counts = self.hist_counts[(name, labels)]
                running = 0
                for i, bound in enumerate(buckets):
                    running += counts[i]
                    bucket_labels = dict(labels)
                    bucket_labels["le"] = str(bound)
                    lines.append(f"{name}_bucket{self._labels_text(tuple(sorted(bucket_labels.items())))} {running}")
                inf_labels = dict(labels)
                inf_labels["le"] = "+Inf"
                lines.append(f"{name}_bucket{self._labels_text(tuple(sorted(inf_labels.items())))} {running}")
                lines.append(f"{name}_sum{self._labels_text(labels)} {self.hist_sum[(name, labels)]}")
                lines.append(f"{name}_count{self._labels_text(labels)} {running}")
            for name, value in sorted(self.gauges.items()):
                lines.append(f"{name} {value}")
        return "\n".join(lines) + "\n"


@dataclass
class CircuitState:
    failures: int = 0
    open_until: float = 0.0
    last_error: str = ""

    def is_open(self) -> bool:
        return self.open_until > time.time()


metrics = Metrics()
provider_breakers: dict[str, CircuitState] = {}
usage_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(1, settings.usage_queue_size))
usage_worker_task: asyncio.Task[Any] | None = None


@dataclass
class ProviderConfig:
    name: str
    protocol: str
    endpoint: str
    mode: str = "native"
    api_key: str = ""
    api_keys: list[str] = field(default_factory=list)
    api_key_header: str | None = None
    api_key_prefix: str | None = None
    verify_ssl: bool | None = None
    timeout_seconds: float | None = None
    anthropic_version: str = "2023-06-01"
    extra_headers: dict[str, str] = field(default_factory=dict)


@dataclass
class RouteConfig:
    provider: str
    upstream_model: str


@dataclass
class RouterConfig:
    providers: dict[str, ProviderConfig]
    routes: dict[str, RouteConfig]
    default_route: RouteConfig | None = None


def redact(value: str) -> str:
    if not value:
        return value
    if not settings.redact_secrets:
        return value
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def parse_api_keys(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        normalized = value.replace("\r", "\n").replace(",", "\n")
        return [item.strip() for item in normalized.split("\n") if item.strip()]
    return []


def anthropic_error(message: str, error_type: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "type": "error",
            "error": {
                "type": error_type,
                "message": message,
            },
        },
    )


def openai_error(message: str, error_type: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
            }
        },
    )


def resolve_env_placeholders(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        return os.getenv(value[2:-1], "")
    if isinstance(value, list):
        return [resolve_env_placeholders(item) for item in value]
    if isinstance(value, dict):
        return {key: resolve_env_placeholders(item) for key, item in value.items()}
    return value


def load_router_config() -> RouterConfig:
    if settings.router_config_path.exists():
        config_data = json.loads(settings.router_config_path.read_text(encoding="utf-8"))
        config_data = resolve_env_placeholders(config_data)
        providers: dict[str, ProviderConfig] = {}
        for name, raw_provider in (config_data.get("providers") or {}).items():
            if not isinstance(raw_provider, dict):
                continue
            protocol = str(raw_provider.get("protocol", "openai")).strip().lower()
            endpoint = str(raw_provider.get("endpoint", "")).strip()
            mode = str(raw_provider.get("mode", "native")).strip().lower()
            if protocol not in {"openai", "anthropic"} or not endpoint:
                continue
            if mode not in {"native", "completion", "response"}:
                continue
            providers[name] = ProviderConfig(
                name=name,
                protocol=protocol,
                endpoint=endpoint,
                mode=mode,
                api_key=str(raw_provider.get("api_key", "")),
                api_keys=parse_api_keys(raw_provider.get("api_keys")),
                api_key_header=raw_provider.get("api_key_header"),
                api_key_prefix=raw_provider.get("api_key_prefix"),
                verify_ssl=raw_provider.get("verify_ssl"),
                timeout_seconds=raw_provider.get("timeout_seconds"),
                anthropic_version=str(raw_provider.get("anthropic_version", "2023-06-01")),
                extra_headers={
                    str(key): str(value)
                    for key, value in (raw_provider.get("extra_headers") or {}).items()
                },
            )

        routes: dict[str, RouteConfig] = {}
        for public_model, raw_route in (config_data.get("routes") or {}).items():
            if not isinstance(raw_route, dict):
                continue
            provider_name = str(raw_route.get("provider", "")).strip()
            upstream_model = str(raw_route.get("upstream_model", "")).strip()
            if provider_name and upstream_model and provider_name in providers:
                routes[public_model] = RouteConfig(
                    provider=provider_name,
                    upstream_model=upstream_model,
                )

        default_route: RouteConfig | None = None
        raw_default = config_data.get("default_route")
        if isinstance(raw_default, dict):
            provider_name = str(raw_default.get("provider", "")).strip()
            upstream_model = str(raw_default.get("upstream_model", "")).strip()
            if provider_name in providers and upstream_model:
                default_route = RouteConfig(provider=provider_name, upstream_model=upstream_model)

        if providers:
            return RouterConfig(providers=providers, routes=routes, default_route=default_route)

    legacy_provider = ProviderConfig(
        name="default",
        protocol="openai",
        endpoint=settings.upstream_url,
        mode="completion",
        api_key=settings.upstream_api_key,
        api_keys=parse_api_keys(settings.upstream_api_key),
    )
    legacy_route = RouteConfig(provider="default", upstream_model=settings.upstream_model)
    return RouterConfig(
        providers={"default": legacy_provider},
        routes={settings.upstream_model: legacy_route},
        default_route=legacy_route,
    )


router_config = load_router_config()


def resolve_route(requested_model: str) -> tuple[RouteConfig, ProviderConfig]:
    route = router_config.routes.get(requested_model)
    if route is None and settings.allow_model_override and router_config.default_route is not None:
        route = RouteConfig(
            provider=router_config.default_route.provider,
            upstream_model=requested_model,
        )
    if route is None:
        route = router_config.default_route
    if route is None:
        raise HTTPException(status_code=400, detail=f"no route configured for model '{requested_model}'")
    provider = router_config.providers.get(route.provider)
    if provider is None:
        raise HTTPException(status_code=500, detail=f"provider '{route.provider}' is not configured")
    return route, provider


async def usage_writer_worker() -> None:
    while True:
        event = await usage_queue.get()
        try:
            db.record_usage_event(**event)
        except Exception as exc:  # noqa: BLE001
            logger.error("usage.write_failed error=%s", str(exc))
            metrics.inc("usage_write_failures_total")
        finally:
            usage_queue.task_done()


def _breaker_state(provider_name: str) -> CircuitState:
    if provider_name not in provider_breakers:
        provider_breakers[provider_name] = CircuitState()
    return provider_breakers[provider_name]


def breaker_check(provider_name: str) -> None:
    state = _breaker_state(provider_name)
    if state.is_open():
        retry_after = max(1, int(state.open_until - time.time()))
        raise HTTPException(
            status_code=503,
            detail=f"provider '{provider_name}' temporarily unavailable (circuit open, retry in {retry_after}s)",
        )


def breaker_on_success(provider_name: str) -> None:
    state = _breaker_state(provider_name)
    state.failures = 0
    state.open_until = 0.0
    state.last_error = ""


def breaker_on_failure(provider_name: str, error_message: str) -> None:
    state = _breaker_state(provider_name)
    state.failures += 1
    state.last_error = error_message
    if state.failures >= settings.breaker_failure_threshold:
        state.open_until = time.time() + max(1.0, settings.breaker_open_seconds)
        metrics.inc("provider_circuit_open_total", labels={"provider": provider_name})


def extract_text_from_block_list(blocks: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for block in blocks:
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
        elif block_type == "tool_result":
            content = block.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                parts.append(extract_text_from_block_list(content))
            else:
                parts.append(json.dumps(content, ensure_ascii=False))
    return "\n".join(part for part in parts if part)


def normalize_system_prompt(system_value: Any) -> str | None:
    if system_value is None:
        return None
    if isinstance(system_value, str):
        return system_value
    if isinstance(system_value, list):
        parts: list[str] = []
        for item in system_value:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts) if parts else None
    return str(system_value)


def normalize_anthropic_content_to_list(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        normalized: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("type"), str):
                normalized.append(item)
        return normalized
    return [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]


def anthropic_image_block_to_openai_part(block: dict[str, Any]) -> dict[str, Any] | None:
    source = block.get("source")
    if not isinstance(source, dict):
        return None
    source_type = source.get("type")
    if source_type == "base64":
        media_type = source.get("media_type", "application/octet-stream")
        data = source.get("data", "")
        return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}}
    if source_type == "url":
        url = source.get("url")
        if isinstance(url, str):
            return {"type": "image_url", "image_url": {"url": url}}
    return None


def anthropic_message_to_openai_messages(message: dict[str, Any]) -> list[dict[str, Any]]:
    role = message.get("role", "user")
    content_blocks = normalize_anthropic_content_to_list(message.get("content"))
    output_messages: list[dict[str, Any]] = []

    text_and_media: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []

    for block in content_blocks:
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text", "")
            if isinstance(text, str):
                text_and_media.append({"type": "text", "text": text})
        elif block_type == "image":
            converted = anthropic_image_block_to_openai_part(block)
            if converted is not None:
                text_and_media.append(converted)
        elif block_type == "tool_use":
            tool_input = block.get("input", {})
            if not isinstance(tool_input, dict):
                tool_input = {"value": tool_input}
            tool_calls.append(
                {
                    "id": block.get("id") or f"call_{uuid.uuid4().hex}",
                    "type": "function",
                    "function": {
                        "name": block.get("name", "tool"),
                        "arguments": json.dumps(tool_input, ensure_ascii=False),
                    },
                }
            )
        elif block_type == "tool_result":
            tool_result_content = block.get("content")
            if isinstance(tool_result_content, list):
                tool_text = extract_text_from_block_list(tool_result_content)
            elif isinstance(tool_result_content, str):
                tool_text = tool_result_content
            else:
                tool_text = json.dumps(tool_result_content, ensure_ascii=False)
            tool_results.append(
                {
                    "role": "tool",
                    "tool_call_id": block.get("tool_use_id", ""),
                    "content": tool_text,
                }
            )

    if role == "assistant":
        assistant_message: dict[str, Any] = {"role": "assistant"}
        if text_and_media:
            if len(text_and_media) == 1 and text_and_media[0]["type"] == "text":
                assistant_message["content"] = text_and_media[0]["text"]
            else:
                assistant_message["content"] = text_and_media
        else:
            assistant_message["content"] = ""
        if tool_calls:
            assistant_message["tool_calls"] = tool_calls
        output_messages.append(assistant_message)
    else:
        if text_and_media:
            if len(text_and_media) == 1 and text_and_media[0]["type"] == "text":
                output_messages.append({"role": role, "content": text_and_media[0]["text"]})
            else:
                output_messages.append({"role": role, "content": text_and_media})
        output_messages.extend(tool_results)

    return output_messages


def anthropic_tools_to_openai(tools: Any) -> list[dict[str, Any]] | None:
    if not isinstance(tools, list):
        return None
    mapped: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = tool.get("name")
        if not isinstance(name, str):
            continue
        mapped.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
        )
    return mapped or None


def anthropic_tool_choice_to_openai(tool_choice: Any) -> Any:
    if not isinstance(tool_choice, dict):
        return None
    choice_type = tool_choice.get("type")
    if choice_type == "auto":
        return "auto"
    if choice_type == "any":
        return "required"
    if choice_type == "tool":
        name = tool_choice.get("name")
        if isinstance(name, str):
            return {"type": "function", "function": {"name": name}}
    return None


def sanitize_openai_message_sequence(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if not isinstance(message, dict):
            index += 1
            continue

        role = message.get("role")
        if role != "assistant":
            if role != "tool":
                sanitized.append(message)
            index += 1
            continue

        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            sanitized.append(message)
            index += 1
            continue

        following_tools: list[dict[str, Any]] = []
        tool_index = index + 1
        while tool_index < len(messages):
            next_message = messages[tool_index]
            if not isinstance(next_message, dict):
                break
            if next_message.get("role") != "tool":
                break
            following_tools.append(next_message)
            tool_index += 1

        provided_tool_ids = {
            str(tool_message.get("tool_call_id", ""))
            for tool_message in following_tools
            if isinstance(tool_message.get("tool_call_id", ""), str)
        }
        matched_tool_calls = [
            tool_call
            for tool_call in tool_calls
            if isinstance(tool_call, dict) and str(tool_call.get("id", "")) in provided_tool_ids
        ]

        assistant_message = dict(message)
        if matched_tool_calls:
            assistant_message["tool_calls"] = matched_tool_calls
            sanitized.append(assistant_message)
            matched_ids = {str(tool_call.get("id", "")) for tool_call in matched_tool_calls}
            for tool_message in following_tools:
                if str(tool_message.get("tool_call_id", "")) in matched_ids:
                    sanitized.append(tool_message)
        else:
            assistant_message.pop("tool_calls", None)
            content = assistant_message.get("content")
            if isinstance(content, str) and content:
                sanitized.append(assistant_message)
            elif isinstance(content, list) and content:
                sanitized.append(assistant_message)

        index = tool_index

    return sanitized


def flatten_openai_messages_to_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        role = str(message.get("role", "user"))
        content = message.get("content", "")
        if isinstance(content, list):
            text_fragments: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    text_fragments.append(item["text"])
            content_text = "\n".join(fragment for fragment in text_fragments if fragment)
        elif isinstance(content, str):
            content_text = content
        else:
            content_text = json.dumps(content, ensure_ascii=False)
        if content_text:
            parts.append(f"{role}: {content_text}")
    return "\n\n".join(parts)


def flatten_anthropic_messages_to_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        role = str(message.get("role", "user"))
        content_blocks = normalize_anthropic_content_to_list(message.get("content"))
        text_parts: list[str] = []
        for block in content_blocks:
            block_type = block.get("type")
            if block_type == "text" and isinstance(block.get("text"), str):
                text_parts.append(block["text"])
            elif block_type == "tool_result":
                content = block.get("content", "")
                if isinstance(content, str):
                    text_parts.append(content)
                else:
                    text_parts.append(json.dumps(content, ensure_ascii=False))
            elif block_type == "tool_use":
                tool_name = block.get("name", "tool")
                text_parts.append(f"[tool_use:{tool_name}] {json.dumps(block.get('input', {}), ensure_ascii=False)}")
        combined = "\n".join(part for part in text_parts if part)
        if combined:
            parts.append(f"{role}: {combined}")
    return "\n\n".join(parts)


def anthropic_messages_to_segments(messages: list[dict[str, Any]]) -> list[str]:
    segments: list[str] = []
    for message in messages:
        role = str(message.get("role", "user"))
        content_blocks = normalize_anthropic_content_to_list(message.get("content"))
        text_parts: list[str] = []
        for block in content_blocks:
            block_type = block.get("type")
            if block_type == "text" and isinstance(block.get("text"), str):
                text_parts.append(block["text"])
            elif block_type == "tool_result":
                content = block.get("content", "")
                if isinstance(content, str):
                    text_parts.append(content)
                else:
                    text_parts.append(json.dumps(content, ensure_ascii=False))
            elif block_type == "tool_use":
                tool_name = block.get("name", "tool")
                text_parts.append(f"[tool_use:{tool_name}] {json.dumps(block.get('input', {}), ensure_ascii=False)}")
        combined = "\n".join(part for part in text_parts if part)
        if combined:
            segments.append(f"{role}: {combined}")
    return segments


def openai_messages_to_segments(messages: list[dict[str, Any]]) -> tuple[str | None, list[str]]:
    system_parts: list[str] = []
    segments: list[str] = []
    for raw_message in messages:
        if not isinstance(raw_message, dict):
            continue
        system_text, converted_message = openai_message_to_anthropic_message(raw_message)
        if system_text:
            system_parts.append(system_text)
        if converted_message:
            segments.extend(anthropic_messages_to_segments([converted_message]))
    system_prompt = "\n".join(part for part in system_parts if part) or None
    return system_prompt, segments


def render_response_input(summary_text: str | None, segments: list[str]) -> str:
    parts: list[str] = []
    if summary_text:
        parts.append("Summary of earlier conversation:\n" + summary_text)
    if segments:
        parts.append("Recent conversation:\n" + "\n\n".join(segments))
    return "\n\n".join(parts)


def openai_content_to_anthropic_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]

    blocks: list[dict[str, Any]] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        part_type = item.get("type")
        if part_type == "text" and isinstance(item.get("text"), str):
            blocks.append({"type": "text", "text": item["text"]})
        elif part_type == "image_url":
            image_url = item.get("image_url")
            if isinstance(image_url, str):
                blocks.append({"type": "image", "source": {"type": "url", "url": image_url}})
            elif isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
                blocks.append(
                    {"type": "image", "source": {"type": "url", "url": image_url["url"]}}
                )
    return blocks or [{"type": "text", "text": ""}]


def openai_message_to_anthropic_message(message: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    role = str(message.get("role", "user"))
    if role == "system":
        content = message.get("content", "")
        if isinstance(content, str):
            return content, None
        return extract_text_from_block_list(openai_content_to_anthropic_blocks(content)), None

    if role == "tool":
        tool_call_id = str(message.get("tool_call_id", ""))
        content = message.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return None, {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_call_id,
                    "content": content,
                }
            ],
        }

    blocks = openai_content_to_anthropic_blocks(message.get("content", ""))
    if role == "assistant":
        tool_calls = message.get("tool_calls") or []
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            function_info = tool_call.get("function") or {}
            blocks.append(
                {
                    "type": "tool_use",
                    "id": tool_call.get("id") or f"toolu_{uuid.uuid4().hex}",
                    "name": function_info.get("name", "tool"),
                    "input": parse_tool_arguments(function_info.get("arguments", "")),
                }
            )
        return None, {"role": "assistant", "content": blocks}

    return None, {"role": role, "content": blocks}


def openai_tools_to_anthropic(tools: Any) -> list[dict[str, Any]] | None:
    if not isinstance(tools, list):
        return None
    mapped: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function_info = tool.get("function")
        if not isinstance(function_info, dict):
            continue
        name = function_info.get("name")
        if not isinstance(name, str):
            continue
        mapped.append(
            {
                "name": name,
                "description": function_info.get("description", ""),
                "input_schema": function_info.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return mapped or None


def openai_tool_choice_to_anthropic(tool_choice: Any) -> Any:
    if tool_choice == "auto":
        return {"type": "auto"}
    if tool_choice == "required":
        return {"type": "any"}
    if isinstance(tool_choice, dict):
        function_info = tool_choice.get("function")
        if isinstance(function_info, dict) and isinstance(function_info.get("name"), str):
            return {"type": "tool", "name": function_info["name"]}
    return None


def build_openai_payload_from_anthropic(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    upstream_messages: list[dict[str, Any]] = []
    system_prompt = normalize_system_prompt(request_json.get("system"))
    if system_prompt:
        upstream_messages.append({"role": "system", "content": system_prompt})

    for message in request_json.get("messages", []):
        if isinstance(message, dict):
            upstream_messages.extend(anthropic_message_to_openai_messages(message))
    upstream_messages = sanitize_openai_message_sequence(upstream_messages)

    payload: dict[str, Any] = {
        "stream": False,
        "model": upstream_model,
        "messages": upstream_messages,
    }
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    if "top_p" in request_json:
        payload["top_p"] = request_json["top_p"]
    if "max_tokens" in request_json:
        payload["max_completion_tokens"] = request_json["max_tokens"]
    if "stop_sequences" in request_json and isinstance(request_json["stop_sequences"], list):
        payload["stop"] = request_json["stop_sequences"]
    upstream_tools = anthropic_tools_to_openai(request_json.get("tools"))
    if upstream_tools:
        payload["tools"] = upstream_tools
    upstream_tool_choice = anthropic_tool_choice_to_openai(request_json.get("tool_choice"))
    if upstream_tool_choice is not None:
        payload["tool_choice"] = upstream_tool_choice
    return payload


def build_response_payload_from_anthropic(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    system_prompt = normalize_system_prompt(request_json.get("system"))
    payload: dict[str, Any] = {
        "model": upstream_model,
        "input": flatten_anthropic_messages_to_text(request_json.get("messages", [])),
        "stream": False,
    }
    if system_prompt:
        payload["instructions"] = system_prompt
    if "max_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_tokens"]
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    return payload


def build_anthropic_payload_from_anthropic(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": upstream_model,
        "messages": request_json.get("messages", []),
        "stream": False,
    }
    for key in ["system", "max_tokens", "temperature", "top_p", "top_k", "metadata", "tools", "tool_choice"]:
        if key in request_json:
            payload[key] = request_json[key]
    if "stop_sequences" in request_json:
        payload["stop_sequences"] = request_json["stop_sequences"]
    return payload


def build_openai_payload_from_openai(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    payload = dict(request_json)
    payload["model"] = upstream_model
    payload["stream"] = False
    if "max_completion_tokens" not in payload and "max_tokens" in payload:
        payload["max_completion_tokens"] = payload["max_tokens"]
    payload.pop("max_tokens", None)
    if isinstance(payload.get("messages"), list):
        payload["messages"] = sanitize_openai_message_sequence(payload["messages"])
    return payload


def build_anthropic_payload_from_openai(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for raw_message in request_json.get("messages", []):
        if not isinstance(raw_message, dict):
            continue
        system_text, converted_message = openai_message_to_anthropic_message(raw_message)
        if system_text:
            system_parts.append(system_text)
        if converted_message:
            messages.append(converted_message)

    payload: dict[str, Any] = {
        "model": upstream_model,
        "messages": messages,
        "stream": False,
        "max_tokens": int(request_json.get("max_completion_tokens") or request_json.get("max_tokens") or 1024),
    }
    if system_parts:
        payload["system"] = "\n".join(part for part in system_parts if part)
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    if "top_p" in request_json:
        payload["top_p"] = request_json["top_p"]
    if "stop" in request_json:
        payload["stop_sequences"] = request_json["stop"]
    upstream_tools = openai_tools_to_anthropic(request_json.get("tools"))
    if upstream_tools:
        payload["tools"] = upstream_tools
    upstream_tool_choice = openai_tool_choice_to_anthropic(request_json.get("tool_choice"))
    if upstream_tool_choice is not None:
        payload["tool_choice"] = upstream_tool_choice
    return payload


def build_response_payload_from_openai(
    request_json: dict[str, Any],
    upstream_model: str,
) -> dict[str, Any]:
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for raw_message in request_json.get("messages", []):
        if not isinstance(raw_message, dict):
            continue
        system_text, converted_message = openai_message_to_anthropic_message(raw_message)
        if system_text:
            system_parts.append(system_text)
        if converted_message:
            messages.append(converted_message)
    payload: dict[str, Any] = {
        "model": upstream_model,
        "input": flatten_anthropic_messages_to_text(messages),
        "stream": False,
    }
    if system_parts:
        payload["instructions"] = "\n".join(part for part in system_parts if part)
    if "max_completion_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_completion_tokens"]
    elif "max_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_tokens"]
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    return payload


def normalize_openai_completion_prompt(prompt: Any) -> str:
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        parts: list[str] = []
        for item in prompt:
            if isinstance(item, str):
                parts.append(item)
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(parts)
    if prompt is None:
        return ""
    return json.dumps(prompt, ensure_ascii=False)


def completion_request_to_chat_request(request_json: dict[str, Any]) -> dict[str, Any]:
    prompt_text = normalize_openai_completion_prompt(request_json.get("prompt", ""))
    chat_request: dict[str, Any] = {
        "model": request_json.get("model", ""),
        "messages": [{"role": "user", "content": prompt_text}],
        "stream": bool(request_json.get("stream", False)),
    }
    if "max_tokens" in request_json:
        chat_request["max_tokens"] = request_json["max_tokens"]
    if "temperature" in request_json:
        chat_request["temperature"] = request_json["temperature"]
    if "top_p" in request_json:
        chat_request["top_p"] = request_json["top_p"]
    if "stop" in request_json:
        stop_value = request_json["stop"]
        if isinstance(stop_value, list):
            chat_request["stop"] = stop_value
        elif isinstance(stop_value, str):
            chat_request["stop"] = [stop_value]
    if isinstance(request_json.get("suffix"), str) and request_json["suffix"]:
        chat_request["messages"].insert(
            0,
            {
                "role": "system",
                "content": (
                    "Complete the user's prompt and stop naturally before this suffix if possible:\n"
                    f"{request_json['suffix']}"
                ),
            },
        )
    return chat_request


def parse_tool_arguments(arguments: str) -> dict[str, Any]:
    if not arguments:
        return {}
    try:
        parsed = json.loads(arguments)
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    except json.JSONDecodeError:
        return {"raw": arguments}


def map_openai_finish_reason_to_anthropic_stop_reason(
    finish_reason: str | None,
    has_tool_calls: bool,
) -> str | None:
    if has_tool_calls:
        return "tool_use"
    mapping = {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
        "content_filter": "end_turn",
    }
    return mapping.get(finish_reason or "", "end_turn")


def map_anthropic_stop_reason_to_openai_finish_reason(stop_reason: str | None) -> str | None:
    mapping = {
        "end_turn": "stop",
        "max_tokens": "length",
        "tool_use": "tool_calls",
    }
    return mapping.get(stop_reason or "", "stop")


def openai_response_to_anthropic_message(
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    choices = upstream_json.get("choices") or []
    if not choices:
        raise ValueError("Upstream response has no choices")

    first_choice = choices[0]
    message = first_choice.get("message") or {}
    finish_reason = first_choice.get("finish_reason")
    tool_calls = message.get("tool_calls") or []
    content_blocks: list[dict[str, Any]] = []

    content = message.get("content")
    if isinstance(content, str) and content:
        content_blocks.append({"type": "text", "text": content})
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                content_blocks.append({"type": "text", "text": item["text"]})

    for tool_call in tool_calls:
        if not isinstance(tool_call, dict):
            continue
        function_info = tool_call.get("function") or {}
        content_blocks.append(
            {
                "type": "tool_use",
                "id": tool_call.get("id") or f"toolu_{uuid.uuid4().hex}",
                "name": function_info.get("name", "tool"),
                "input": parse_tool_arguments(function_info.get("arguments", "")),
            }
        )

    if not content_blocks:
        content_blocks.append({"type": "text", "text": ""})

    usage = upstream_json.get("usage") or {}
    has_tool_calls = len(tool_calls) > 0
    return {
        "id": f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": response_model,
        "content": content_blocks,
        "stop_reason": map_openai_finish_reason_to_anthropic_stop_reason(finish_reason, has_tool_calls),
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "output_tokens": int(usage.get("completion_tokens", 0) or 0),
        },
    }


def anthropic_response_to_anthropic_message(
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    return {
        "id": upstream_json.get("id", f"msg_{uuid.uuid4().hex}"),
        "type": "message",
        "role": upstream_json.get("role", "assistant"),
        "model": response_model,
        "content": upstream_json.get("content", [{"type": "text", "text": ""}]),
        "stop_reason": upstream_json.get("stop_reason"),
        "stop_sequence": upstream_json.get("stop_sequence"),
        "usage": {
            "input_tokens": int((upstream_json.get("usage") or {}).get("input_tokens", 0) or 0),
            "output_tokens": int((upstream_json.get("usage") or {}).get("output_tokens", 0) or 0),
        },
    }


def extract_response_api_text(upstream_json: dict[str, Any]) -> str:
    output = upstream_json.get("output")
    if isinstance(output, list):
        parts: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            for content in item.get("content") or []:
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    parts.append(content["text"])
        return "".join(parts)
    data = upstream_json.get("data")
    if isinstance(data, dict) and isinstance(data.get("response"), str):
        return data["response"]
    return ""


def response_api_to_anthropic_message(
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    text = extract_response_api_text(upstream_json)
    usage = upstream_json.get("usage")
    if not isinstance(usage, dict):
        usage = (upstream_json.get("data") or {}).get("usage") or {}
    return {
        "id": upstream_json.get("id", f"msg_{uuid.uuid4().hex}"),
        "type": "message",
        "role": "assistant",
        "model": response_model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0),
            "output_tokens": int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0),
        },
    }


def anthropic_message_to_openai_response(
    anthropic_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    content_blocks = anthropic_json.get("content") or []
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in content_blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": block.get("id") or f"call_{uuid.uuid4().hex}",
                    "type": "function",
                    "function": {
                        "name": block.get("name", "tool"),
                        "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                    },
                }
            )

    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
    if tool_calls:
        message["tool_calls"] = tool_calls

    usage = anthropic_json.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens", 0) or 0)
    completion_tokens = int(usage.get("output_tokens", 0) or 0)
    return {
        "id": f"chatcmpl_{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": response_model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": map_anthropic_stop_reason_to_openai_finish_reason(
                    anthropic_json.get("stop_reason")
                ),
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def response_api_to_openai_response(
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    text = extract_response_api_text(upstream_json)
    usage = upstream_json.get("usage")
    if not isinstance(usage, dict):
        usage = (upstream_json.get("data") or {}).get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
    completion_tokens = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
    return {
        "id": upstream_json.get("id", f"chatcmpl_{uuid.uuid4().hex}"),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": response_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def openai_chat_response_to_completion_response(
    openai_response: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    choice = (openai_response.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = ""
    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text_parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                text_parts.append(item["text"])
        text = "".join(text_parts)
    usage = openai_response.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
    completion_tokens = int(usage.get("completion_tokens", 0) or 0)
    return {
        "id": openai_response.get("id", f"cmpl_{uuid.uuid4().hex}"),
        "object": "text_completion",
        "created": int(openai_response.get("created", time.time())),
        "model": response_model,
        "choices": [
            {
                "text": text,
                "index": 0,
                "logprobs": None,
                "finish_reason": choice.get("finish_reason", "stop"),
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


async def openai_completion_stream_from_final_response(
    final_response: dict[str, Any],
) -> AsyncIterator[str]:
    choice = (final_response.get("choices") or [{}])[0]
    created = final_response.get("created", int(time.time()))
    base_chunk = {
        "id": final_response.get("id", f"cmpl_{uuid.uuid4().hex}"),
        "object": "text_completion",
        "created": created,
        "model": final_response.get("model", ""),
    }
    text = ""
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text_parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                text_parts.append(item["text"])
        text = "".join(text_parts)
    yield f"data: {json_dumps({**base_chunk, 'choices': [{'text': text, 'index': 0, 'logprobs': None, 'finish_reason': None}]})}\n\n"
    yield f"data: {json_dumps({**base_chunk, 'choices': [{'text': '', 'index': 0, 'logprobs': None, 'finish_reason': choice.get('finish_reason', 'stop')}]})}\n\n"
    yield "data: [DONE]\n\n"


def estimate_input_tokens(request_json: dict[str, Any]) -> int:
    serialized = json.dumps(request_json, ensure_ascii=False)
    return max(1, math.ceil(len(serialized) / 4))


def usage_from_response(client_protocol: str, response_json: dict[str, Any]) -> tuple[int, int]:
    usage = response_json.get("usage") or {}
    if not isinstance(usage, dict):
        return 0, 0
    if client_protocol == "anthropic":
        return int(usage.get("input_tokens", 0) or 0), int(usage.get("output_tokens", 0) or 0)
    return int(usage.get("prompt_tokens", 0) or 0), int(usage.get("completion_tokens", 0) or 0)


def record_request_usage(
    request: Request,
    auth_ctx: dict[str, Any],
    provider_name: str,
    upstream_key_info: dict[str, Any] | None,
    response_model: str,
    client_protocol: str,
    response_json: dict[str, Any],
) -> None:
    input_tokens, output_tokens = usage_from_response(client_protocol, response_json)
    usage = db.compute_usage_cost(response_model, input_tokens, output_tokens)
    upstream_key_id = None
    upstream_key_label = None
    if upstream_key_info:
        key_id = upstream_key_info.get("id")
        if isinstance(key_id, int):
            upstream_key_id = key_id
        upstream_key_label = str(upstream_key_info.get("label") or "")
    event = {
        "request_id": str(getattr(request.state, "request_id", uuid.uuid4().hex[:12])),
        "user_id": int(auth_ctx["user_id"]),
        "user_name": str(auth_ctx["user_name"]),
        "proxy_key_id": int(auth_ctx["proxy_key_id"]),
        "proxy_key_prefix": str(auth_ctx["proxy_key_prefix"]),
        "provider_name": provider_name,
        "upstream_key_id": upstream_key_id,
        "upstream_key_label": upstream_key_label,
        "model": response_model,
        "client_protocol": client_protocol,
        "ip": str(getattr(request.state, "client_ip", "unknown")),
        "usage": usage,
    }
    try:
        usage_queue.put_nowait(event)
        metrics.inc("usage_events_enqueued_total")
    except asyncio.QueueFull:
        metrics.inc("usage_events_queue_full_total")
        db.record_usage_event(**event)


def sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json_dumps(data)}\n\n"


async def anthropic_stream_from_final_message(final_message: dict[str, Any]) -> AsyncIterator[str]:
    usage = final_message.get("usage") or {}
    message_start = {
        "type": "message_start",
        "message": {
            "id": final_message["id"],
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": final_message["model"],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": usage.get("input_tokens", 0),
                "output_tokens": 0,
            },
        },
    }
    yield sse_event("message_start", message_start)

    blocks = final_message.get("content") or []
    for index, block in enumerate(blocks):
        yield sse_event(
            "content_block_start",
            {"type": "content_block_start", "index": index, "content_block": block},
        )
        if block.get("type") == "text":
            yield sse_event(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "text_delta", "text": block.get("text", "")},
                },
            )
        elif block.get("type") == "tool_use":
            input_json = json.dumps(block.get("input", {}), ensure_ascii=False)
            yield sse_event(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "input_json_delta", "partial_json": input_json},
                },
            )
        yield sse_event("content_block_stop", {"type": "content_block_stop", "index": index})

    yield sse_event(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": final_message.get("stop_reason"),
                "stop_sequence": final_message.get("stop_sequence"),
            },
            "usage": {"output_tokens": usage.get("output_tokens", 0)},
        },
    )
    yield sse_event("message_stop", {"type": "message_stop"})


async def openai_stream_from_final_response(final_response: dict[str, Any]) -> AsyncIterator[str]:
    choice = (final_response.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    created = final_response.get("created", int(time.time()))
    base_chunk = {
        "id": final_response.get("id", f"chatcmpl_{uuid.uuid4().hex}"),
        "object": "chat.completion.chunk",
        "created": created,
        "model": final_response.get("model", ""),
    }
    yield f"data: {json_dumps({**base_chunk, 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]})}\n\n"

    content = message.get("content")
    if isinstance(content, str) and content:
        yield f"data: {json_dumps({**base_chunk, 'choices': [{'index': 0, 'delta': {'content': content}, 'finish_reason': None}]})}\n\n"

    for index, tool_call in enumerate(message.get("tool_calls") or []):
        yield f"data: {json_dumps({**base_chunk, 'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': index, 'id': tool_call.get('id'), 'type': 'function', 'function': tool_call.get('function', {})}]}, 'finish_reason': None}]})}\n\n"

    yield f"data: {json_dumps({**base_chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': choice.get('finish_reason', 'stop')}]})}\n\n"
    yield "data: [DONE]\n\n"


class CountTokensResponse(BaseModel):
    input_tokens: int = Field(..., ge=0)


app = FastAPI(title=APP_NAME, version=APP_VERSION)


@app.on_event("startup")
async def startup_event() -> None:
    global usage_worker_task
    logger.info(
        "starting service version=%s router_config=%s providers=%s routes=%s proxy_api_key=%s",
        APP_VERSION,
        str(settings.router_config_path),
        list(router_config.providers.keys()),
        list(router_config.routes.keys()),
        redact(settings.proxy_api_key),
    )
    for provider in router_config.providers.values():
        logger.info(
            "provider.loaded name=%s protocol=%s mode=%s endpoint=%s api_key=%s",
            provider.name,
            provider.protocol,
            provider.mode,
            provider.endpoint,
            redact(provider.api_key),
        )
        if provider.api_key:
            db.upsert_upstream_key_if_missing(provider.name, provider.api_key, label="bootstrap:api_key")
        for key in provider.api_keys:
            db.upsert_upstream_key_if_missing(provider.name, key, label="bootstrap:api_keys")
    usage_worker_task = asyncio.create_task(usage_writer_worker())


@app.on_event("shutdown")
async def shutdown_event() -> None:
    global usage_worker_task
    if usage_worker_task is not None:
        usage_worker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await usage_worker_task
        usage_worker_task = None


def extract_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    x_real_ip = request.headers.get("x-real-ip", "").strip()
    if x_real_ip:
        return x_real_ip
    if request.client and request.client.host:
        return str(request.client.host)
    return "unknown"


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.perf_counter()
    request_id = uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    request.state.client_ip = extract_client_ip(request)
    if db.is_ip_banned(request.state.client_ip):
        metrics.inc("http_requests_total", labels={"path": request.url.path, "method": request.method, "status": "403"})
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"error": {"message": "ip is banned", "type": "forbidden"}},
        )
    raw_body = await request.body()
    request_body_preview = raw_body.decode("utf-8", errors="replace")
    logger.info(
        "request.start id=%s method=%s path=%s headers=%s body=%s",
        request_id,
        request.method,
        request.url.path,
        {
            "x-api-key": redact(request.headers.get("x-api-key", "")),
            "anthropic-version": request.headers.get("anthropic-version", ""),
            "user-agent": request.headers.get("user-agent", ""),
            "ip": request.state.client_ip,
        },
        request_body_preview[:1200],
    )

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": raw_body, "more_body": False}

    request = Request(request.scope, receive)
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        duration = time.perf_counter() - started
        metrics.inc("http_requests_total", labels={"path": request.url.path, "method": request.method, "status": "500"})
        metrics.observe("http_request_duration_seconds", duration, labels={"path": request.url.path, "method": request.method})
        logger.error(
            "request.error id=%s type=%s detail=%s traceback=%s",
            request_id,
            exc.__class__.__name__,
            str(exc),
            traceback.format_exc(),
        )
        return anthropic_error("Internal proxy error", "api_error", 500)

    logger.info(
        "request.end id=%s status=%s duration_ms=%.2f content_type=%s",
        request_id,
        response.status_code,
        (time.perf_counter() - started) * 1000.0,
        response.headers.get("content-type", ""),
    )
    duration = time.perf_counter() - started
    metrics.inc(
        "http_requests_total",
        labels={"path": request.url.path, "method": request.method, "status": str(response.status_code)},
    )
    metrics.observe("http_request_duration_seconds", duration, labels={"path": request.url.path, "method": request.method})
    metrics.set_gauge("usage_queue_size", float(usage_queue.qsize()))
    response.headers["x-request-id"] = request_id
    return response


def validate_proxy_api_key(x_api_key: str | None, authorization: str | None) -> dict[str, Any]:
    provided = x_api_key or ""
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing proxy api key",
        )
    row = db.validate_proxy_key(provided)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid proxy api key",
        )
    return {
        "user_id": int(row["user_id"]),
        "user_name": str(row["user_name"]),
        "proxy_key_id": int(row["key_id"]),
        "proxy_key_prefix": str(row["key_prefix"]),
    }


def build_provider_headers(provider: ProviderConfig, api_key: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    header_name = provider.api_key_header
    header_prefix = provider.api_key_prefix
    effective_api_key = api_key if api_key is not None else provider.api_key
    if provider.protocol == "anthropic":
        if header_name is None:
            header_name = "x-api-key"
        if header_prefix is None:
            header_prefix = ""
        if effective_api_key:
            headers[header_name] = f"{header_prefix}{effective_api_key}"
        headers["anthropic-version"] = provider.anthropic_version
    else:
        if header_name is None:
            header_name = "Authorization"
        if header_prefix is None:
            header_prefix = "Bearer "
        if effective_api_key:
            headers[header_name] = f"{header_prefix}{effective_api_key}"
    headers.update(provider.extra_headers)
    return headers


def get_provider_api_keys(provider: ProviderConfig) -> list[dict[str, Any]]:
    rows = db.get_active_upstream_keys(provider.name)
    keys: list[dict[str, Any]] = []
    for row in rows:
        api_key = str(row["api_key"] or "")
        if not api_key:
            continue
        keys.append(
            {
                "id": int(row["id"]),
                "api_key": api_key,
                "label": str(row["label"] or ""),
            }
        )
    if keys:
        return keys

    # Fallback for first boot before keys are imported into DB.
    fallback_keys = list(provider.api_keys)
    if provider.api_key and provider.api_key not in fallback_keys:
        fallback_keys.insert(0, provider.api_key)
    return [{"id": None, "api_key": key, "label": "fallback"} for key in fallback_keys if key]


def extract_error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()
        message = payload.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        result = payload.get("result")
        if isinstance(result, dict):
            nested = extract_error_message(result)
            if nested:
                return nested
    if isinstance(payload, str):
        return payload.strip()
    return ""


def is_rate_limit_error(status_code: int, payload: Any, text: str) -> bool:
    if status_code == 429:
        return True
    combined = " ".join(
        part for part in [extract_error_message(payload), text] if isinstance(part, str) and part.strip()
    ).lower()
    markers = (
        "rate limit",
        "too many requests",
        "quota exceeded",
        "exceeded your current quota",
        "user api key rate limit exceeded",
    )
    return any(marker in combined for marker in markers)


def is_auth_error(status_code: int, payload: Any, text: str) -> bool:
    if status_code in {401, 403}:
        return True
    combined = " ".join(
        part for part in [extract_error_message(payload), text] if isinstance(part, str) and part.strip()
    ).lower()
    markers = (
        "invalid api key",
        "incorrect api key",
        "token失效",
        "request not allowed",
        "forbidden",
        "unauthorized",
    )
    return any(marker in combined for marker in markers)


async def call_provider(
    provider: ProviderConfig,
    upstream_payload: dict[str, Any],
    request_id: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    breaker_check(provider.name)
    verify_ssl = settings.verify_ssl if provider.verify_ssl is None else bool(provider.verify_ssl)
    timeout_seconds = settings.request_timeout if provider.timeout_seconds is None else float(provider.timeout_seconds)
    api_keys = get_provider_api_keys(provider)
    if not api_keys:
        api_keys = [{"id": None, "api_key": "", "label": ""}]
    max_attempts = max(1, settings.upstream_retry_attempts + 1)
    timeout = httpx.Timeout(timeout_seconds)
    async with httpx.AsyncClient(timeout=timeout, verify=verify_ssl, trust_env=False) as client:
        last_status_code = 502
        last_message = f"{provider.name} upstream request failed"
        for attempt in range(max_attempts):
            key_index = attempt % len(api_keys)
            key_info = api_keys[key_index]
            key_value = str(key_info.get("api_key") or "")
            headers = build_provider_headers(provider, api_key=key_value)
            logger.info(
                "upstream.request id=%s provider=%s protocol=%s mode=%s url=%s attempt=%s/%s key_index=%s payload=%s",
                request_id,
                provider.name,
                provider.protocol,
                provider.mode,
                provider.endpoint,
                attempt + 1,
                max_attempts,
                key_index + 1,
                json_dumps(upstream_payload)[:4000],
            )
            started = time.perf_counter()
            try:
                response = await client.post(provider.endpoint, headers=headers, json=upstream_payload)
            except httpx.HTTPError as exc:
                metrics.inc("upstream_requests_total", labels={"provider": provider.name, "result": "transport_error"})
                metrics.observe(
                    "upstream_request_duration_seconds",
                    time.perf_counter() - started,
                    labels={"provider": provider.name},
                )
                last_status_code = 502
                last_message = f"{provider.name} upstream transport error: {exc}"
                if attempt + 1 < max_attempts:
                    delay_seconds = settings.upstream_retry_base_delay_seconds * (2**attempt)
                    logger.warning(
                        "upstream.retry id=%s provider=%s reason=transport_error attempt=%s/%s next_delay=%ss error=%s",
                        request_id,
                        provider.name,
                        attempt + 1,
                        max_attempts,
                        delay_seconds,
                        str(exc),
                    )
                    await asyncio.sleep(delay_seconds)
                    continue
                breaker_on_failure(provider.name, str(exc))
                raise HTTPException(status_code=502, detail=last_message) from exc

            response_text = response.text
            metrics.observe(
                "upstream_request_duration_seconds",
                time.perf_counter() - started,
                labels={"provider": provider.name},
            )
            logger.info(
                "upstream.response id=%s provider=%s status=%s attempt=%s/%s key_index=%s body=%s",
                request_id,
                provider.name,
                response.status_code,
                attempt + 1,
                max_attempts,
                key_index + 1,
                response_text[:4000],
            )
            try:
                parsed = response.json()
            except json.JSONDecodeError:
                parsed = None

            if response.status_code < 400 and parsed is not None:
                if isinstance(parsed, dict) and parsed.get("type") == "error":
                    metrics.inc("upstream_requests_total", labels={"provider": provider.name, "result": "logical_error"})
                    last_status_code = 429 if is_rate_limit_error(response.status_code, parsed, response_text) else 502
                    last_message = json.dumps(parsed, ensure_ascii=False)
                elif isinstance(parsed, dict) and parsed.get("error"):
                    metrics.inc("upstream_requests_total", labels={"provider": provider.name, "result": "logical_error"})
                    last_status_code = 429 if is_rate_limit_error(response.status_code, parsed, response_text) else 502
                    last_message = json.dumps(parsed["error"], ensure_ascii=False)
                elif isinstance(parsed, dict) and parsed.get("success") is False:
                    metrics.inc("upstream_requests_total", labels={"provider": provider.name, "result": "logical_error"})
                    last_status_code = 429 if is_rate_limit_error(response.status_code, parsed, response_text) else 502
                    last_message = parsed.get("message") or json.dumps(parsed, ensure_ascii=False)
                else:
                    breaker_on_success(provider.name)
                    metrics.inc("upstream_requests_total", labels={"provider": provider.name, "result": "success"})
                    return parsed, key_info
            elif response.status_code >= 400:
                metrics.inc(
                    "upstream_requests_total",
                    labels={"provider": provider.name, "result": f"http_{response.status_code}"},
                )
                if is_rate_limit_error(response.status_code, parsed, response_text):
                    last_status_code = 429
                    last_message = (
                        f"{provider.name} upstream rate limited after {attempt + 1} attempt(s): "
                        f"{extract_error_message(parsed) or response_text[:500]}"
                    )
                elif is_auth_error(response.status_code, parsed, response_text):
                    last_status_code = 502
                    last_message = (
                        f"{provider.name} upstream authentication failed on key {key_index + 1}/{len(api_keys)}: "
                        f"{extract_error_message(parsed) or response_text[:500]}"
                    )
                else:
                    breaker_on_failure(provider.name, f"http_{response.status_code}")
                    raise HTTPException(
                        status_code=502,
                        detail=f"{provider.name} returned HTTP {response.status_code}: {response_text[:500]}",
                    )
            else:
                breaker_on_failure(provider.name, "invalid_json")
                raise HTTPException(status_code=502, detail=f"{provider.name} returned invalid JSON")

            if last_status_code == 429 and attempt + 1 < max_attempts:
                delay_seconds = settings.upstream_retry_base_delay_seconds * (2**attempt)
                logger.warning(
                    "upstream.retry id=%s provider=%s reason=rate_limit attempt=%s/%s next_delay=%ss message=%s",
                    request_id,
                    provider.name,
                    attempt + 1,
                    max_attempts,
                    delay_seconds,
                    last_message,
                )
                await asyncio.sleep(delay_seconds)
                continue

            if last_status_code >= 500:
                breaker_on_failure(provider.name, last_message)
            raise HTTPException(status_code=last_status_code, detail=last_message)

    breaker_on_failure(provider.name, "exhausted_retries")
    raise HTTPException(status_code=502, detail=f"{provider.name} upstream request failed")


async def summarize_response_history(
    provider: ProviderConfig,
    upstream_model: str,
    system_prompt: str | None,
    existing_summary: str | None,
    segments_to_summarize: list[str],
    request_id: str,
) -> str:
    summary_input_parts: list[str] = []
    if existing_summary:
        summary_input_parts.append("Existing summary:\n" + existing_summary)
    if segments_to_summarize:
        summary_input_parts.append("Conversation history to compress:\n" + "\n\n".join(segments_to_summarize))
    summary_payload: dict[str, Any] = {
        "model": upstream_model,
        "input": "\n\n".join(summary_input_parts),
        "instructions": (
            "Summarize the conversation history for future continuation. "
            "Preserve goals, constraints, decisions, files, commands, errors, outputs, and unresolved work. "
            "Write a concise but information-dense summary."
        ),
        "max_output_tokens": settings.response_summary_max_output_tokens,
        "temperature": 0.2,
        "stream": False,
    }
    if system_prompt:
        summary_payload["instructions"] += "\n\nOriginal system prompt:\n" + system_prompt
    summary_json, _ = await call_provider(provider, summary_payload, f"{request_id}-summary")
    summary_text = extract_response_api_text(summary_json).strip()
    if not summary_text:
        raise HTTPException(status_code=502, detail="summary compression returned empty content")
    return summary_text


async def compress_response_segments_if_needed(
    provider: ProviderConfig,
    upstream_model: str,
    system_prompt: str | None,
    segments: list[str],
    request_id: str,
) -> tuple[str | None, list[str]]:
    if settings.response_context_limit_tokens <= 0:
        return None, segments

    summary_text: str | None = None
    working_segments = list(segments)
    keep_recent = max(1, settings.response_keep_recent_messages)
    while estimate_input_tokens({"input": render_response_input(summary_text, working_segments)}) > settings.response_context_limit_tokens:
        if len(working_segments) <= keep_recent:
            break
        older_segments = working_segments[:-keep_recent]
        recent_segments = working_segments[-keep_recent:]
        summary_text = await summarize_response_history(
            provider,
            upstream_model,
            system_prompt,
            summary_text,
            older_segments,
            request_id,
        )
        working_segments = recent_segments
    return summary_text, working_segments


async def build_response_payload_from_anthropic(
    provider: ProviderConfig,
    request_json: dict[str, Any],
    upstream_model: str,
    request_id: str,
) -> dict[str, Any]:
    system_prompt = normalize_system_prompt(request_json.get("system"))
    segments = anthropic_messages_to_segments(request_json.get("messages", []))
    summary_text, trimmed_segments = await compress_response_segments_if_needed(
        provider,
        upstream_model,
        system_prompt,
        segments,
        request_id,
    )
    payload: dict[str, Any] = {
        "model": upstream_model,
        "input": render_response_input(summary_text, trimmed_segments),
        "stream": False,
    }
    if system_prompt:
        payload["instructions"] = system_prompt
    if "max_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_tokens"]
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    return payload


async def build_response_payload_from_openai(
    provider: ProviderConfig,
    request_json: dict[str, Any],
    upstream_model: str,
    request_id: str,
) -> dict[str, Any]:
    system_prompt, segments = openai_messages_to_segments(request_json.get("messages", []))
    summary_text, trimmed_segments = await compress_response_segments_if_needed(
        provider,
        upstream_model,
        system_prompt,
        segments,
        request_id,
    )
    payload: dict[str, Any] = {
        "model": upstream_model,
        "input": render_response_input(summary_text, trimmed_segments),
        "stream": False,
    }
    if system_prompt:
        payload["instructions"] = system_prompt
    if "max_completion_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_completion_tokens"]
    elif "max_tokens" in request_json:
        payload["max_output_tokens"] = request_json["max_tokens"]
    if "temperature" in request_json:
        payload["temperature"] = request_json["temperature"]
    return payload


async def build_payload(
    client_protocol: str,
    provider: ProviderConfig,
    request_json: dict[str, Any],
    upstream_model: str,
    request_id: str,
) -> dict[str, Any]:
    if provider.mode == "response":
        if client_protocol == "anthropic":
            return await build_response_payload_from_anthropic(
                provider,
                request_json,
                upstream_model,
                request_id,
            )
        if client_protocol == "openai":
            return await build_response_payload_from_openai(
                provider,
                request_json,
                upstream_model,
                request_id,
            )
    if client_protocol == "anthropic" and provider.protocol == "openai":
        return build_openai_payload_from_anthropic(request_json, upstream_model)
    if client_protocol == "anthropic" and provider.protocol == "anthropic":
        return build_anthropic_payload_from_anthropic(request_json, upstream_model)
    if client_protocol == "openai" and provider.protocol == "openai":
        return build_openai_payload_from_openai(request_json, upstream_model)
    if client_protocol == "openai" and provider.protocol == "anthropic":
        return build_anthropic_payload_from_openai(request_json, upstream_model)
    raise HTTPException(status_code=500, detail="unsupported client/provider protocol combination")


def convert_response_for_anthropic(
    provider: ProviderConfig,
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    if provider.mode == "response":
        return response_api_to_anthropic_message(upstream_json, response_model)
    if provider.protocol == "openai":
        return openai_response_to_anthropic_message(upstream_json, response_model)
    return anthropic_response_to_anthropic_message(upstream_json, response_model)


def convert_response_for_openai(
    provider: ProviderConfig,
    upstream_json: dict[str, Any],
    response_model: str,
) -> dict[str, Any]:
    if provider.mode == "response":
        return response_api_to_openai_response(upstream_json, response_model)
    if provider.protocol == "openai":
        response = dict(upstream_json)
        response["model"] = response_model
        return response
    return anthropic_message_to_openai_response(upstream_json, response_model)


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"ok": True, "service": APP_NAME, "version": APP_VERSION}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    provider_states = []
    all_ready = True
    for provider_name in sorted(router_config.providers.keys()):
        state = _breaker_state(provider_name)
        is_open = state.is_open()
        provider_states.append(
            {
                "provider": provider_name,
                "circuit_open": is_open,
                "open_until": state.open_until if is_open else 0,
                "failures": state.failures,
                "last_error": state.last_error,
            }
        )
        if is_open:
            all_ready = False
    db_ok = True
    try:
        _ = db.list_users()
    except Exception:
        db_ok = False
        all_ready = False
    payload = {
        "ok": all_ready,
        "service": APP_NAME,
        "db_ok": db_ok,
        "providers": provider_states,
        "usage_queue_size": usage_queue.qsize(),
    }
    return JSONResponse(status_code=200 if all_ready else 503, content=payload)


@app.get("/metrics")
async def metrics_endpoint() -> PlainTextResponse:
    metrics.set_gauge("usage_queue_size", float(usage_queue.qsize()))
    body = metrics.export_prometheus()
    return PlainTextResponse(content=body, media_type="text/plain; version=0.0.4")


@app.get("/")
async def root() -> PlainTextResponse:
    return PlainTextResponse("api2anthropic router is running")


@app.get("/v1/models")
async def list_models() -> dict[str, Any]:
    route_models = [
        {
            "id": public_model,
            "object": "model",
            "owned_by": router_config.routes[public_model].provider,
            "upstream_model": router_config.routes[public_model].upstream_model,
        }
        for public_model in sorted(router_config.routes.keys())
    ]
    return {"object": "list", "data": route_models}


@app.post("/api/event_logging/batch")
async def event_logging_batch() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/messages/count_tokens", response_model=CountTokensResponse)
async def count_tokens(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> CountTokensResponse:
    _ = validate_proxy_api_key(x_api_key, authorization)
    request_json = await request.json()
    token_estimate = estimate_input_tokens(request_json)
    logger.info("count_tokens estimated_input_tokens=%s", token_estimate)
    return CountTokensResponse(input_tokens=token_estimate)


@app.post("/v1/messages")
async def anthropic_messages(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    anthropic_version: str | None = Header(default=None),
):
    auth_ctx = validate_proxy_api_key(x_api_key, authorization)
    if anthropic_version and anthropic_version != "2023-06-01":
        logger.warning("received anthropic-version=%s; continuing", anthropic_version)

    request_json = await request.json()
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex[:12])
    requested_model = request_json.get("model")
    if not isinstance(requested_model, str) or not requested_model:
        return anthropic_error("model is required", "invalid_request_error", 400)

    try:
        route, provider = resolve_route(requested_model)
        upstream_payload = await build_payload(
            "anthropic",
            provider,
            request_json,
            route.upstream_model,
            request_id,
        )
        upstream_json, key_info = await call_provider(provider, upstream_payload, request_id)
        anthropic_message = convert_response_for_anthropic(provider, upstream_json, requested_model)
        record_request_usage(
            request=request,
            auth_ctx=auth_ctx,
            provider_name=provider.name,
            upstream_key_info=key_info,
            response_model=requested_model,
            client_protocol="anthropic",
            response_json=anthropic_message,
        )
    except HTTPException as exc:
        logger.error("proxy.http_error id=%s detail=%s", request_id, exc.detail)
        return anthropic_error(str(exc.detail), "api_error", exc.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "proxy.unhandled_error id=%s error=%s traceback=%s",
            request_id,
            str(exc),
            traceback.format_exc(),
        )
        return anthropic_error("Internal proxy error", "api_error", 500)

    logger.info(
        "proxy.success id=%s client=anthropic requested_model=%s provider=%s upstream_model=%s response_summary=%s",
        request_id,
        requested_model,
        provider.name,
        route.upstream_model,
        json_dumps(
            {
                "stop_reason": anthropic_message.get("stop_reason"),
                "content_types": [block.get("type") for block in anthropic_message.get("content", [])],
                "usage": anthropic_message.get("usage"),
            }
        ),
    )
    if request_json.get("stream") is True:
        return StreamingResponse(
            anthropic_stream_from_final_message(anthropic_message),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )
    return JSONResponse(content=anthropic_message)


@app.post("/v1/chat/completions")
async def openai_chat_completions(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    auth_ctx = validate_proxy_api_key(x_api_key, authorization)
    request_json = await request.json()
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex[:12])
    requested_model = request_json.get("model")
    if not isinstance(requested_model, str) or not requested_model:
        return openai_error("model is required", "invalid_request_error", 400)

    try:
        route, provider = resolve_route(requested_model)
        upstream_payload = await build_payload(
            "openai",
            provider,
            request_json,
            route.upstream_model,
            request_id,
        )
        upstream_json, key_info = await call_provider(provider, upstream_payload, request_id)
        openai_response = convert_response_for_openai(provider, upstream_json, requested_model)
        record_request_usage(
            request=request,
            auth_ctx=auth_ctx,
            provider_name=provider.name,
            upstream_key_info=key_info,
            response_model=requested_model,
            client_protocol="openai",
            response_json=openai_response,
        )
    except HTTPException as exc:
        logger.error("proxy.http_error id=%s detail=%s", request_id, exc.detail)
        return openai_error(str(exc.detail), "api_error", exc.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "proxy.unhandled_error id=%s error=%s traceback=%s",
            request_id,
            str(exc),
            traceback.format_exc(),
        )
        return openai_error("Internal proxy error", "api_error", 500)

    logger.info(
        "proxy.success id=%s client=openai requested_model=%s provider=%s upstream_model=%s response_summary=%s",
        request_id,
        requested_model,
        provider.name,
        route.upstream_model,
        json_dumps(
            {
                "finish_reason": ((openai_response.get("choices") or [{}])[0]).get("finish_reason"),
                "usage": openai_response.get("usage"),
            }
        ),
    )
    if request_json.get("stream") is True:
        return StreamingResponse(
            openai_stream_from_final_response(openai_response),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )
    return JSONResponse(content=openai_response)


@app.post("/v1/completions")
async def openai_completions(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    auth_ctx = validate_proxy_api_key(x_api_key, authorization)
    request_json = await request.json()
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex[:12])
    requested_model = request_json.get("model")
    if not isinstance(requested_model, str) or not requested_model:
        return openai_error("model is required", "invalid_request_error", 400)

    try:
        route, provider = resolve_route(requested_model)
        chat_request = completion_request_to_chat_request(request_json)
        upstream_payload = await build_payload(
            "openai",
            provider,
            chat_request,
            route.upstream_model,
            request_id,
        )
        upstream_json, key_info = await call_provider(provider, upstream_payload, request_id)
        openai_chat_response = convert_response_for_openai(provider, upstream_json, requested_model)
        completion_response = openai_chat_response_to_completion_response(
            openai_chat_response,
            requested_model,
        )
        record_request_usage(
            request=request,
            auth_ctx=auth_ctx,
            provider_name=provider.name,
            upstream_key_info=key_info,
            response_model=requested_model,
            client_protocol="openai",
            response_json=completion_response,
        )
    except HTTPException as exc:
        logger.error("proxy.http_error id=%s detail=%s", request_id, exc.detail)
        return openai_error(str(exc.detail), "api_error", exc.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "proxy.unhandled_error id=%s error=%s traceback=%s",
            request_id,
            str(exc),
            traceback.format_exc(),
        )
        return openai_error("Internal proxy error", "api_error", 500)

    logger.info(
        "proxy.success id=%s client=openai-completion requested_model=%s provider=%s upstream_model=%s response_summary=%s",
        request_id,
        requested_model,
        provider.name,
        route.upstream_model,
        json_dumps(
            {
                "finish_reason": ((completion_response.get("choices") or [{}])[0]).get("finish_reason"),
                "usage": completion_response.get("usage"),
            }
        ),
    )
    if request_json.get("stream") is True:
        return StreamingResponse(
            openai_completion_stream_from_final_response(openai_chat_response),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )
    return JSONResponse(content=completion_response)
