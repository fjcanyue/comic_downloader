from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from downloader.models import Comic, ComicBook, ComicVolume
from downloader.search_browser.loader import PreviewWorker
from downloader.search_browser.state import (
    BrowserState,
    CatalogTarget,
    Detail,
    DownloadAction,
    NextPageAction,
    SearchItem,
    detail_lines,
)
from downloader.search_browser.view import SearchBrowser


def items(count=8):
    return tuple(
        SearchItem(i, 'fixture', f'https://example.test/{i}', f'[red]漫画{i}', '作者')
        for i in range(count)
    )


def comic_detail(name='已加载漫画'):
    comic = Comic()
    comic.name = name
    book = ComicBook()
    book.name = '正篇'
    book.vols = [ComicVolume(f'第{i}话', f'https://example.test/v/{i}') for i in range(100)]
    comic.books = [book]
    return comic


class ScreenOutput(DummyOutput):
    def __init__(self, columns=120, rows=30):
        self.size = Size(rows=rows, columns=columns)

    def get_size(self):
        return self.size


async def until(predicate):
    for _ in range(300):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError('browser interaction timed out')


async def exercise(scenario, *, state=None, load=None, output=None):
    state = state or BrowserState(items(), '漫画', 1)
    worker = PreviewWorker(load or (lambda item, stop: comic_detail(item.name)))
    with create_pipe_input() as pipe:
        browser = SearchBrowser(
            state, worker, 'D:/Comics', False, input=pipe, output=output or ScreenOutput()
        )
        browser.app.ttimeoutlen = 0.02
        run = asyncio.create_task(browser.app.run_async(pre_run=browser.start))
        try:
            await until(lambda: browser.app.is_running)
            return await scenario(browser, pipe, run)
        finally:
            browser._finish()
            if not run.done():
                await asyncio.wait_for(run, 3)
            browser.close()
            assert not worker.alive


def test_filter_preserves_original_number_and_download_identity():
    state = BrowserState(items(30), '漫画', 3)
    state.apply_filter('漫画12 FIXTURE')
    assert len(state.indices) == 1
    assert state.current is not None
    assert state.current.index == 12
    action = state.action()
    assert action is not None
    assert action == DownloadAction(3, items(30)[12])
    comics = []
    for item in items(30):
        comic = Comic()
        comic.source, comic.url = item.key
        comics.append(comic)
    assert action.matches(3, comics)
    assert not action.matches(4, comics)
    comics[12].url = 'https://example.test/changed'
    assert not action.matches(3, comics)
    state.apply_filter('不存在')
    assert state.current is None and state.action() is None
    state.apply_filter('')
    assert len(state.indices) == 30


@pytest.mark.parametrize('width', [48, 80, 120])
def test_website_page_key_shows_named_source_and_works_with_zero_matches(width):
    state = BrowserState(items(), '漫画', 3, page_urls={'manhuagui': 'page2'})

    async def scenario(browser, pipe, run):
        def title_drawn():
            screen = browser.app.renderer.last_rendered_screen
            return screen and any(
                'm 加载 manhuagui 下一页' in ''.join(row[x].char for x in sorted(row))
                for row in screen.data_buffer.values()
            )

        await until(title_drawn)
        pipe.send_text('/missing\r')
        await until(lambda: state.current is None)
        assert not run.done() and state.filter_text == 'missing'
        pipe.send_text('mm')
        assert await asyncio.wait_for(run, 3) == NextPageAction(3, 'manhuagui', 'page2')

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(width, 24)))


def test_page_key_does_not_load_from_detail_confirmation_or_exhausted_source():
    state = BrowserState(items(), '漫画', 1, page_urls={'fixture': None, 'other': 'page2'})

    async def scenario(browser, pipe, run):
        pipe.send_text('m')
        await until(lambda: '选中' in state.message)
        pipe.send_text('\tm')
        await until(lambda: state.focus == 'details')
        state.page_urls['fixture'] = 'page3'
        pipe.send_text('mdm')
        await until(lambda: browser.confirmation is not None)
        pipe.send_text('\r\tm')
        assert await asyncio.wait_for(run, 3) == NextPageAction(1, 'fixture', 'page3')

    asyncio.run(exercise(scenario, state=state))


def test_jump_to_new_recomputes_matches_after_filter_changes_without_fetching():
    state = BrowserState(items(30), '漫画', 1, appended_from=20)

    async def scenario(browser, pipe, run):
        pipe.send_text('j')
        await until(lambda: state.current == state.items[20])
        pipe.send_text('/漫画1\rj')
        await until(lambda: '没有匹配' in state.message)
        assert state.current == state.items[1]
        assert '跳到新增' not in browser._footer()
        pipe.send_text('/\x15漫画23\rj')  # Ctrl-U replaces the existing filter.
        await until(lambda: state.current == state.items[23])
        assert '跳到新增' in browser._footer() and browser.worker.thread is None
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(48, 24)))


def test_detail_cache_is_bounded_and_keeps_full_catalog_warnings_literal():
    state = BrowserState(items(30), '漫画', 1)
    comic = comic_detail()
    comic.parse_warnings = ['[red]部分目录缺失[/]']
    lines = detail_lines(state.items[0], comic)
    assert any('部分目录缺失' in line for line in lines)
    assert any('第99话' in line for line in lines)
    for item in state.items:
        state.remember(item, Detail(lines, comic))
    assert len(state.details) == 20
    assert state.items[0].key not in state.details


