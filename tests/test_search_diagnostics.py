from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from typing import cast
from urllib.parse import parse_qs, urlsplit

import main as main_module
import pytest
import requests
from requests.adapters import HTTPAdapter
from rich.console import Console

import downloader.shell as shell_module
from downloader.browser.manager import DriverManager
from downloader.browser.modes import SELENIUMBASE_MODE
from downloader.browser.page_loading import PageLoadResult
from downloader.comic import ComicSource
from downloader.models import Comic, SourceSearchResult
from downloader.runtime_config import RuntimeConfig
from downloader.shell import (
    SEARCH_BROWSER_WAIT_SECONDS,
    SEARCH_HTTP_TIMEOUT_SECONDS,
    SearchTask,
    Shell,
    _run_search_parallel,
)
from downloader.sources.adapters.dmzj import DmzjComic
from downloader.sources.adapters.dumanwu import DumanwuComic
from downloader.sources.adapters.manhuafree import ManhuafreeComic
from downloader.sources.adapters.manhuagui import ManhuaguiComic
from downloader.sources.adapters.maofly import MaoflyComic
from downloader.sources.profiles import SourceBinding, SourceProfile
from downloader.sources.templates import ConfigurableSearchMixin
from downloader.tui import TerminalPresenter


class FakeHttp:
    def __init__(self, html='<main></main>', error=None):
        self.html = html
        self.error = error
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if self.error:
            raise self.error
        response = requests.Response()
        response.status_code = 200
        response._content = self.html.encode()
        response.url = url
        return response

    def post(self, url, **kwargs):
        return self.get(url, **kwargs)


class ConfigSource(ConfigurableSearchMixin, ComicSource):
    name = 'Fixture'
    base_url = 'https://example.test'
    search_url_template = '{base_url}/search?q={keyword}'
    search_root_xpath = '//main'

    def info(self, url):
        return None

    def __parse_imgs__(self, url):
        return []


def make_source(tmp_path, http):
    source = ConfigSource(str(tmp_path), http, None)
    source.config = {
        'search_xpath': './/a',
        'search_extract': {'url': './@href', 'name': './text()'},
    }
    return source


def test_swallowed_network_error_is_visible_in_diagnostic_search(tmp_path):
    source = make_source(tmp_path, FakeHttp(error=requests.Timeout('network timed out')))
    response = source.search_with_diagnostics('漫画')
    assert response.comics == []
    assert response.error_message is not None
    assert 'network timed out' in response.error_message
    assert source.last_page_load_result is not None
    assert source.last_page_load_result.failure_reason == 'page_load_failed'


def test_browser_failure_reports_http_reason(tmp_path, monkeypatch):
    source = make_source(tmp_path, FakeHttp())
    monkeypatch.setattr(
        source,
        '_load_page_for_legacy_parse_html',
        lambda request: PageLoadResult(
            failure_reason='browser_adapter_required',
            status_code=429,
        ),
    )
    response = source.search_with_diagnostics('漫画')
    assert response.error_message is not None
    assert '429' in response.error_message
    assert response.error_message is not None
    assert 'browser_adapter_required' in response.error_message


def test_valid_empty_results_clear_previous_failure(tmp_path):
    source = make_source(tmp_path, FakeHttp())
    source.search_error = 'previous failure'
    source.last_parse_error = 'previous parse error'
    source.last_page_load_result = PageLoadResult(failure_reason='previous failure')
    response = source.search_with_diagnostics('漫画')
    assert response.comics == []
    assert response.error_message is None


def test_changed_page_structure_is_not_reported_as_empty_success(tmp_path):
    source = make_source(tmp_path, FakeHttp('<html><body>login page</body></html>'))
    response = source.search_with_diagnostics('漫画')
    assert response.comics == []
    assert response.error_message is not None
    assert '内容区域' in response.error_message


def test_invalid_xpath_is_reported_even_when_parser_swallows_exception(tmp_path):
    source = make_source(tmp_path, FakeHttp())
    source.config['search_xpath'] = '//['
    response = source.search_with_diagnostics('漫画')
    assert response.error_message is not None
    assert 'XPath' in response.error_message


