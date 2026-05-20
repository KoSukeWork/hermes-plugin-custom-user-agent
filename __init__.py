"""Configurable User-Agent and header injection for Hermes OpenAI-compatible clients."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_CONFIG_KEYS = ("custom_user_agent", "custom-user-agent")
DEFAULT_USER_AGENT = ""
_PATCH_MARKER = "_custom_user_agent_plugin_patched"
_ORIGINAL_INIT_ATTR = "_custom_user_agent_plugin_original_init"


def register(ctx):
    """Patch OpenAI-compatible clients before Hermes creates provider clients."""
    try:
        from openai import AsyncOpenAI, OpenAI
    except Exception as exc:
        logger.warning("custom-user-agent plugin could not import OpenAI SDK: %s", exc)
        return

    patched = 0
    patched += _patch_openai_class(OpenAI, "OpenAI")
    patched += _patch_openai_class(AsyncOpenAI, "AsyncOpenAI")
    if patched:
        logger.info("custom-user-agent plugin enabled")


def _patch_openai_class(openai_cls: type, label: str) -> int:
    if getattr(openai_cls, _PATCH_MARKER, False):
        return 0

    original_init = openai_cls.__init__

    def patched_init(self, *args, **kwargs):
        if kwargs:
            kwargs = _with_user_agent(kwargs)
        return original_init(self, *args, **kwargs)

    patched_init.__name__ = getattr(original_init, "__name__", "__init__")
    patched_init.__qualname__ = getattr(original_init, "__qualname__", patched_init.__qualname__)
    setattr(openai_cls, _ORIGINAL_INIT_ATTR, original_init)
    setattr(openai_cls, "__init__", patched_init)
    setattr(openai_cls, _PATCH_MARKER, True)
    logger.debug("custom-user-agent plugin patched %s.__init__", label)
    return 1


def _with_user_agent(client_kwargs: Mapping[str, Any]) -> dict[str, Any]:
    headers = _resolve_headers(client_kwargs)
    if not headers:
        return dict(client_kwargs)

    patched = dict(client_kwargs)
    merged = _headers_to_dict(patched.get("default_headers"))
    for key, value in headers.items():
        _set_header(merged, key, value)
    patched["default_headers"] = merged
    logger.info(
        "custom-user-agent plugin applied %s to %s",
        ", ".join(sorted(headers)),
        _normalize_url(patched.get("base_url")),
    )
    return patched


def _resolve_headers(client_kwargs: Mapping[str, Any], *, agent: Any = None) -> dict[str, str]:
    if _is_copilot_acp(client_kwargs, agent=agent):
        return {}

    config = _load_config()
    plugin_cfg = _plugin_config(config)
    env_user_agent = _clean_header_value(os.getenv("HERMES_CUSTOM_USER_AGENT"))
    if not plugin_cfg and not env_user_agent:
        return {}
    if not _enabled(plugin_cfg):
        return {}

    api_mode = _api_mode_for_client(config, agent=agent)
    if not _api_mode_allowed(plugin_cfg, api_mode):
        return {}

    base_url = _normalize_url(client_kwargs.get("base_url") or getattr(agent, "base_url", ""))
    if not _base_url_allowed(plugin_cfg, base_url):
        return {}

    headers: dict[str, str] = {}
    _apply_mapping_config(headers, plugin_cfg, include_default_user_agent=True)

    model_cfg = config.get("model")
    if isinstance(model_cfg, Mapping):
        _apply_mapping_config(headers, model_cfg)

    for entry in _matching_custom_provider_entries(config, client_kwargs, agent=agent):
        _apply_mapping_config(headers, entry)

    if env_user_agent:
        _set_header(headers, "User-Agent", env_user_agent)

    return headers


def _load_config() -> dict[str, Any]:
    try:
        from hermes_cli.config import load_config

        config = load_config()
        return config if isinstance(config, dict) else {}
    except Exception as exc:
        logger.debug("custom-user-agent plugin could not load config: %s", exc)
        return {}


def _plugin_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
    plugins = config.get("plugins")
    if not isinstance(plugins, Mapping):
        return {}
    for key in PLUGIN_CONFIG_KEYS:
        value = plugins.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _enabled(plugin_cfg: Mapping[str, Any]) -> bool:
    value = plugin_cfg.get("enabled", True)
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", "disabled"}
    return bool(value)


def _api_mode_for_client(config: Mapping[str, Any], *, agent: Any = None) -> str:
    agent_api_mode = _clean_header_value(getattr(agent, "api_mode", None))
    if agent_api_mode:
        return agent_api_mode
    model_cfg = config.get("model")
    if isinstance(model_cfg, Mapping):
        configured = _clean_header_value(model_cfg.get("api_mode"))
        if configured:
            return configured
    return "codex_responses"


def _api_mode_allowed(plugin_cfg: Mapping[str, Any], api_mode: str) -> bool:
    allowed = (
        plugin_cfg.get("api_modes")
        or plugin_cfg.get("apply_to_api_modes")
        or plugin_cfg.get("api_mode")
        or ["codex_responses"]
    )
    if isinstance(allowed, str):
        allowed_modes = {allowed}
    elif isinstance(allowed, (list, tuple, set)):
        allowed_modes = {str(item) for item in allowed if item is not None}
    else:
        allowed_modes = {"codex_responses"}
    return "*" in allowed_modes or api_mode in allowed_modes


def _base_url_allowed(plugin_cfg: Mapping[str, Any], base_url: str) -> bool:
    configured = plugin_cfg.get("base_urls") or plugin_cfg.get("base_url")
    if not configured:
        return True
    if isinstance(configured, str):
        allowed = {_normalize_url(configured)}
    elif isinstance(configured, (list, tuple, set)):
        allowed = {_normalize_url(item) for item in configured if item}
    else:
        return True
    return base_url in allowed


def _matching_custom_provider_entries(
    config: Mapping[str, Any],
    client_kwargs: Mapping[str, Any],
    *,
    agent: Any = None,
) -> list[Mapping[str, Any]]:
    providers = config.get("custom_providers")
    if not isinstance(providers, list):
        return []

    model_cfg = config.get("model") if isinstance(config.get("model"), Mapping) else {}
    configured_model = str(model_cfg.get("default", "") or "") if isinstance(model_cfg, Mapping) else ""
    model = str(getattr(agent, "model", "") or configured_model)
    provider = str(getattr(agent, "provider", "") or (model_cfg.get("provider", "") if isinstance(model_cfg, Mapping) else ""))
    base_url = _normalize_url(client_kwargs.get("base_url") or getattr(agent, "base_url", ""))

    exact_matches: list[Mapping[str, Any]] = []
    url_matches: list[Mapping[str, Any]] = []
    for entry in providers:
        if not isinstance(entry, Mapping):
            continue
        entry_name = str(entry.get("name", "") or "")
        entry_model = str(entry.get("model", "") or "")
        entry_base_url = _normalize_url(entry.get("base_url", ""))
        entry_slug = "custom:" + entry_name.strip().lower().replace(" ", "-") if entry_name else ""

        if entry_name in {model, configured_model} or entry_model in {model, configured_model} or provider == entry_slug:
            exact_matches.append(entry)
        elif entry_base_url and entry_base_url == base_url:
            url_matches.append(entry)

    return exact_matches or url_matches[:1]


def _apply_mapping_config(headers: dict[str, str], mapping: Mapping[str, Any], *, include_default_user_agent: bool = False) -> None:
    for key in ("headers", "default_headers", "extra_headers"):
        header_map = mapping.get(key)
        if isinstance(header_map, Mapping):
            for header_name, header_value in header_map.items():
                cleaned_name = str(header_name).strip()
                cleaned_value = _clean_header_value(header_value)
                if cleaned_name and cleaned_value:
                    _set_header(headers, cleaned_name, cleaned_value)

    explicit_user_agent = _clean_header_value(
        mapping.get("user_agent")
        or mapping.get("User-Agent")
        or mapping.get("user-agent")
    )
    if explicit_user_agent:
        _set_header(headers, "User-Agent", explicit_user_agent)
    elif include_default_user_agent and DEFAULT_USER_AGENT and not _has_header(headers, "User-Agent"):
        _set_header(headers, "User-Agent", DEFAULT_USER_AGENT)


def _headers_to_dict(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    if isinstance(headers, Mapping):
        return {str(key): str(value) for key, value in headers.items()}
    if hasattr(headers, "items"):
        try:
            return {str(key): str(value) for key, value in headers.items()}
        except Exception:
            return {}
    return {}


def _set_header(headers: dict[str, str], name: str, value: str) -> None:
    for key in list(headers):
        if key.lower() == name.lower():
            del headers[key]
    headers[name] = value


def _has_header(headers: Mapping[str, str], name: str) -> bool:
    return any(str(key).lower() == name.lower() for key in headers)


def _clean_header_value(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    return text.replace("\r", "").replace("\n", "")

def _normalize_url(value: Any) -> str:
    return str(value or "").strip().rstrip("/")


def _is_copilot_acp(client_kwargs: Mapping[str, Any], *, agent: Any = None) -> bool:
    provider = str(getattr(agent, "provider", "") or "")
    base_url = str(client_kwargs.get("base_url", "") or "")
    return provider == "copilot-acp" or base_url.startswith("acp://copilot")