def test_enter_preview_and_default_cancel_never_download_or_change_selection():
    calls = []

    def load(item, stop):
        calls.append(item.index)
        return comic_detail()

    async def scenario(browser, pipe, run):
        pipe.send_text('\x1b[B\r')
        await until(
            lambda: browser.state.details.get(items()[1].key) is not None
            and browser.state.details[items()[1].key].comic is not None
        )
        assert calls == [1]
        pipe.send_text('dd')
        await until(lambda: browser.confirmation is not None)
        assert browser.confirmation.item.index == 1
        pipe.send_text('\x1b[B/dq')
        await asyncio.sleep(0.1)
        assert browser.state.current.index == 1
        assert browser.confirmation.item.index == 1
        assert not browser.editing
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text('\r')
        await until(lambda: browser.confirmation is None)
        assert not run.done()
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None
        assert calls == [1]

    asyncio.run(exercise(scenario, load=load))


def test_confirm_download_without_preview_returns_exact_frozen_original_item_once():
    state = BrowserState(items(40), '漫画', 7, filter_text='漫画23')

    def no_preview(item, stop):
        pytest.fail('opening or confirming download must not request preview')

    async def scenario(browser, pipe, run):
        pipe.send_text('d')
        await until(lambda: browser.confirmation is not None)
        assert browser.confirmation.item.index == 23
        assert any('确认后获取目录' in line for line in browser.confirm_lines)
        assert any('D:/Comics' in line for line in browser.confirm_lines)
        pipe.send_text('\t')
        await until(lambda: browser.app.layout.has_focus(browser.download_button))
        pipe.send_text('\r\rdd')
        action = await asyncio.wait_for(run, 3)
        assert action == DownloadAction(7, state.items[23])
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state, load=no_preview))


def test_filter_text_d_and_q_do_not_trigger_actions_and_escape_restores_focus():
    async def scenario(browser, pipe, run):
        pipe.send_text('/dq')
        await until(lambda: browser.filter_input.text == 'dq')
        assert browser.confirmation is None
        assert browser.worker.thread is None
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        assert len(browser.state.indices) == 8
        pipe.send_text('/漫画5\r')
        await until(lambda: browser.state.filter_text == '漫画5')
        assert browser.state.current.index == 5
        pipe.send_text('d')
        await until(lambda: browser.confirmation is not None)
        pipe.send_text('\x1b')
        await until(lambda: browser.confirmation is None)
        assert browser.state.current.index == 5
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario))


def test_loading_does_not_block_selection_and_old_result_cannot_replace_new_details():
    started = threading.Event()
    release = threading.Event()

    def load(item, stop):
        if item.index == 0:
            started.set()
            assert release.wait(3)
        return comic_detail(f'详情{item.index}')

    async def scenario(browser, pipe, run):
        try:
            pipe.send_text('\r')
            await until(started.is_set)
            pipe.send_text('\x1b[B\r\x1b[B\r')
            await until(lambda: browser.state.current.index == 2)
            assert browser.worker.pending[1].index == 2
            pipe.send_text('d')
            await until(lambda: browser.confirmation is not None)
            frozen = browser.confirmation
            release.set()
            await until(lambda: browser.state.details[items()[2].key].comic is not None)
            assert browser._detail_lines()[0] == '详情2'
            assert browser.confirmation == frozen
            assert items()[1].key not in browser.state.details
            pipe.send_text('\x1b')
            await until(lambda: browser.confirmation is None)
            pipe.send_text('q')
            await asyncio.wait_for(run, 3)
        finally:
            release.set()

    asyncio.run(exercise(scenario, load=load))


@pytest.mark.parametrize('size', [(120, 30), (80, 24), (40, 24), (120, 12)])
def test_responsive_layout_highlight_scroll_and_resize_preserve_selection(size):
    output = ScreenOutput(*size)
    state = BrowserState(items(2000), '漫画', 1)

    async def scenario(browser, pipe, run):
        pipe.send_text('\x1b[F')  # End
        await until(lambda: state.selected == 1999)
        await until(lambda: browser.results.vertical_scroll > 0)
        screen = browser.app.renderer.last_rendered_screen
        assert any(
            'class:selected' in cell.style
            for row in screen.data_buffer.values()
            for cell in row.values()
        )
        assert browser.results.vertical_scroll > 0
        if size[0] >= 48 and size[1] >= 18:
            positions = screen.visible_windows_to_write_positions
            left, right = positions[browser.results], positions[browser.detail]
            if size[0] >= 110 and size[1] >= 20:
                assert right.xpos > left.xpos
            else:
                assert right.ypos > left.ypos
        pipe.send_text('\r')
        await until(
            lambda: state.current is not None
            and state.current.key in state.details
            and state.details[state.current.key].comic is not None
        )
        pipe.send_text('\t\x1b[F')
        await until(lambda: state.focus == 'details' and browser._detail_row() > 90)
        output.size = Size(rows=30, columns=120)
        browser.app.invalidate()
        await asyncio.sleep(0.1)
        assert state.current is not None and state.current.index == 1999
        pipe.send_text('q')
        await asyncio.wait_for(run, 3)

    asyncio.run(exercise(scenario, state=state, output=output))


def test_close_waits_visibly_for_active_request_and_discards_pending_request():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def load(item, stop):
        calls.append(item.index)
        started.set()
        assert release.wait(3)
        return comic_detail()

    async def scenario(browser, pipe, run):
        try:
            pipe.send_text('\r')
            await until(started.is_set)
            pipe.send_text('\x1b[B\rq')
            await until(lambda: browser.closing)
            assert not run.done()
            assert '等待当前详情请求结束' in browser._footer()
            assert browser.worker.pending is None
            release.set()
            assert await asyncio.wait_for(run, 3) is None
            assert calls == [0]
        finally:
            release.set()

    asyncio.run(exercise(scenario, load=load))


def test_error_retry_caches_success_and_keeps_literal_markup():
    calls = []

    def load(item, stop):
        calls.append(item)
        if len(calls) == 1:
            raise ValueError('[red]模拟网络失败[/]')
        return comic_detail('[red]成功[/]')

    async def scenario(browser, pipe, run):
        pipe.send_text('\r')
        await until(
            lambda: items()[0].key in browser.state.details
            and bool(browser.state.details[items()[0].key].error)
        )
        assert '[red]模拟网络失败[/]' in browser._detail_lines()
        pipe.send_text('r')
        await until(lambda: browser.state.details[items()[0].key].comic is not None)
        assert browser._detail_lines()[0] == '[red]成功[/]'
        pipe.send_text('\r\r')
        await asyncio.sleep(0.1)
        assert len(calls) == 2
        pipe.send_text('q')
        await asyncio.wait_for(run, 3)

    asyncio.run(exercise(scenario, load=load))