def test_partial_results_survive_item_parse_failure(tmp_path, monkeypatch):
    source = make_source(
        tmp_path, FakeHttp('<main><a href="/1">one</a><a href="/2">two</a></main>')
    )
    parse = source._comic_from_search_item

    def parse_item(item):
        if item['url'] == '/2':
            raise ValueError('changed item')
        return parse(item)

    monkeypatch.setattr(source, '_comic_from_search_item', parse_item)
    response = source.search_with_diagnostics('漫画')
    assert len(response.comics) == 1
    assert response.comics[0].url == 'https://example.test/1'
    assert response.error_message is not None
    assert 'changed item' in response.error_message


def test_special_characters_are_one_search_keyword(tmp_path):
    http = FakeHttp()
    source = make_source(tmp_path, http)
    keyword = '漫画 & a/b # 特别篇'
    source.search_with_diagnostics(keyword)
    parsed = urlsplit(http.urls[0])
    assert parse_qs(parsed.query) == {'q': [keyword]}
    assert parsed.fragment == ''


def search_task(name, function, *, driver=False, unavailable=None):
    return SearchTask(
        name,
        ConfigSource,
        SourceProfile(name, 'ConfigSource', True, False),
        function,
        driver,
        name,
        unavailable_reason=unavailable,
    )


def test_parallel_progress_is_emitted_while_another_source_is_still_waiting():
    slow_started = threading.Event()
    release_slow = threading.Event()
    progress = []

    def slow(keyword):
        slow_started.set()
        assert release_slow.wait(3), (
            'fast completion was not reported while slow source was waiting'
        )
        return []

    def fast(keyword):
        assert slow_started.wait(3)
        return []

    def completed(outcome):
        progress.append(outcome.source_name)
        if outcome.source_name == 'fast':
            release_slow.set()

    outcomes = _run_search_parallel(
        [search_task('slow', slow), search_task('fast', fast)],
        '漫画',
        None,
        threading.Lock(),
        max_workers=2,
        on_complete=completed,
    )
    assert progress == ['fast', 'slow']
    assert all(outcome.ok for outcome in outcomes)


def test_serial_search_emits_progress_for_each_source():
    progress = []
    _run_search_parallel(
        [search_task('first', lambda _: []), search_task('second', lambda _: [])],
        '漫画',
        None,
        threading.Lock(),
        max_workers=1,
        on_complete=lambda outcome: progress.append(outcome.source_name),
    )
    assert progress == ['first', 'second']


def test_known_unavailable_search_never_calls_source_or_driver():
    task = search_task(
        'disabled',
        lambda _: pytest.fail('unavailable source was executed'),
        driver=True,
        unavailable='需要验证码',
    )
    outcome = _run_search_parallel([task], '漫画', None, None)[0]
    assert outcome.state == 'skipped'
    assert outcome.error_message == '需要验证码'
    assert outcome.ok is False


def test_runner_preserves_partial_results_and_total_before_optional_limit():
    comics = [Comic() for _ in range(15)]
    outcome = _run_search_parallel(
        [
            search_task('fixture', lambda _: SourceSearchResult(comics, '部分条目缺失')),
        ],
        '漫画',
        10,
        None,
    )[0]
    assert len(outcome.results) == 10
    assert outcome.total_count == 15
    assert outcome.state == 'partial'
    assert outcome.ok is False


@pytest.mark.parametrize(
    'source_class',
    [
        DumanwuComic,
        ManhuafreeComic,
        ManhuaguiComic,
        MaoflyComic,
        DmzjComic,
    ],
)
def test_custom_adapters_do_not_hide_network_failures_as_empty_success(tmp_path, source_class):
    source = source_class(str(tmp_path), FakeHttp(error=requests.Timeout('网络超时')), None)
    source.browser_mode = 'requests'
    outcome = _run_search_parallel(
        [
            search_task('fixture', source.search_with_diagnostics),
        ],
        '漫画',
        None,
        None,
    )[0]
    assert outcome.state == 'failed'
    assert outcome.error_message is not None
    assert '网络超时' in outcome.error_message


