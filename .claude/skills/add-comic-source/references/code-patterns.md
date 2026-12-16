# Code Patterns

Templates and patterns for adding a comic source to the current package structure.

## Config JSON: Single Chapter List + XPath Images

Use this when the detail page has one flat chapter list and the reader page exposes image URLs in HTML.

```json
{
  "base_url": "https://www.example.com",
  "browser_mode": "requests",
  "download_interval": 2,
  "search_xpath": "//div[contains(@class,'result-item')]",
  "search_extract": {
    "name": ".//h3/a/@title",
    "author": ".//span[contains(@class,'author')]/text()",
    "url": ".//h3/a/@href"
  },
  "info_name_xpath": "//div[contains(@class,'info-card')]//h1",
  "info_author_xpath": "//p[span[contains(text(),'Author')]]/a",
  "info_status_xpath": "//p[span[contains(text(),'Status')]]",
  "info_genre_xpath": "//a[contains(@class,'genre')]",
  "info_chapters_xpath": "//div[contains(@class,'chapter-wrap')]/a",
  "info_chapter_extract": {
    "name": ".//span",
    "url": "./@href"
  },
  "imgs_xpath": "//img[contains(@class,'page-img')]",
  "imgs_attr": "data-original"
}
```

If `imgs_xpath` returns URL strings directly, omit `imgs_attr`:

```json
{
  "imgs_xpath": "//img[contains(@class,'page-img')]/@data-original"
}
```

## Config JSON: Grouped Chapters + JS Images

Use this when the detail page has multiple chapter groups and the reader page exposes image data through JavaScript.

```json
{
  "base_url": "https://www.example.com",
  "browser_mode": "seleniumbase",
  "browser_wait_selector": ".page-main",
  "browser_wait_seconds": 60.0,
  "browser_headless": false,
  "download_interval": 5,
  "search_xpath": "//li[contains(@class,'item')]",
  "search_extract": {
    "name": "./a/@title",
    "url": "./a/@href"
  },
  "info_name_xpath": "//div[contains(@class,'book-title')]/h1",
  "info_meta_xpath": "//ul[contains(@class,'detail-list')]/li",
  "info_books_xpath": "//div[contains(@class,'chapter-list')]",
  "info_book_name_xpath": ".//h4/span",
  "info_vols_xpath": ".//ul/li",
  "info_vol_extract": {
    "name": ".//a/span",
    "url": ".//a/@href"
  },
  "imgs_js": "return typeof chapterImages !== 'undefined' ? chapterImages : [];"
}
```

For SeleniumBase-specific aliases, prefer the generic `browser_*` keys. Existing code still supports `seleniumbase_wait_selector`, `seleniumbase_wait_seconds`, and `seleniumbase_headless`.

## Adapter Template: Single Chapter List + XPath Images

```python
from urllib.parse import quote

from downloader.browser.modes import REQUESTS_MODE
from downloader.comic import ComicSource
from downloader.sources.templates import (
    ConfigurableSearchMixin,
    SingleBookChapterInfoMixin,
    XPathImageSourceMixin,
)


class ExampleComic(
    ConfigurableSearchMixin,
    SingleBookChapterInfoMixin,
    XPathImageSourceMixin,
    ComicSource,
):
    name = 'Example'
    base_url = 'https://www.example.com'
    browser_mode = REQUESTS_MODE
    download_interval = 2
    config_file = 'example.json'
    enable = True

    single_book_name = 'Serial'
    require_absolute_image_url = False

    def _build_search_url(self, keyword: str) -> str:
        return f'{self.base_url}/search?q={quote(keyword)}'

    def _append_metadata(self, root, comic):
        author = self._first_xpath_value(root, self.config['info_author_xpath'])
        if isinstance(author, str) and author:
            comic.metadata.append({'k': 'Author', 'v': author})

        status = self._first_xpath_value(root, self.config['info_status_xpath'])
        if isinstance(status, str) and status:
            comic.metadata.append({'k': 'Status', 'v': status})

        genres = [
            node.text.strip()
            for node in root.xpath(self.config['info_genre_xpath'])
            if getattr(node, 'text', None) and node.text.strip()
        ]
        if genres:
            comic.metadata.append({'k': 'Genre', 'v': ' | '.join(genres)})
```

Notes:

- Inherit mixins before `ComicSource`.
- Override `_build_search_url()` when keyword quoting or URL shape is site-specific.
- `SingleBookChapterInfoMixin` implements `info()` and chapter parsing from config.
- `XPathImageSourceMixin` implements `__parse_imgs__()` from `imgs_xpath`.

## Adapter Template: Grouped Chapters + JS Images