def test_empty_results_and_missing_source_cannot_download():
    state = BrowserState((replace(items()[0], source=''),), '漫画', 1)

    async def scenario(browser, pipe, run):
        pipe.send_text('d')
        await until(lambda: bool(state.message))
        assert browser.confirmation is None
        state.apply_filter('不存在')
        pipe.send_text('d\r')
        await asyncio.sleep(0.1)
        assert browser.confirmation is None and browser.worker.thread is None
        pipe.send_text('q')
        await asyncio.wait_for(run, 3)

    asyncio.run(exercise(scenario, state=state))


def test_ctrl_c_restores_application_and_stops_preview_worker():
    async def scenario():
        with create_pipe_input() as pipe:
            worker = PreviewWorker(lambda item, stop: comic_detail())
            browser = SearchBrowser(
                BrowserState(items(), '漫画', 1),
                worker,
                '.',
                False,
                input=pipe,
                output=ScreenOutput(),
            )

            async def run():
                try:
                    await browser.app.run_async(pre_run=browser.start)
                except KeyboardInterrupt:
                    return 'interrupted'
                finally:
                    browser.close()

            task = asyncio.create_task(run())
            await until(lambda: browser.app.is_running)
            pipe.send_text('\r')
            await until(lambda: bool(browser.state.details))
            pipe.send_text('\x03')
            assert await asyncio.wait_for(task, 3) == 'interrupted'
            assert not browser.app.is_running
            assert not worker.alive

    asyncio.run(scenario())


@pytest.mark.parametrize('width', [48, 80, 120])
def test_confirmation_uses_full_width_and_all_controls_remain_visible(width):
    async def scenario(browser, pipe, run):
        pipe.send_text('d')
        await until(lambda: browser.confirmation is not None)

        def drawn():
            screen = browser.app.renderer.last_rendered_screen
            return (
                screen
                and browser.download_button.window in screen.visible_windows_to_write_positions
            )

        await until(drawn)
        screen = browser.app.renderer.last_rendered_screen
        body = browser.dialog.body.children[0]
        position = screen.visible_windows_to_write_positions[body]
        assert position.width >= min(width - 6, 74)
        assert browser.app.layout.has_focus(browser.cancel_button)
        assert 'Esc 取消' in browser._footer()
        pipe.send_text('\x1b')
        await until(lambda: browser.confirmation is None)
        pipe.send_text('q')
        await asyncio.wait_for(run, 3)

    asyncio.run(exercise(scenario, output=ScreenOutput(width, 24)))


def test_long_details_and_confirmation_can_scroll_through_wrapped_lines():
    state = BrowserState(items(), '漫画', 1)
    state.remember(state.items[0], Detail(['长简介' * 100 + '末尾标记']))

    async def scenario(browser, pipe, run):
        pipe.send_text('\t\x1b[F')
        await until(lambda: browser._detail_row() > 10)
        await until(lambda: browser.detail.vertical_scroll > 0)
        assert browser.detail_control.wrapped()[-1].endswith('末尾标记')
        browser.output_path = 'D:/' + '很长的目录/' * 100 + '保存位置'
        pipe.send_text('d')
        await until(lambda: browser.confirmation is not None)
        await asyncio.sleep(0.1)
        pipe.send_text('\x1b[6~' * 20)
        await until(lambda: browser.confirm_row > 20)
        await until(lambda: browser.dialog.body.children[0].vertical_scroll > 0)
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text('\r')
        await until(lambda: browser.confirmation is None)
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(48, 24)))


@pytest.mark.parametrize('chapter', [None, 1, 3])
def test_details_v_confirms_exact_group_or_single_chapter_and_keeps_selection(chapter):
    comic = comic_detail()
    extra = ComicBook()
    extra.name = '番外'
    extra.vols = [ComicVolume(f'特别篇{i}', f'https://example.test/extra/{i}') for i in range(3)]
    comic.books.append(extra)
    state = BrowserState(items(), '漫画', 2)
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)
    logical_row = next(row for row, target in detail.targets.items() if target == (2, chapter))

    async def scenario(browser, pipe, run):
        pipe.send_text('\t\x1b[H')
        await until(lambda: state.focus == 'details')
        pipe.send_text('\x1b[B' * logical_row)
        await until(lambda: browser.detail_control.source_row() == logical_row)
        await until(lambda: browser.detail.vertical_scroll > 0)
        content = browser.detail_control.create_content(browser.detail_control.width, 20)
        assert content.get_line(detail.row)[0][0] == 'class:selected'
        pipe.send_text('v')
        await until(lambda: browser.confirmation is not None)
        frozen = browser.confirmation
        assert frozen.target == CatalogTarget.from_comic(comic, 2, chapter)
        assert f'等同命令：v {frozen.target.arguments}' in browser.confirm_lines
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text('vdr\x1b[B\r')  # Scroll the modal, then default-cancel.
        await until(lambda: browser.confirmation is None)
        assert detail.row == content.cursor_position.y
        assert state.focus == 'details' and browser.worker.thread is None
        pipe.send_text('v\t\r')
        assert await asyncio.wait_for(run, 3) == frozen

    asyncio.run(exercise(scenario, state=state))