@pytest.mark.parametrize(
    'source_class, html',
    [
        (
            DumanwuComic,
            '<div class="view-item"><div class="itemnar"><p><a href="/1" title="valid"/></p></div><div class="itemnar"><p/></div></div>',
        ),
        (
            MaoflyComic,
            '<div class="comic-main-section"><div class="comicbook-index"><a href="/1" title="valid"/></div><div class="comicbook-index"/></div>',
        ),
        (
            MaoflyComic,
            '<div class="comic-main-section"><div class="comicbook-index"><a href="/1" title="valid"/></div><div class="comicbook-index"><a/></div></div>',
        ),
        (
            ManhuaguiComic,
            '<div class="book-result"><ul><li><div><a href="/1" title="valid"/></div></li><li/></ul></div>',
        ),
    ],
)
def test_manual_adapters_preserve_valid_entries_when_another_entry_is_broken(
    tmp_path, source_class, html
):
    source = source_class(str(tmp_path), FakeHttp(html), None)
    source.browser_mode = 'requests'
    response = source.search_with_diagnostics('漫画')
    assert len(response.comics) == 1
    assert response.comics[0].name == 'valid'
    assert response.error_message is not None
    assert '部分搜索条目' in response.error_message


def test_explicit_empty_result_page_is_not_a_structure_failure(tmp_path):
    source = ManhuaguiComic(
        str(tmp_path),
        cast(requests.Session, FakeHttp('<div class="no-result">没有找到</div>')),
        None,
    )
    source.browser_mode = 'requests'
    response = source.search_with_diagnostics('漫画')
    assert response.comics == []
    assert response.error_message is None


def test_cli_real_http_search_reports_failed_source_and_keeps_all_other_results(
    tmp_path, monkeypatch, capsys
):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith('/bad/'):
                self.send_error(500)
                return
            html = (
                '<main>'
                + ''.join(f'<a href="/comic/{i}">漫画{i:03d}</a>' for i in range(1, 26))
                + '</main>'
            )
            data = html.encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    class HttpSource(ConfigSource):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.config = {
                'search_xpath': './/a',
                'search_extract': {'url': './@href', 'name': './text()'},
            }

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bindings = {
        name: SourceBinding(
            name,
            HttpSource,
            SourceProfile(
                name,
                'HttpSource',
                True,
                False,
                base_url=f'http://127.0.0.1:{server.server_port}/{name}',
            ),
        )
        for name in ('ok', 'bad')
    }
    monkeypatch.setattr(Shell, '_discover_source_bindings', lambda *a, **kw: bindings)
    monkeypatch.setattr(sys, 'argv', ['comic_downloader', str(tmp_path), 'search', '漫画 & #'])
    try:
        assert main_module.main() == 0
        output = capsys.readouterr().out
        assert '各源最近搜索请求' in output
        assert '500' in output
        assert '漫画025' in output
        assert '结果可能不完整' in output
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_parallel_search_skips_timed_out_source_and_returns_fast_results():
    release_hung = threading.Event()
    hung_cancel = threading.Event()
    ticks: list[tuple[list[str], int, int]] = []

    def hung(_keyword):
        release_hung.wait(5)
        return []

    def fast(_keyword):
        comic = Comic()
        comic.name = '快源漫画'
        comic.url = 'https://example.test/fast/1'
        return [comic]

    hung_task = SearchTask(
        'hung',
        ConfigSource,
        SourceProfile('hung', 'ConfigSource', True, False),
        hung,
        False,
        '卡死源',
        timeout_seconds=0.12,
        cancel_event=hung_cancel,
    )
    fast_task = SearchTask(
        'fast',
        ConfigSource,
        SourceProfile('fast', 'ConfigSource', True, False),
        fast,
        False,
        '快源',
        timeout_seconds=2.0,
    )

    start = time.perf_counter()
    try:
        outcomes = _run_search_parallel(
            [hung_task, fast_task],
            '漫画',
            None,
            threading.Lock(),
            max_workers=2,
            poll_interval=0.02,
            on_tick=lambda waiting, done, total, _elapsed: ticks.append((waiting, done, total)),
        )
        elapsed = time.perf_counter() - start
    finally:
        release_hung.set()

    by_source = {outcome.source_name: outcome for outcome in outcomes}
    assert elapsed < 1.5
    assert by_source['fast'].ok is True
    assert len(by_source['fast'].results) == 1
    assert by_source['hung'].state == 'failed'
    assert by_source['hung'].error_message is not None
    assert '搜索超时' in by_source['hung'].error_message
    assert hung_cancel.is_set() is True
    assert any('卡死源' in waiting for waiting, _, _ in ticks)


