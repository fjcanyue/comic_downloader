from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from downloader.browser.modes import BrowserModeName, normalize_browser_mode

KNOWN_TOP_LEVEL_KEYS = frozenset({'sources', 'search'})
KNOWN_SOURCE_KEYS = frozenset({'enabled', 'browser_mode', 'search_timeout_seconds'})
KNOWN_SEARCH_KEYS = frozenset(
    {'timeout_seconds', 'driver_timeout_seconds', 'http_timeout_seconds', 'browser_wait_seconds'}
)


@dataclass(frozen=True)
class SearchRuntimeConfig:
    timeout_seconds: float | None = None
    driver_timeout_seconds: float | None = None
    http_timeout_seconds: float | None = None
    browser_wait_seconds: float | None = None


@dataclass(frozen=True)
class SourceRuntimeConfig:
    enabled: bool | None = None
    browser_mode: BrowserModeName | None = None
    search_timeout_seconds: float | None = None


@dataclass(frozen=True)
class RuntimeConfig:
    sources: dict[str, SourceRuntimeConfig] = field(default_factory=dict)
    search: SearchRuntimeConfig = field(default_factory=SearchRuntimeConfig)
    path: Path | None = None
    # Values given as command-line options; they win over ``search`` and over the
    # per-source ``search_timeout_seconds`` within the same scope.
    cli_search: SearchRuntimeConfig = field(default_factory=SearchRuntimeConfig)

    @classmethod
    def load(cls, path: str | Path) -> RuntimeConfig:
        config_path = Path(path)
        with open(config_path, encoding='utf-8-sig') as f:
            raw_config = json.load(f)
        return cls.from_mapping(raw_config, path=config_path)

    @classmethod
    def from_mapping(cls, raw_config: Any, path: Path | None = None) -> RuntimeConfig:
        if raw_config is None:
            return cls(path=path)
        if not isinstance(raw_config, dict):
            raise ValueError('Runtime config must be a JSON object.')

        unknown_top_keys = set(raw_config) - KNOWN_TOP_LEVEL_KEYS
        if unknown_top_keys:
            unknown = ', '.join(sorted(unknown_top_keys))
            raise ValueError(f'Unknown runtime config key(s): {unknown}.')

        raw_sources = raw_config.get('sources', {})
        if not isinstance(raw_sources, dict):
            raise ValueError('Runtime config field "sources" must be an object.')

        sources = {
            str(source_name): _parse_source_config(str(source_name), source_config)
            for source_name, source_config in raw_sources.items()
        }
        search = _parse_search_config(raw_config.get('search'))
        return cls(sources=sources, search=search, path=path)

    def source_config(self, source_name: str) -> SourceRuntimeConfig | None:
        return self.sources.get(source_name)

    def enabled_override(self, source_name: str) -> bool | None:
        source_config = self.source_config(source_name)
        return source_config.enabled if source_config else None

    def browser_mode_override(self, source_name: str) -> BrowserModeName | None:
        source_config = self.source_config(source_name)
        return source_config.browser_mode if source_config else None

    def search_timeout_override(self, source_name: str) -> float | None:
        source_config = self.source_config(source_name)
        return source_config.search_timeout_seconds if source_config else None

    def with_search_overrides(
        self,
        *,
        timeout_seconds: float | None = None,
        driver_timeout_seconds: float | None = None,
        http_timeout_seconds: float | None = None,
        browser_wait_seconds: float | None = None,
    ) -> RuntimeConfig:
        """Return this config with command-line search timeouts recorded.

        Precedence when a source searches: command-line option, then
        ``sources.<源名>.search_timeout_seconds``, then ``search.*``, then the
        built-in default.
        """
        values = {
            'timeout_seconds': timeout_seconds,
            'driver_timeout_seconds': driver_timeout_seconds,
            'http_timeout_seconds': http_timeout_seconds,
            'browser_wait_seconds': browser_wait_seconds,
        }
        cli_values = {
            key: _validate_positive_float(f'--{CLI_SEARCH_OPTIONS[key]}', value)
            for key, value in values.items()
            if value is not None
        }
        return replace(
            self,
            search=replace(self.search, **cli_values),
            cli_search=replace(self.cli_search, **cli_values),
        )


# Maps each SearchRuntimeConfig field to the command-line option that sets it.
CLI_SEARCH_OPTIONS = {
    'timeout_seconds': 'search-timeout',
    'driver_timeout_seconds': 'search-driver-timeout',
    'http_timeout_seconds': 'search-http-timeout',
    'browser_wait_seconds': 'search-browser-wait',
}


def _parse_search_config(raw_search: Any) -> SearchRuntimeConfig:
    if raw_search is None:
        return SearchRuntimeConfig()
    if not isinstance(raw_search, dict):
        raise ValueError('Runtime config field "search" must be an object.')

    unknown_keys = set(raw_search) - KNOWN_SEARCH_KEYS
    if unknown_keys:
        unknown = ', '.join(sorted(unknown_keys))
        raise ValueError(f'Unknown runtime config key(s) for "search": {unknown}.')

    return SearchRuntimeConfig(
        timeout_seconds=_parse_optional_positive_float(
            'search.timeout_seconds', raw_search.get('timeout_seconds')
        ),
        driver_timeout_seconds=_parse_optional_positive_float(
            'search.driver_timeout_seconds', raw_search.get('driver_timeout_seconds')
        ),
        http_timeout_seconds=_parse_optional_positive_float(
            'search.http_timeout_seconds', raw_search.get('http_timeout_seconds')
        ),
        browser_wait_seconds=_parse_optional_positive_float(
            'search.browser_wait_seconds', raw_search.get('browser_wait_seconds')
        ),
    )


def _parse_source_config(source_name: str, raw_config: Any) -> SourceRuntimeConfig:
    if isinstance(raw_config, bool):
        return SourceRuntimeConfig(enabled=raw_config)
    if not isinstance(raw_config, dict):
        raise ValueError(f'Runtime config for source "{source_name}" must be an object or boolean.')

    unknown_keys = set(raw_config) - KNOWN_SOURCE_KEYS
    if unknown_keys:
        unknown = ', '.join(sorted(unknown_keys))
        raise ValueError(f'Unknown runtime config key(s) for source "{source_name}": {unknown}.')

    enabled = None
    if 'enabled' in raw_config:
        enabled = _parse_optional_bool(source_name, raw_config['enabled'])

    browser_mode = None
    if raw_config.get('browser_mode') is not None:
        browser_mode = normalize_browser_mode(raw_config['browser_mode'])

    search_timeout_seconds = _parse_optional_positive_float(
        f'sources.{source_name}.search_timeout_seconds',
        raw_config.get('search_timeout_seconds'),
    )

    return SourceRuntimeConfig(
        enabled=enabled,
        browser_mode=browser_mode,
        search_timeout_seconds=search_timeout_seconds,
    )


def _parse_optional_bool(source_name: str, value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise ValueError(f'Runtime config field "sources.{source_name}.enabled" must be a boolean.')


def _parse_optional_positive_float(field_name: str, value: Any) -> float | None:
    if value is None:
        return None
    return _validate_positive_float(field_name, value)


def _validate_positive_float(field_name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'Runtime config field "{field_name}" must be a positive number.')
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f'Runtime config field "{field_name}" must be a positive number.')
    return number