def test_wrapped_chapter_selection_survives_resize_and_uses_original_number():
    comic = comic_detail()
    comic.books[0].vols[3].name = '长标题' * 70
    state = BrowserState(items(), '漫画', 1)
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)
    logical_row = next(row for row, target in detail.targets.items() if target == (1, 4))
    output = ScreenOutput(80, 24)

    async def scenario(browser, pipe, run):
        pipe.send_text('\t')
        await until(lambda: state.focus == 'details')
        first = browser.detail_control.source_rows.index(logical_row)
        pipe.send_text('\x1b[B' * (first + 1))  # Select the continuation of a wrapped title.
        await until(lambda: detail.row == first + 1)
        assert browser.detail_control.source_row() == logical_row
        output.size = Size(rows=30, columns=120)
        browser.app.invalidate()
        await until(lambda: browser.detail_control.width < 75)
        assert browser.detail_control.source_row() == logical_row
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '1 4 4'
        assert action.target.chapters == (
            (comic.books[0].vols[3].name, 'https://example.test/v/3'),
        )

    asyncio.run(exercise(scenario, state=state, output=output))


def test_v_ignores_non_catalog_rows_reports_empty_groups_and_filter_text():
    comic = Comic()
    empty = ComicBook()
    empty.name = '空卷'
    comic.books = [empty]
    state = BrowserState(items(), '漫画', 1)
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        pipe.send_text('v')
        await until(lambda: 'Tab' in state.message)
        assert browser.confirmation is None
        pipe.send_text('\tv')
        await until(lambda: '当前行不是' in state.message)
        pipe.send_text('\x1b[Fv')
        await until(lambda: '没有可下载' in state.message)
        pipe.send_text('lv')
        await until(lambda: 'Tab' in state.message)
        assert browser.confirmation is None
        pipe.send_text('/v')
        await until(lambda: browser.filter_input.text == 'v')
        assert browser.confirmation is None and browser.worker.thread is None
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_v_during_loading_and_failure_cannot_open_confirmation():
    release = threading.Event()

    def load(item, stop):
        assert release.wait(3)
        raise ValueError('模拟获取失败')

    async def scenario(browser, pipe, run):
        try:
            pipe.send_text('\r\tv')
            await until(lambda: '先按 Enter' in browser.state.message)
            assert browser.confirmation is None
            release.set()
            await until(lambda: bool(browser.state.details[items()[0].key].error))
            pipe.send_text('v')
            await asyncio.sleep(0.1)
            assert browser.confirmation is None
            pipe.send_text('q')
            assert await asyncio.wait_for(run, 3) is None
        finally:
            release.set()

    asyncio.run(exercise(scenario, load=load))


def select_chapter(browser, detail, group, chapter):
    browser.detail_control.wrapped()
    logical_row = next(row for row, target in detail.targets.items() if target == (group, chapter))
    detail.row = browser.detail_control.source_rows.index(logical_row)
    browser.app.invalidate()


@pytest.mark.parametrize(('start', 'end'), [(2, 5), (5, 2), (100, 100)])
@pytest.mark.parametrize('width', [48, 80, 120])
def test_range_keys_render_and_confirm_exact_chapters_with_default_cancel(start, end, width):
    comic = comic_detail()
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        select_chapter(browser, detail, 1, start)
        pipe.send_text(' ')
        await until(lambda: detail.range_start == (1, start))
        pipe.send_text(('\x1b[B' if end >= start else '\x1b[A') * abs(end - start))
        low, high = sorted((start, end))
        await until(lambda: browser._range_bounds() == (1, low, high))
        assert f'共 {high - low + 1} 话' in browser._message()
        await asyncio.sleep(0.1)
        screen = browser.app.renderer.last_rendered_screen
        if low != high:
            assert any(
                'class:range' in cell.style
                for row in screen.data_buffer.values()
                for cell in row.values()
            )
        pipe.send_text('v')
        await until(lambda: browser.confirmation is not None)
        frozen = browser.confirmation
        assert frozen.target.arguments == f'1 {low} {high}'
        assert len(frozen.target.chapters) == high - low + 1
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text(' \r')  # Space in the modal must not clear the range or confirm.
        await until(lambda: browser.confirmation is None)
        assert detail.range_start == (1, start) and not run.done()
        pipe.send_text('v\t\r')
        assert await asyncio.wait_for(run, 3) == frozen
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(width, 24)))