def test_search_skips_implicit_seleniumbase_fallback_and_uses_no_retry_short_timeout(
    tmp_path, monkeypatch
):
    observed: dict[str, object] = {}

    class BlockedSource(ConfigSource):
        def _seleniumbase_context(self):
            raise AssertionError('search should not launch implicit SeleniumBase fallback')

        def search(self, keyword):
            adapter = cast(HTTPAdapter, self.http.get_adapter('https://'))
            observed['retry_total'] = adapter.max_retries.total
            observed['http_timeout_seconds'] = self.http_timeout_seconds
            observed['allow_browser_fallback'] = self.allow_browser_fallback
            observed['max_browser_wait_seconds'] = self.max_browser_wait_seconds
            return super().search(keyword)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(403)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    binding = SourceBinding(
        'blocked',
        BlockedSource,
        SourceProfile(
            'blocked',
            'BlockedSource',
            True,
            False,
            base_url=f'http://127.0.0.1:{server.server_port}',
        ),
    )
    shell = Shell(str(tmp_path))
    try:
        search_fn = shell._build_search_func(binding, uses_driver=False)
        result = search_fn('漫画')
    finally:
        shell.context.destroy()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.comics == []
    assert result.error_message is not None
    assert 'HTTP 403' in result.error_message
    assert '跳过浏览器回退' in result.error_message
    assert observed['retry_total'] == 0
    assert observed['http_timeout_seconds'] == SEARCH_HTTP_TIMEOUT_SECONDS
    assert observed['allow_browser_fallback'] is False
    assert observed['max_browser_wait_seconds'] == SEARCH_BROWSER_WAIT_SECONDS


def test_search_driver_worker_keeps_driver_messages_out_of_terminal_and_caps_wait(
    tmp_path, monkeypatch
):
    captured: dict[str, object] = {}

    class DriverSearchSource(ConfigSource):
        def search(self, keyword):
            captured['max_browser_wait_seconds'] = self.max_browser_wait_seconds
            captured['has_cancel_event'] = self.page_load_cancel_event is not None
            return []

    def fake_init_driver(self, source_or_class=None):
        self.presenter.print('已初始化 SeleniumBase 浏览器会话')
        self.current_driver = object()
        return True

    monkeypatch.setattr(DriverManager, 'init_driver', fake_init_driver)

    output = StringIO()
    shell = Shell(str(tmp_path))
    shell.presenter = TerminalPresenter(
        Console(file=output, force_terminal=False, color_system=None, width=120)
    )
    binding = SourceBinding(
        'browser_source',
        DriverSearchSource,
        SourceProfile(
            'browser_source',
            'DriverSearchSource',
            True,
            False,
            browser_mode=SELENIUMBASE_MODE,
            browser_wait_seconds=60.0,
        ),
    )
    cancel_event = threading.Event()
    try:
        search_fn = shell._build_search_func(binding, uses_driver=True, cancel_event=cancel_event)
        search_fn('漫画')
    finally:
        shell.context.destroy()

    assert captured == {
        'max_browser_wait_seconds': SEARCH_BROWSER_WAIT_SECONDS,
        'has_cancel_event': True,
    }
    assert '正在初始化浏览器驱动' not in output.getvalue()
    assert 'SeleniumBase' not in output.getvalue()


