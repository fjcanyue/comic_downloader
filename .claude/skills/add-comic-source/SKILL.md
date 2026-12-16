---
name: add-comic-source
description: Add a new comic/manga website source to the comic_downloader project. Use when the user asks to add a new comic site, manga source, downloader adapter, or support for a specific comic website URL. Covers site exploration, source profile/config creation, adapter implementation, registry/runtime updates, tests, and packaging checks.
---

# Add Comic Source

Add a new `ComicSource` adapter for a comic/manga website. Current project structure:

- Adapter modules live in `downloader/sources/adapters/{module_name}.py`.
- Site parser/config data lives in `configs/{module_name}.json`.
- Source registration lives in `downloader/sources/registry.py`.
- Reusable adapter behavior lives in `downloader/sources/templates.py`.
- Shared URL/text/chapter-catalog helpers live in `downloader/sources/parsing.py`.
- Source profile resolution lives in `downloader/sources/profiles.py`.
- Source capabilities and connectivity metadata live in `downloader/sources/metadata.py`.
- Synthetic detail-page contract fixtures for default-enabled sources live in `tests/fixtures/sources/{module_name}-info.html`.

Prefer composing the existing source template mixins before writing a custom full adapter.

## Workflow

1. Explore the target site: capture URL patterns and DOM structure for search, detail, and reader pages.
2. Choose adapter shape: select mixins from `downloader.sources.templates`, or write custom methods only for behavior the mixins cannot express.
3. Choose browser/profile settings: use `requests`, `seleniumbase`, or `cloakbrowser` based on site behavior.
4. Create config and adapter module: add JSON parser keys and a Python class.
5. Register and sample-config the source: update registry and runtime sample.
6. Validate: run lint/format, import/profile tests, package-structure tests, PyInstaller spec tests, and live XPath checks when possible.

## Step 1: Explore the Target Site

Use `curl` and browser/WebFetch inspection to analyze these page types:

| Page | What to find |
| --- | --- |
| Search results | URL pattern, result container XPath, name/author/URL extraction |
| Manga detail | title selector, metadata blocks, chapter group/list structure |
| Chapter/reader | image source mechanism: HTML image attrs, lazy-load attrs, or JS variables |

Fetch raw HTML with a browser-like user agent when possible:

```bash
curl -s -L -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)" "<url>"
```

Record at least one real search URL, detail URL, and chapter URL for validation.

## Step 2: Choose Adapter Shape

Read existing adapters first, especially `tuku.py`, `morui.py`, `thmh.py`, and `manhuazhan.py`.

Use these mixins when they fit:

- `ConfigurableSearchMixin`: config-driven search results. Set `search_url_template`, or override `_build_search_url()` when the keyword needs quoting or the URL is unusual. Optional class attrs: `search_root_xpath`, `search_count_xpath`, `search_encoding`. Automatically populates `self.search_error` on fetch/structure failures.
- `GroupedChapterInfoMixin`: detail pages with multiple chapter groups. Requires `info_name_xpath` for the comic title plus `info_books_xpath`, `info_book_name_xpath`, `info_vols_xpath`, and `info_vol_extract`. Optional class attrs: `reverse_volumes` (default `True`), `info_encoding`. Automatically normalizes/deduplicates chapters via `finalize_comic_info()`.
- `SingleBookChapterInfoMixin`: detail pages with one flat chapter list (inherits `GroupedChapterInfoMixin`). Requires `info_name_xpath`, `info_chapters_xpath`, and `info_chapter_extract`. Optional class attrs: `single_book_name`, `reverse_volumes`, `info_encoding`.
- `XPathImageSourceMixin`: images can be parsed from HTML with `imgs_xpath`. Optional config/class attrs: `imgs_attr`, `require_absolute_image_url`, `image_encoding`.
- `JsImageSourceMixin`: image URLs come from a JS array returned by `imgs_js`.
- `JsDictImageSourceMixin`: image URLs come from a JS array of dictionaries. Optional class attr: `image_dict_url_key`.

Write custom `search()`, `info()`, or `__parse_imgs__()` only for sites whose structure does not match those mixins. If the site supports multi-page search results, set `supports_search_pagination = True`, populate `self.search_next_url`, and implement `search_next_page(self, keyword, page_url)` (see `manhuagui.py`).

## Step 3: Choose Browser/Profile Settings

Browser modes are defined in `downloader/browser/modes.py`:

- `REQUESTS_MODE`: default. Use when HTML is server-rendered.
- `SELENIUMBASE_MODE`: use when requests hit 403/429, content requires JS, or SeleniumBase CDP/captcha handling is needed.
- `CLOAKBROWSER_MODE`: use for heavier anti-bot protection that requires a full browser fingerprint.

`SourceProfile` resolves values in this order: adapter class defaults, generic keys from `configs/{module_name}.json`, runtime config overrides for `browser_mode` (and `enabled` for whether the source is enabled), and session overrides. Runtime config does not override other profile fields or parser keys. Because the JSON config can override generic class attrs, keep parser-specific XPath/JS values in JSON and duplicate only stable defaults on the class.

Generic config/profile keys are listed in `downloader/sources/config_keys.py`, including:

- `base_url`, `base_img_url`
- `browser_mode`
- `browser_wait_selector`, `browser_wait_seconds`, `browser_headless`
- `seleniumbase_wait_selector`, `seleniumbase_wait_seconds`, `seleniumbase_headless`
- `cloakbrowser_humanize`, `cloakbrowser_options`
- `download_interval`, `image_request_interval`
- `page_load_wait_seconds`, `scroll_wait_seconds`, `max_scroll_attempts`

Per-source runtime config (`configs/runtime.sample.json`) supports `enabled`, `browser_mode`, and `search_timeout_seconds`; only `enabled` and `browser_mode` affect `SourceProfile`, while `search_timeout_seconds` is consumed by search orchestration.

For JS-backed image formatting, set `download_requires_driver = True` on the class and include `imgs_js` in the JSON config. Additional class/profile defaults supported by `SourceProfile` include `search_requires_driver`, `image_retry_count`, and `max_download_workers`. Always set a valid `base_url` because `verify_source_connectivity()` uses it for lightweight health checks.

## Step 4: Create Config and Adapter Module

See [references/code-patterns.md](references/code-patterns.md) for current templates:

- config JSON examples for single-list chapters, grouped chapters, XPath images, and JS images
- adapter templates using the source mixins
- registry and runtime sample entries
- live validation snippets

Key conventions:

- Class name: `{SiteName}Comic`, for example `TukuComic`.
- Module name: lowercase site name, for example `tuku.py`.
- Adapter path: `downloader/sources/adapters/{module_name}.py`.
- Config path: `configs/{module_name}.json`.
- Import browser constants from `downloader.browser.modes`.
- Import `ComicSource` and `logger` from `downloader.comic`; custom adapters may also import `Comic`, `ComicBook`, and `ComicVolume` from the same module, and `finalize_comic_info`, `http_url`, `node_text`, `parse_warning` from `downloader.sources.parsing`.
- Use `self.absolute_url()` from `SourceUrlMixin` when using the provided mixins (or `http_url()` in custom adapters).
- Use `self._first_xpath_value()` for robust text extraction when using the provided mixins (or `node_text()` in custom adapters).
- In custom `info()` implementations, always return `finalize_comic_info(comic, url)` so links are validated/deduplicated and `parse_warnings` are surfaced consistently.
- In custom `search()` implementations, set `self.search_error` on fetch or structure errors so `search_with_diagnostics()` surfaces actionable diagnostics to the shell.
- Avoid `node.text_content()` unless the node type is known to support it; `lxml.etree._Element` generally does not.
- Do not create legacy top-level modules such as `downloader/{module_name}.py`.

## Step 5: Register, Runtime Sample, and Fixtures

Add a `SourceDefinition` entry to `SOURCE_DEFINITIONS` in `downloader/sources/registry.py`:

```python
SourceDefinition('{module_name}', '{SiteName}Comic'),
```

Use `enabled=False` for disabled-by-default sources, `deprecated=True` for deprecated sources, and `capabilities=SourceCapabilities(...)` from `downloader.sources.metadata` if the source does not support all of `search`, `info`, and `download`.

Also update:

1. `configs/runtime.sample.json`: add the new source entry in registry order.
2. `tests/test_sources.py`: add `{module_name}` to the expected source set in `test_runtime_sample_matches_known_sources()`.
3. `downloader.spec`: add `'downloader.sources.adapters.{module_name}'` to the explicit `source_adapter_hiddenimports` tuple. `tests/test_downloader_spec.py` asserts every adapter in `SOURCE_DEFINITIONS` is present in `hiddenimports`.
4. `tests/test_package_structure.py`: add `{module_name}` to the hardcoded `SOURCE_ADAPTER_MODULES` tuple.
5. For every **default-enabled** source, add a synthetic detail-page contract fixture `tests/fixtures/sources/{module_name}-info.html` and add `{module_name}` to `SOURCE_NAMES` in `tests/test_source_catalog_fixtures.py` (see `tests/fixtures/sources/README.md` and [references/code-patterns.md](references/code-patterns.md)). `HTML_SOURCES` is `SOURCE_NAMES[:-1]`, so keep the API-backed `manhuafree` last and insert new HTML sources before it. The fixture must parse with `comic.parse_warnings == []`; API-backed sources such as `manhuafree` need their own fixture and contract handling.

## Step 6: Validate

Run targeted checks from the project root:

```bash
uv run python -m ruff check downloader/sources/adapters/{module_name}.py downloader/sources/registry.py tests/test_sources.py tests/test_source_catalog_fixtures.py
uv run python -m ruff format downloader/sources/adapters/{module_name}.py
uv run python -c "from downloader.sources import load_source_bindings; b = load_source_bindings(include_deprecated=True); print(sorted(b))"
uv run python -m pytest tests/test_package_structure.py tests/test_sources.py tests/test_source_profiles.py tests/test_source_catalog_fixtures.py tests/test_source_verification.py tests/test_downloader_spec.py -q
```

Run a live XPath/JS validation against the real site when network access is available. See [references/code-patterns.md](references/code-patterns.md) for a script template.

If runtime config was changed, also instantiate the new source with its profile:

```bash
uv run python -c "import requests; from downloader.sources import load_source_bindings; b = load_source_bindings(include_deprecated=True)['{module_name}']; s = b.source_class('.', requests.Session(), None, profile=b.profile); print(s.base_url, s.browser_mode, sorted(s.config))"
```