def test_range_rejects_other_groups_and_non_chapter_rows_and_can_be_cleared():
    comic = comic_detail()
    extra = ComicBook()
    extra.name = '番外'
    extra.vols = [ComicVolume('番外1', 'https://example.test/extra/1')]
    comic.books.append(extra)
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        select_chapter(browser, detail, 1, 2)
        pipe.send_text(' ')
        await until(lambda: detail.range_start is not None)
        for group, chapter in [(2, 1), (1, None)]:
            select_chapter(browser, detail, group, chapter)
            state.message = ''
            pipe.send_text('v')
            await until(lambda: '同一卷' in state.message)
            assert browser.confirmation is None
        pipe.send_text(' ')
        await until(lambda: detail.range_start is None)
        pipe.send_text('v')  # Whole-group behavior is restored after clearing.
        await until(lambda: browser.confirmation is not None)
        assert browser.confirmation.target.arguments == '1'
        pipe.send_text('\r')
        await until(lambda: browser.confirmation is None)
        pipe.send_text(' ')
        await until(lambda: '具体某一话' in state.message)
        assert detail.range_start is None
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_range_is_scoped_to_cached_comic_and_refresh_discards_it():
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic_detail())
    state.remember(state.items[0], detail)
    state.remember(state.items[1], Detail.from_comic(state.items[1], comic_detail()))

    async def scenario(browser, pipe, run):
        select_chapter(browser, detail, 1, 2)
        pipe.send_text(' ')
        await until(lambda: detail.range_start is not None)
        pipe.send_text('\t\x1b[B\t')
        await until(
            lambda: state.current is not None
            and state.current.index == 1
            and state.focus == 'details'
        )
        assert browser._range_bounds() is None
        assert browser._current_detail().range_start is None
        pipe.send_text('/漫画0\r\t')
        await until(
            lambda: state.current is not None
            and state.current.index == 0
            and state.focus == 'details'
        )
        assert browser._range_bounds() == (1, 2, 2)
        pipe.send_text('lr')  # Summary cannot be a range endpoint; refresh returns to details.
        await until(lambda: state.details[items()[0].key] is not detail)
        await until(lambda: state.details[items()[0].key].comic is not None)
        assert state.details[items()[0].key].range_start is None
        assert '起点已清除' in state.message
        pipe.send_text('/foo bar')
        await until(lambda: browser.filter_input.text.endswith('foo bar'))
        assert browser.confirmation is None
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_range_wrap_resize_preserves_endpoints_and_catalog_validation_checks_middle():
    comic = comic_detail()
    comic.books[0].vols[3].name = '很长的标题' * 50
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)
    output = ScreenOutput(80, 24)

    async def scenario(browser, pipe, run):
        select_chapter(browser, detail, 1, 2)
        pipe.send_text(' ')
        await until(lambda: detail.range_start is not None)
        select_chapter(browser, detail, 1, 4)
        browser._navigate(1)  # Continuation line of the same chapter.
        assert browser._range_bounds() == (1, 2, 4)
        output.size = Size(rows=30, columns=120)
        browser.app.invalidate()
        await until(lambda: browser.detail_control.width < 75)
        assert browser._range_bounds() == (1, 2, 4)
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '1 2 4'
        assert action.target.matches(comic)
        comic.books[0].vols[-1].name = '范围外改名'
        assert action.target.matches(comic)
        comic.books[0].vols[2].url += '/changed'
        assert not action.target.matches(comic)
        comic.books[0].vols = comic.books[0].vols[:3]
        assert not action.target.matches(comic)

    asyncio.run(exercise(scenario, state=state, output=output))


@pytest.mark.parametrize('width', [48, 80, 120])
def test_catalog_find_cycles_matches_and_downloads_original_chapter(width):
    comic = comic_detail()
    comic.books[0].vols[39].name = '星海 Special ' + '很长的标题' * 30
    comic.books[0].vols[89].name = '星海 SPECIAL 终章'
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)
    output = ScreenOutput(width, 24)

    async def scenario(browser, pipe, run):
        pipe.send_text('f正篇 星海 special\r')
        await until(lambda: detail.find_text == '正篇 星海 special' and not browser.editing)
        assert len(detail.find_rows) == 2
        assert browser._selected_target().arguments == '1 40 40'
        assert '1/2' in browser._message()
        assert len(detail.targets) == 101  # The catalog is never filtered or renumbered.
        pipe.send_text('n')
        await until(lambda: browser._selected_target().chapter == 90)
        assert '2/2' in browser._message()
        pipe.send_text('n')
        await until(lambda: browser._selected_target().chapter == 40)
        pipe.send_text('N')
        await until(lambda: browser._selected_target().chapter == 90)
        await asyncio.sleep(0.1)
        assert browser.detail.vertical_scroll > 0
        assert browser._range_row_style(detail.find_rows[0]) == 'class:match'
        output.size = Size(rows=30, columns=120 if width != 120 else 48)
        browser.app.invalidate()
        await asyncio.sleep(0.1)
        assert browser._selected_target().chapter == 90
        pipe.send_text('v')
        await until(lambda: browser.confirmation is not None)
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text('fgnN')  # Modal bindings must not navigate or edit the catalog.
        await asyncio.sleep(0.05)
        assert not browser.editing and browser.confirmation.target.chapter == 90
        pipe.send_text('\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '1 90 90'
        assert action.target.chapters == (
            (comic.books[0].vols[89].name, 'https://example.test/v/89'),
        )
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state, output=output))


def test_jump_keeps_range_anchor_and_confirms_original_range():
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic_detail())
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        pipe.send_text('g1 20\r ')
        await until(lambda: detail.range_start == (1, 20))
        pipe.send_text('g1 80\r')
        await until(lambda: browser._range_bounds() == (1, 20, 80))
        assert '共 61 话' in browser._message()
        pipe.send_text('v\r')
        await until(lambda: browser.confirmation is None and not browser.editing)
        assert detail.range_start == (1, 20)
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '1 20 80'
        assert len(action.target.chapters) == 61

    asyncio.run(exercise(scenario, state=state))