```python
from urllib.parse import quote

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue]

from downloader.browser.modes import SELENIUMBASE_MODE
from downloader.comic import ComicSource, logger
from downloader.sources.templates import (
    ConfigurableSearchMixin,
    GroupedChapterInfoMixin,
    JsImageSourceMixin,
)


class ExampleComic(
    ConfigurableSearchMixin,
    GroupedChapterInfoMixin,
    JsImageSourceMixin,
    ComicSource,
):
    name = 'Example'
    base_url = 'https://www.example.com'
    browser_mode = SELENIUMBASE_MODE
    browser_wait_selector = '.page-main'
    browser_wait_seconds = 60.0
    browser_headless = False
    download_interval = 5
    download_requires_driver = True
    config_file = 'example.json'
    enable = True

    search_url_template = '{base_url}/search/?keywords={keyword}'
    search_root_xpath = '//div[contains(@class,"page-main")]'
    search_count_xpath = './/h4[@class="result-count"]'
    reverse_volumes = True

    def _build_search_url(self, keyword: str) -> str:
        return self.search_url_template.format(base_url=self.base_url, keyword=quote(keyword))

    def _append_metadata(self, root, comic):
        for meta in root.xpath(self.config['info_meta_xpath']):
            self._append_metadata_item(comic, meta)

    def _append_metadata_item(self, comic, meta):
        try:
            key_node = meta.find('span')
            value_node = meta.find('a')
            if value_node is None:
                value_node = meta.find('em')
            key = ''.join(key_node.itertext()).strip().rstrip(':') if key_node is not None else ''
            value = ''.join(value_node.itertext()).strip() if value_node is not None else ''
            if key and value:
                comic.metadata.append({'k': key, 'v': value})
        except Exception as error:
            logger.warning(
                'Failed to parse metadata node: {}, error: {}',
                etree.tostring(meta, encoding='unicode'),
                error,
                exc_info=True,
            )
```

If the JS image data is a list of dictionaries, use `JsDictImageSourceMixin` instead of `JsImageSourceMixin` and set `image_dict_url_key` when the URL key is not `url`.

When working with lxml elements, check `is None` explicitly instead of using `or`: an element without child elements is falsy even when it contains text.

## Custom Method Guidelines

Write a custom full `search()`, `info()`, or `__parse_imgs__()` only when mixins cannot express the site.

When custom code is needed:

- Import models from `downloader.comic`: `Comic`, `ComicBook`, `ComicVolume`, `ComicSource`, `logger`.
- Import shared parsing helpers from `downloader.sources.parsing`: `finalize_comic_info`, `http_url`, `node_text`, `parse_warning`.
- Use `self.__parse_html__(url)` for HTML parsing so source profile browser settings apply.
- Use `self.parse_xpath_list(root, xpath, extract_map)` for repeated list extraction.
- Use `node_text(node)`, `''.join(node.itertext())`, or `node.xpath('string()')` instead of `node.text_content()`.
- Use `self.absolute_url(url_part)` if the adapter inherits one of the source template mixins; otherwise use `http_url(url_part, base_url)`.
- In `search()`, set `self.search_error = '<reason>'` when a page cannot be fetched or the expected container is missing, so `search_with_diagnostics()` surfaces it to the shell.
- Return an empty list instead of raising from `search()` or `__parse_imgs__()` when a page cannot be parsed.
- Return `None` from `info()` when the comic title cannot be parsed; otherwise finish with `return finalize_comic_info(comic, url)` to normalize/deduplicate chapter links and collect `parse_warnings`.

### Optional: Search Pagination

If the site paginates search results, set `supports_search_pagination = True` on the class, populate `self.search_next_url` during search, and implement `search_next_page(self, keyword: str, page_url: str) -> list[Comic]` with URL validation (see `downloader/sources/adapters/manhuagui.py` for the reference implementation).

## Registration & Fixtures

Add a registry entry in `downloader/sources/registry.py`:

```python
SOURCE_DEFINITIONS = (
    # ...
    SourceDefinition('example', 'ExampleComic'),
)
```

Use optional flags when needed:

```python
SourceDefinition(
    'example',
    'ExampleComic',
    enabled=False,
    deprecated=True,
    capabilities=SourceCapabilities(search=True, info=True, download=True),
),
```

Add the same source name to `configs/runtime.sample.json`:

```json
{
  "sources": {
    "example": {
      "enabled": true,
      "browser_mode": "requests"
    }
  }
}
```

The sample file contains all source names. Keep its existing entries and add the new one in registry order. Also add `'example'` to the expected set in `test_runtime_sample_matches_known_sources()` in `tests/test_sources.py`.

### Detail Contract Fixture (Default-Enabled Sources)

`tests/test_source_catalog_fixtures.py` asserts that every default-enabled source has a synthetic detail-page fixture at `tests/fixtures/sources/{module_name}-info.html` and is listed in `SOURCE_NAMES`. `HTML_SOURCES = SOURCE_NAMES[:-1]` excludes only the API-backed `manhuafree` source, so insert a new HTML source before `manhuafree` rather than appending it to the end. API-backed sources need their own fixture and test branch.