def test_shell_do_s_completes_quickly_when_one_source_hangs(tmp_path, monkeypatch):
    release_hung = threading.Event()

    class FastSource(ConfigSource):
        name = '快源'

        def search(self, keyword):
            comic = Comic()
            comic.name = '及时结果'
            comic.url = 'https://example.test/fast/1'
            return [comic]

    class HungSource(ConfigSource):
        name = '卡死源'

        def search(self, keyword):
            release_hung.wait(5)
            return []

    bindings = {
        'fast': SourceBinding('fast', FastSource, SourceProfile('fast', 'FastSource', True, False)),
        'hung': SourceBinding('hung', HungSource, SourceProfile('hung', 'HungSource', True, False)),
    }
    monkeypatch.setattr(Shell, '_discover_source_bindings', lambda *a, **kw: bindings)
    monkeypatch.setattr(shell_module, 'SEARCH_SOURCE_TIMEOUT_SECONDS', 0.15)
    monkeypatch.setattr(shell_module, 'SEARCH_POLL_INTERVAL_SECONDS', 0.02)

    shell = Shell(str(tmp_path))
    shell.plain = True
    output = StringIO()
    shell.presenter = TerminalPresenter(
        Console(file=output, force_terminal=False, color_system=None, width=120)
    )
    start = time.perf_counter()
    try:
        shell.do_s('猎人')
        elapsed = time.perf_counter() - start
    finally:
        release_hung.set()
        shell.context.destroy()

    assert elapsed < 1.5
    assert shell.last_command_ok is True
    assert [comic.name for comic in shell.context.searched_results] == ['及时结果']
    rendered = output.getvalue()
    assert '及时结果' in rendered
    assert '搜索超时' in rendered


def test_shell_applies_configured_and_cli_search_timeouts(tmp_path, monkeypatch):
    bindings = {
        'http_a': SourceBinding(
            'http_a', ConfigSource, SourceProfile('http_a', 'ConfigSource', True, False)
        ),
        'http_b': SourceBinding(
            'http_b', ConfigSource, SourceProfile('http_b', 'ConfigSource', True, False)
        ),
        'browser_a': SourceBinding(
            'browser_a',
            ConfigSource,
            SourceProfile(
                'browser_a',
                'ConfigSource',
                True,
                False,
                browser_mode=SELENIUMBASE_MODE,
                browser_wait_seconds=60.0,
            ),
        ),
    }
    monkeypatch.setattr(Shell, '_discover_source_bindings', lambda *a, **kw: bindings)

    config = RuntimeConfig.from_mapping(
        {
            'search': {
                'timeout_seconds': 9.0,
                'driver_timeout_seconds': 25.0,
                'http_timeout_seconds': 7.0,
                'browser_wait_seconds': 11.0,
            },
            'sources': {
                'http_b': {'search_timeout_seconds': 4.0},
                'browser_a': {'search_timeout_seconds': 40.0},
            },
        }
    )
    shell = Shell(str(tmp_path), runtime_config=config)
    try:
        tasks = {task.source_name: task for task in shell._build_search_tasks()}
        assert tasks['http_a'].timeout_seconds == 9.0
        assert tasks['http_b'].timeout_seconds == 4.0
        assert tasks['browser_a'].timeout_seconds == 40.0
        assert shell._search_http_timeout(9.0) == 7.0
        assert shell._search_http_timeout(4.0) == 4.0
        assert shell._search_browser_wait_seconds(40.0) == 11.0
        assert shell._overall_search_timeout(list(tasks.values())) == 40.0
    finally:
        shell.context.destroy()

    cli_override = config.with_search_overrides(timeout_seconds=6.0, driver_timeout_seconds=18.0)
    shell_cli = Shell(str(tmp_path), runtime_config=cli_override)
    try:
        tasks_cli = {task.source_name: task for task in shell_cli._build_search_tasks()}
        assert tasks_cli['http_a'].timeout_seconds == 6.0
        assert tasks_cli['http_b'].timeout_seconds == 6.0
        assert tasks_cli['browser_a'].timeout_seconds == 18.0
        assert shell_cli._overall_search_timeout(list(tasks_cli.values())) == 18.0
    finally:
        shell_cli.context.destroy()