@pytest.mark.parametrize('text', ['0 1', '1 101', '2 1', '-1 2', '1', '1 2 3', 'd q', '9' * 5000])
def test_invalid_jump_preserves_selection_and_allows_cancel(text):
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic_detail())
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        select_chapter(browser, detail, 1, 12)
        pipe.send_text('g')
        await until(lambda: browser.editing)
        browser.catalog_input.text = text
        pipe.send_text('\r')
        await until(lambda: '无效位置' in state.message)
        assert browser.editing and browser._selected_target().chapter == 12
        assert browser.confirmation is None and browser.worker.thread is None
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        assert not state.message
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_find_cancel_clear_no_matches_and_per_comic_refresh():
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic_detail())
    state.remember(state.items[0], detail)
    other = Detail.from_comic(state.items[1], comic_detail())
    state.remember(state.items[1], other)

    async def scenario(browser, pipe, run):
        pipe.send_text('f第99话\r')
        await until(lambda: detail.find_text == '第99话')
        assert browser._selected_target().chapter == 100
        pipe.send_text('f')
        await until(lambda: browser.editing)
        browser.catalog_input.text = 'd q r g n 空格'
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        assert detail.find_text == '第99话' and len(detail.find_rows) == 1
        pipe.send_text('f')
        await until(lambda: browser.editing)
        browser.catalog_input.text = '不存在'
        pipe.send_text('\r')
        await until(lambda: detail.find_text == '不存在' and not browser.editing)
        assert '没有匹配' in state.message and detail.find_rows == ()
        assert browser._selected_target().chapter == 100
        pipe.send_text('f')
        await until(lambda: browser.editing)
        browser.catalog_input.text = ''
        pipe.send_text('\r')
        await until(lambda: not browser.editing)
        assert not detail.find_text and not detail.find_rows
        pipe.send_text('f第99话\r\t\x1b[B\t')
        await until(
            lambda: state.current is not None
            and state.current.index == 1
            and state.focus == 'details'
        )
        assert not other.find_text and not other.find_rows
        pipe.send_text('\t\x1b[A\t')
        await until(
            lambda: state.current is not None
            and state.current.index == 0
            and state.focus == 'details'
        )
        assert detail.find_text == '第99话' and len(detail.find_rows) == 1
        pipe.send_text('r')
        await until(lambda: browser._current_detail() is not detail)
        await until(lambda: browser._current_detail().comic is not None)
        assert not browser._current_detail().find_text
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_find_uses_group_name_and_jump_disambiguates_same_chapter_numbers():
    comic = comic_detail()
    extra = ComicBook()
    extra.name = '番外'
    extra.vols = [ComicVolume('第0话', 'https://example.test/extra/0')]
    comic.books.append(extra)
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        pipe.send_text('f番外 第0话\r')
        await until(lambda: detail.find_text == '番外 第0话')
        assert len(detail.find_rows) == 1
        assert browser._selected_target().arguments == '2 1 1'
        pipe.send_text('g1 1\r')
        await until(lambda: browser._selected_target().group == 1)
        pipe.send_text('N')
        await until(lambda: browser._selected_target().group == 2)
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.chapters == (('第0话', 'https://example.test/extra/0'),)

    asyncio.run(exercise(scenario, state=state))


def test_catalog_navigation_requires_loaded_details_and_excludes_report():
    async def scenario(browser, pipe, run):
        for key in ['f', 'g']:
            browser.state.message = ''
            pipe.send_text(key)
            await until(lambda: '先按 Enter' in browser.state.message)
            assert not browser.editing
        pipe.send_text('\r\t')
        await until(
            lambda: browser._current_detail() is not None and browser._current_detail().comic
        )
        pipe.send_text('lg')
        await until(lambda: browser.state.show_report and '先按 Enter' in browser.state.message)
        assert not browser.editing
        pipe.send_text('/漫画1\r')
        await until(lambda: browser.state.filter_text == '漫画1')
        assert browser.state.current.index == 1
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario))


def test_jump_can_correct_invalid_input_and_find_typing_does_not_run_commands():
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic_detail())
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        pipe.send_text('g1 101\r')
        await until(lambda: '无效位置' in state.message)
        assert browser.catalog_input.text == '1 101'
        pipe.send_text('\x7f\x7f0\r')  # Correct 101 to 10 without reopening the input.
        await until(lambda: not browser.editing)
        assert browser._selected_target().arguments == '1 10 10'
        pipe.send_text('fd q r g n N / ')
        await until(lambda: browser.catalog_input.text == 'd q r g n N / ')
        assert browser.confirmation is None and browser.worker.thread is None
        assert detail.range_start is None and not state.filter_text and not run.done()
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        assert not detail.find_text
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


@pytest.mark.parametrize('width', [48, 80, 120])
def test_marked_ranges_survive_folding_resize_and_confirmation_cancel(width):
    state, detail = folded_catalog()
    output = ScreenOutput(width, 30)

    async def scenario(browser, pipe, run):
        pipe.send_text('g1 5\r g1 3\rxg1 1\rxzg2 2\rx')
        await until(lambda: detail.marked_count == 5)
        assert detail.range_start is None and detail.collapsed_groups == {1}
        assert '已选 5 话' in browser._detail_title() and 'b 下载勾选' in browser._footer()
        assert detail.marked == {1: {1, 3, 4, 5}, 2: {2}}
        output.size = Size(rows=30, columns=120 if width == 48 else 48)
        browser.app.invalidate()
        await asyncio.sleep(0.1)
        control = browser.detail_control
        content = control.create_content(control.width, 30)
        header = next(row for row, value in detail.targets.items() if value == (1, None))
        assert content.get_line(control.source_rows.index(header))[0][1].startswith('- [1]')
        assert content.get_line(detail.row)[0][1].startswith('* 2 ')
        pipe.send_text('b')
        await until(lambda: browser.confirmation is not None)
        frozen = browser.confirmation
        assert '5 话' in browser._dialog_title()
        assert frozen.target.arguments == '1:1,3-5 2:2'
        assert '[2] 番外 · 2  相同标题' in browser.confirm_lines
        assert '等同命令：v 1:1,3-5 2:2' in browser.confirm_lines
        assert browser.app.layout.has_focus(browser.cancel_button)
        pipe.send_text('\x1b[F')
        await until(lambda: browser.confirm_row == len(browser.confirm_control.wrapped()) - 1)
        output.size = Size(rows=30, columns=48 if width == 48 else 120)
        browser.app.invalidate()
        await asyncio.sleep(0.1)
        assert browser.confirm_row == len(browser.confirm_control.wrapped()) - 1
        pipe.send_text('\x1b[H')
        await until(lambda: browser.confirm_row == 0)
        pipe.send_text('xXb\r')
        await until(lambda: browser.confirmation is None)
        assert detail.marked_count == 5 and not run.done()
        pipe.send_text('b\t\r')
        assert await asyncio.wait_for(run, 3) == frozen
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state, output=output))