The fixture must satisfy these contract expectations (using the adapter's XPaths):

- Comic title parses as `星海纪行` (nested elements inside the title node are encouraged to verify `node_text()`).
- Exactly 1 chapter group with 2 chapters in reading order: `第一话` (`/chapter/1`) and `第二话` (`/chapter/2`).
- Normal parsing produces no parse warnings (`comic.parse_warnings == []`).
- Chapter `<a>` tags carry `data-chapter="1"` and `data-chapter="2"` so the shared parametrized tests can mutate links (e.g., bad `javascript:` href, protocol-relative href, duplicate href).
- Note: if the adapter sets `reverse_volumes = True`, list `第二话` before `第一话` in the fixture HTML so reversed output is `['第一话', '第二话']`.

```html
<!doctype html>
<html>
  <body>
    <div class="info-card"><h1><span>星海</span>纪行</h1></div>
    <div class="chapter-wrap">
      <a data-chapter="2" href="/chapter/2"><span>第二话</span></a>
      <a data-chapter="1" href="/chapter/1"><span>第一话</span></a>
    </div>
  </body>
</html>
```

## Packaging

`downloader.spec` lists every adapter module explicitly in the `source_adapter_hiddenimports` tuple; it does not use `collect_submodules()` for adapters. Add the new module there:

```python
source_adapter_hiddenimports = (
    'downloader.sources.adapters',
    # ...
    'downloader.sources.adapters.example',
)
```

`tests/test_downloader_spec.py` asserts every adapter registered in `SOURCE_DEFINITIONS` is present in `hiddenimports`, and `tests/test_package_structure.py` checks the hardcoded `SOURCE_ADAPTER_MODULES` list. Add `'example'` to `SOURCE_ADAPTER_MODULES` in `tests/test_package_structure.py` too. Do not add legacy top-level hidden imports.

## Validation Commands

Run targeted checks first:

```bash
uv run python -m ruff check downloader/sources/adapters/example.py downloader/sources/registry.py tests/test_sources.py tests/test_source_catalog_fixtures.py
uv run python -m ruff format downloader/sources/adapters/example.py
uv run python -c "from downloader.sources import load_source_bindings; b = load_source_bindings(include_deprecated=True); print(sorted(b))"
uv run python -c "import requests; from downloader.sources import load_source_bindings; b = load_source_bindings(include_deprecated=True)['example']; s = b.source_class('.', requests.Session(), None, profile=b.profile); print(s.base_url, s.browser_mode, sorted(s.config))"
uv run python -m pytest tests/test_package_structure.py tests/test_sources.py tests/test_source_profiles.py tests/test_source_catalog_fixtures.py tests/test_source_verification.py tests/test_downloader_spec.py -q
```

Run the full suite when the change is not narrowly isolated:

```bash
uv run python -m pytest tests/ -q
```

## Live XPath Test Script

Run this against real URLs before finalizing when network access is available. Replace placeholders before running.

```bash
uv run python -c "
import io
import json
import sys

import requests
from lxml import etree

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

module_name = 'example'
search_url = 'https://www.example.com/search?q=test'
manga_url = 'https://www.example.com/comic/123'
chapter_url = 'https://www.example.com/comic/123/1'

with open(f'configs/{module_name}.json', encoding='utf-8') as file:
    config = json.load(file)

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    'Referer': config['base_url'],
}

parser = etree.HTMLParser()

def html_root(url):
    response = requests.get(url, headers=headers, timeout=30)
    response.raise_for_status()
    response.encoding = 'utf-8'
    return etree.HTML(response.text, parser)

root = html_root(search_url)
items = root.xpath(config['search_xpath'])
print(f'Search: {len(items)} results')
for item in items[:3]:
    name = item.xpath(config['search_extract']['name'])
    url = item.xpath(config['search_extract']['url'])
    print(f'  {name[0] if name else \"?\"} -> {url[0] if url else \"?\"}')

root = html_root(manga_url)
name = root.xpath(config['info_name_xpath'])
print(f'Name nodes: {len(name)}')
if 'info_chapters_xpath' in config:
    chapters = root.xpath(config['info_chapters_xpath'])
    print(f'Chapters: {len(chapters)}')
if 'info_books_xpath' in config:
    books = root.xpath(config['info_books_xpath'])
    print(f'Books: {len(books)}')
    if books:
        vols = books[0].xpath(config['info_vols_xpath'])
        print(f'First book volumes: {len(vols)}')

if 'imgs_xpath' in config:
    root = html_root(chapter_url)
    imgs = root.xpath(config['imgs_xpath'])
    print(f'Images: {len(imgs)}')
    for img in imgs[:2]:
        print(f'  {img if isinstance(img, str) else etree.tostring(img, encoding=\"unicode\")[:100]}')
else:
    print('JS image config detected; validate through the adapter with an initialized browser.')
"
```