def test_partial_group_toggle_clear_and_conflicting_names():
    state, detail = folded_catalog()

    async def scenario(browser, pipe, run):
        pipe.send_text('b')
        await until(lambda: '还没有勾选' in state.message)
        assert browser.confirmation is None
        pipe.send_text('g1 3\rx\x1b[Dx')
        await until(lambda: detail.marked_count == 100)
        assert browser._row_marker(browser.detail_control.source_row()) == '* '
        pipe.send_text('x')
        await until(lambda: not detail.marked)
        pipe.send_text('g2 1\r g2 2\rxb')
        await until(lambda: '保存路径冲突' in state.message)
        assert detail.marked_count == 2 and browser.confirmation is None
        pipe.send_text('X')
        await until(lambda: not detail.marked)
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_marks_isolated_by_item_input_mode_and_refresh():
    state, detail = folded_catalog()
    other = Detail.from_comic(state.items[1], comic_detail())
    state.remember(state.items[1], other)

    async def scenario(browser, pipe, run):
        pipe.send_text('g1 5\rx b')
        await until(lambda: '清除起点' in state.message)
        assert browser.confirmation is None
        pipe.send_text(' fxXb')
        await until(lambda: browser.catalog_input.text == 'xXb')
        assert detail.marked_count == 1 and browser.confirmation is None
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        pipe.send_text('\t\x1b[B\tb')
        await until(lambda: '还没有勾选' in state.message)
        assert not other.marked and detail.marked_count == 1
        pipe.send_text('\t\x1b[A\tv')
        await until(lambda: browser.confirmation is not None)
        assert browser.confirmation.target.arguments == '1 5 5'
        assert '仅下载勾选项' in browser.confirm_lines[0]
        pipe.send_text('\rr')
        await until(
            lambda: browser._current_detail() is not detail and browser._current_detail().comic
        )
        assert not browser._current_detail().marked
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def folded_catalog():
    comic = comic_detail()
    extra, empty = ComicBook(), ComicBook()
    extra.name, empty.name = '番外', '空卷'
    extra.vols = [ComicVolume('相同标题', f'https://example.test/extra/{i}') for i in range(20)]
    comic.books[0].vols[39].name = '相同标题'
    comic.books += [extra, empty]
    state = BrowserState(items(), '漫画', 1, focus='details')
    detail = Detail.from_comic(state.items[0], comic)
    state.remember(state.items[0], detail)
    return state, detail


@pytest.mark.parametrize('width', [48, 80, 120])
def test_fold_selected_chapter_anchors_header_and_downloads_complete_original_volume(width):
    state, detail = folded_catalog()
    original_lines, original_targets = detail.lines.copy(), detail.targets.copy()
    output = ScreenOutput(width, 30)

    async def scenario(browser, pipe, run):
        assert detail.comic is not None
        select_chapter(browser, detail, 1, 40)
        pipe.send_text('\x1b[D')
        await until(lambda: detail.collapsed_groups == {1})
        assert browser._selected_target().arguments == '1'
        assert len(browser._selected_target().chapters) == 100
        assert '已收起' in browser._detail_title()
        assert any('已收起 · → 展开' in line for line in browser.detail_control.wrapped())
        assert all(
            detail.targets.get(row, (0, None))[1] is None or detail.targets[row][0] != 1
            for row in browser.detail_control.source_rows
        )
        output.size = Size(rows=30, columns=120 if width != 120 else 48)
        browser.app.invalidate()
        await asyncio.sleep(0.1)
        assert browser._selected_target().arguments == '1'
        pipe.send_text('v')
        await until(lambda: browser.confirmation is not None)
        frozen = browser.confirmation
        assert frozen.target == CatalogTarget.from_comic(detail.comic, 1, None)
        pipe.send_text('zZ')  # Folding commands do not apply inside confirmation.
        await asyncio.sleep(0.05)
        assert detail.collapsed_groups == {1}
        pipe.send_text('\r')
        await until(lambda: browser.confirmation is None)
        assert detail.collapsed_groups == {1} and not run.done()
        pipe.send_text('v\x1b[C\r')  # Right selects confirm, without expanding the volume.
        action = await asyncio.wait_for(run, 3)
        assert action == frozen and detail.collapsed_groups == {1}
        assert detail.lines == original_lines and detail.targets == original_targets
        assert browser.worker.thread is None
        detail.comic.books[0].vols[49].url += '/changed'
        assert not action.target.matches(detail.comic)

    asyncio.run(exercise(scenario, state=state, output=output))


@pytest.mark.parametrize('width', [48, 80, 120])
def test_fold_all_then_find_cycles_hidden_chapters_and_opens_only_hit_group(width):
    state, detail = folded_catalog()

    async def scenario(browser, pipe, run):
        pipe.send_text('z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        assert len(browser.detail_control.wrapped()) < 30
        assert len(detail.targets) == 123  # Includes all chapters and the empty group.
        pipe.send_text('f相同标题\r')
        await until(lambda: not browser.editing and detail.find_text == '相同标题')
        assert len(detail.find_rows) == 21
        assert browser._selected_target().arguments == '1 40 40'
        assert detail.collapsed_groups == {2}
        pipe.send_text('n')
        await until(lambda: browser._selected_target().group == 2)
        assert not detail.collapsed_groups
        assert browser._selected_target().arguments == '2 1 1'
        pipe.send_text('zN')
        await until(lambda: detail.collapsed_groups == {2})
        assert browser._selected_target().arguments == '1 40 40'
        pipe.send_text('z\x1b[HN')
        await until(lambda: detail.collapsed_groups == {1})
        assert browser._selected_target().arguments == '2 20 20'  # Backwards wraps full catalog.
        assert '21/21' in browser._message()
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '2 20 20'
        assert action.target.chapters == (('相同标题', 'https://example.test/extra/19'),)
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(width, 30)))


def test_fold_and_jump_preserve_range_start_without_allowing_header_as_endpoint():
    state, detail = folded_catalog()

    async def scenario(browser, pipe, run):
        pipe.send_text('g1 20\r z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        assert detail.range_start == (1, 20)
        pipe.send_text('v')
        await until(lambda: '同一卷' in state.message)
        assert browser.confirmation is None
        pipe.send_text('g2 5\rv')
        await until(lambda: not browser.editing and detail.collapsed_groups == {1})
        assert detail.range_start == (1, 20) and browser.confirmation is None
        pipe.send_text('g1 80\r')
        await until(lambda: browser._range_bounds() == (1, 20, 80))
        assert not detail.collapsed_groups
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '1 20 80' and len(action.target.chapters) == 61
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state))


def test_expand_all_preserves_later_group_chapter_and_wrapped_header_identity():
    state, detail = folded_catalog()
    assert detail.comic is not None
    detail.comic.books[1].name = '很长的卷名' * 30
    detail = Detail.from_comic(state.items[0], detail.comic)
    state.remember(state.items[0], detail)

    async def scenario(browser, pipe, run):
        pipe.send_text('z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        select_chapter(browser, detail, 2, None)
        browser._scroll_detail(1)  # Continuation of a wrapped header is still the same volume.
        assert browser._selected_target().arguments == '2'
        pipe.send_text('\x1b[C')
        await until(lambda: detail.collapsed_groups == {1})
        assert browser._selected_target().arguments == '2'
        select_chapter(browser, detail, 2, 15)
        pipe.send_text('Z')
        await until(lambda: not detail.collapsed_groups)
        assert browser._selected_target().arguments == '2 15 15'
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '2 15 15'

    asyncio.run(exercise(scenario, state=state, output=ScreenOutput(48, 30)))


def test_folding_is_cached_per_comic_survives_filter_and_clears_on_refresh():
    state, detail = folded_catalog()
    other = Detail.from_comic(state.items[1], comic_detail())
    state.remember(state.items[1], other)

    async def scenario(browser, pipe, run):
        pipe.send_text('z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        select_chapter(browser, detail, 2, None)
        pipe.send_text('/漫画1\r\t')
        await until(lambda: state.current and state.current.index == 1 and state.focus == 'details')
        assert not other.collapsed_groups
        assert len(browser.detail_control.wrapped()) > 100
        pipe.send_text('/\x15漫画0\r\t')
        await until(lambda: state.current and state.current.index == 0 and state.focus == 'details')
        assert detail.collapsed_groups == {1, 2}
        assert browser._selected_target().arguments == '2'
        pipe.send_text('r')
        await until(
            lambda: browser._current_detail() is not detail and browser._current_detail().comic
        )
        assert not browser._current_detail().collapsed_groups
        assert browser._current_detail().visible_rows is None
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    asyncio.run(exercise(scenario, state=state))


def test_fold_controls_ignore_inputs_reports_and_non_catalog_rows():
    state, detail = folded_catalog()

    async def scenario(browser, pipe, run):
        pipe.send_text('\x1b[D')
        await until(lambda: '请选中卷名' in state.message)
        assert not detail.collapsed_groups
        pipe.send_text('fzZ\x1b[D\x1b[C')
        await until(lambda: browser.catalog_input.text == 'zZ')
        assert not detail.collapsed_groups and browser.editing
        pipe.send_text('\x1b')
        await until(lambda: not browser.editing)
        pipe.send_text('z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        select_chapter(browser, detail, 3, None)
        pipe.send_text('\x1b[Dv')
        await until(lambda: '没有可下载' in state.message)
        assert detail.collapsed_groups == {1, 2} and browser.confirmation is None
        state.report = [f'摘要 {i}' for i in range(150)]
        pipe.send_text('lZ')
        await until(lambda: state.show_report and '先按 Enter' in state.message)
        assert len(browser.detail_control.wrapped()) == 150
        assert detail.collapsed_groups == {1, 2}
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None
        assert browser.worker.thread is None

    asyncio.run(exercise(scenario, state=state))


def test_folded_selection_survives_resize_while_another_comic_is_visible():
    state, first = folded_catalog()
    assert first.comic is not None
    first.comic.books[0].name = '很长的正篇卷名' * 60
    first = Detail.from_comic(state.items[0], first.comic)
    state.remember(state.items[0], first)
    state.remember(state.items[1], Detail.from_comic(state.items[1], comic_detail()))
    output = ScreenOutput(48, 30)

    async def scenario(browser, pipe, run):
        pipe.send_text('z')
        await until(lambda: first.collapsed_groups == {1, 2})
        select_chapter(browser, first, 2, None)
        pipe.send_text('\t\x1b[B\t')
        await until(lambda: state.current and state.current.index == 1 and state.focus == 'details')
        output.size = Size(rows=30, columns=120)
        browser.app.invalidate()
        await until(lambda: browser.detail_control.width > 48)
        pipe.send_text('\t\x1b[A\t')
        await until(lambda: state.current and state.current.index == 0 and state.focus == 'details')
        assert first.collapsed_groups == {1, 2}
        assert browser._selected_target().arguments == '2'
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert first.comic is not None
        assert action.target == CatalogTarget.from_comic(first.comic, 2, None)

    asyncio.run(exercise(scenario, state=state, output=output))


def test_reopening_folded_browser_at_new_width_retains_catalog_selection():
    state, detail = folded_catalog()
    assert detail.comic is not None
    detail.comic.books[0].name = '长标题' * 60
    detail = Detail.from_comic(state.items[0], detail.comic)
    state.remember(state.items[0], detail)

    async def close(browser, pipe, run):
        pipe.send_text('z')
        await until(lambda: detail.collapsed_groups == {1, 2})
        select_chapter(browser, detail, 2, None)
        pipe.send_text('q')
        assert await asyncio.wait_for(run, 3) is None

    async def reopen(browser, pipe, run):
        assert detail.collapsed_groups == {1, 2}
        assert browser._selected_target().arguments == '2'
        pipe.send_text('v\t\r')
        action = await asyncio.wait_for(run, 3)
        assert action.target.arguments == '2' and len(action.target.chapters) == 20
        assert browser.worker.thread is None

    asyncio.run(exercise(close, state=state, output=ScreenOutput(48, 30)))
    asyncio.run(exercise(reopen, state=state, output=ScreenOutput(120, 30)))
