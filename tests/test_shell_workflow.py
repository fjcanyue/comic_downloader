from __future__ import annotations

import threading
from dataclasses import replace
from io import StringIO

import main as main_module
import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from downloader.browser.manager import DriverManager
from downloader.comic import ComicSource
from downloader.download.archive_batch import ArchiveBatchStore
from downloader.download.jobs import DownloadJob, JobVolume
from downloader.download.progress import NoopDownloadProgress
from downloader.models import Comic, ComicBook, ComicVolume, VolumeDownloadResult
from downloader.search_browser.state import (
    BrowserState,
    CatalogTarget,
    Detail,
    DownloadAction,
    SearchItem,
)
from downloader.search_browser.view import SearchBrowser
from downloader.shell import Shell, url_belongs_to_source
from downloader.sources.metadata import SourceVerification
from downloader.sources.profiles import SourceBinding, SourceProfile
from downloader.tui import TerminalPresenter


class WorkflowSource(ComicSource):
    name = '测试漫画源'

    def search(self, keyword):
        return [self.info(f'{self.base_url}/comic')]

    def info(self, url):
        comic = Comic()
        comic.name = '[red]漫画[/red]'
        comic.url = url
        book = ComicBook()
        book.name = '正篇'
        book.vols = [ComicVolume(f'第{i}话', f'{self.base_url}/{i}') for i in range(1, 6)]
        comic.books = [book]
        return comic

    def __parse_imgs__(self, url):
        return []

    def __download_vol__(self, path, vol_name, url, parent_progress=None):
        self.downloaded_urls = [*getattr(self, 'downloaded_urls', []), url]
        return VolumeDownloadResult(vol_name, url, 'downloaded')

    def create_download_progress(self):
        return NoopDownloadProgress()


@pytest.fixture
def shell(monkeypatch, tmp_path):
    bindings = {
        name: SourceBinding(
            name,
            WorkflowSource,
            SourceProfile(
                source_name=name,
                class_name='WorkflowSource',
                enabled=True,
                deprecated=False,
                base_url=f'https://{name}.test',
            ),
        )
        for name in ('first', 'second')
    }
    monkeypatch.setattr(Shell, '_discover_source_bindings', lambda *a, **kw: bindings)
    presenter = TerminalPresenter(Console(file=StringIO(), width=100, color_system=None))
    instance = Shell(str(tmp_path))
    instance.presenter = presenter
    instance.console = presenter.console
    instance.stdin = StringIO()
    instance.stdout = StringIO()
    yield instance
    instance.context.destroy()


def test_search_info_range_download_stays_in_shell(shell):
    assert not shell.onecmd('s 测试')
    assert len(shell.context.searched_results) == 2
    assert not shell.onecmd('i 2')
    assert shell.current_source_name == 'second'
    assert not shell.onecmd('v 1 2 4')
    assert shell.last_command_ok is True
    assert shell.context.source.downloaded_urls == [
        'https://second.test/2',
        'https://second.test/3',
        'https://second.test/4',
    ]


def test_command_prompt_lists_real_commands_and_reuses_session_with_updated_source_prompt(
    shell, monkeypatch
):
    prompts = []
    hooks = []
    lines = iter(['i 1', '', 'q'])
    shell.onecmd('s 漫画')
    monkeypatch.setattr(shell, '_browser_available', lambda: True)
    monkeypatch.setattr(shell, 'preloop', lambda: hooks.append('pre'))
    monkeypatch.setattr(shell, 'postloop', lambda: hooks.append('post'))

    class Session:
        def prompt(self, prompt):
            prompts.append(prompt)
            return next(lines)

    def create(commands):
        assert set(commands) == {
            name[3:] for name in shell.get_names() if name.startswith('do_')
        } - {'EOF'}
        assert '键盘浏览' in commands['browse']
        return Session()

    monkeypatch.setattr('downloader.shell.create_command_prompt', create)
    shell.cmdqueue.append('status')
    shell.cmdloop()
    assert hooks == ['pre', 'post']
    assert len(prompts) == 3
    assert prompts[0] != prompts[1] == prompts[2]
    assert shell.context.comic is not None
    assert not shell.job_store.directory.exists()


@pytest.mark.parametrize('initial_failure', [True, False])
def test_command_prompt_terminal_failure_falls_back_to_text_once(
    shell, monkeypatch, initial_failure
):
    monkeypatch.setattr(shell, '_browser_available', lambda: True)
    shell.stdin = StringIO('status\nq\n')
    hooks = []
    monkeypatch.setattr(shell, 'preloop', lambda: hooks.append('pre'))
    monkeypatch.setattr(shell, 'postloop', lambda: hooks.append('post'))

    class Session:
        def prompt(self, prompt):
            raise OSError('no terminal')

    def create(commands):
        if initial_failure:
            raise OSError('no terminal')
        return Session()

    monkeypatch.setattr('downloader.shell.create_command_prompt', create)
    shell.cmdloop()
    assert hooks == ['pre', 'post']
    assert shell.last_command_ok
    assert shell.stdin.tell() == len('status\nq\n')


@pytest.mark.parametrize('reason', ['plain', 'pipe', 'dumb'])
def test_command_prompt_preserves_plain_pipe_and_dumb_inputs(shell, monkeypatch, reason):
    shell.stdin = StringIO('q\n')
    shell.plain = reason == 'plain'
    monkeypatch.setattr(shell.stdin, 'isatty', lambda: reason != 'pipe')
    monkeypatch.setattr(shell.stdout, 'isatty', lambda: True)
    monkeypatch.setenv('TERM', 'dumb' if reason == 'dumb' else 'xterm')

    def unexpected(commands):
        pytest.fail('text mode must not create a prompt session')

    monkeypatch.setattr('downloader.shell.create_command_prompt', unexpected)
    shell.cmdloop()
    assert shell.stdin.tell() == len('q\n')


@pytest.mark.parametrize('error', [EOFError, KeyboardInterrupt])
def test_command_prompt_eof_and_interrupt_keep_existing_exit_behavior(shell, monkeypatch, error):
    monkeypatch.setattr(shell, '_browser_available', lambda: True)

    class Session:
        def prompt(self, prompt):
            raise error

    monkeypatch.setattr('downloader.shell.create_command_prompt', lambda commands: Session())
    if error is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            shell.cmdloop()
    else:
        shell.cmdloop()
        assert shell.last_command_ok


def test_browser_auto_entry_downloads_original_item_all_groups_and_returns_to_same_state(
    shell, monkeypatch
):
    original_info = WorkflowSource.info

    def info(source, url):
        comic = original_info(source, url)
        extra = ComicBook()
        extra.name = '番外'
        extra.vols = [ComicVolume('特别篇', f'{source.base_url}/extra')]
        comic.books.append(extra)
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', info)
    monkeypatch.setattr(shell, '_browser_available', lambda: True)
    views = []

    class Browser:
        def __init__(self, state, worker, path, overwrite):
            self.state = state
            self.worker = worker
            views.append(self)

        def run(self):
            assert self.worker.thread is None
            if len(views) == 1:
                self.state.apply_filter('second')
                self.state.focus = 'details'
                return self.state.action()
            assert self.state is views[0].state
            assert self.state.filter_text == 'second'
            assert self.state.focus == 'details'
            assert self.state.current.index == 1
            assert '下载完成' in self.state.message
            assert shell.last_download_job_id in '\n'.join(self.state.report)
            return None

    monkeypatch.setattr('downloader.shell.SearchBrowser', Browser)
    shell.onecmd('s 漫画')
    assert len(views) == 2
    jobs, errors = shell.job_store.list_jobs()
    assert not errors and len(jobs) == 1
    assert jobs[0].source_name == 'second'
    assert len(jobs[0].volumes) == 6
    assert jobs[0].volumes[-1].book_name == '番外'
    assert jobs[0].state == 'completed'
    assert shell.last_command_ok
    assert shell.search_result_indices == [1]


def test_browser_cancel_does_not_download_switch_comic_or_create_records(shell, monkeypatch):
    shell.onecmd('s 漫画')
    shell.onecmd('i 1')
    comic = shell.context.comic
    monkeypatch.setattr(shell, '_browser_available', lambda: True)

    class Browser:
        def __init__(self, *args):
            pass

        def run(self):
            return None

    monkeypatch.setattr('downloader.shell.SearchBrowser', Browser)
    shell.onecmd('browse')
    assert shell.context.comic is comic
    assert shell.current_source_name == 'first'
    assert not shell.job_store.directory.exists()


@pytest.mark.parametrize('changed', ['generation', 'source', 'url'])
def test_browser_download_rejects_stale_search_identity(shell, changed):
    shell.onecmd('s 漫画')
    item = SearchItem.from_comic(0, shell.context.searched_results[0])
    action = DownloadAction(shell.search_generation, item)
    state = BrowserState((item,), '漫画', shell.search_generation)
    if changed == 'generation':
        shell.search_generation += 1
    elif changed == 'source':
        shell.context.searched_results[0].source = 'second'
    else:
        shell.context.searched_results[0].url = 'https://first.test/other'
    shell._browser_download(action, state)
    assert not shell.last_command_ok
    assert '已变更' in state.message
    assert not shell.job_store.directory.exists()


def test_browser_download_failure_reports_error_and_keeps_browsing_state(shell, monkeypatch):
    shell.onecmd('s 漫画')
    item = SearchItem.from_comic(1, shell.context.searched_results[1])
    state = BrowserState((replace(item, index=0),), '漫画', shell.search_generation)
    state.filter_text = 'second'

    def fail(arg):
        assert arg == '2'
        raise ValueError('模拟下载失败')

    monkeypatch.setattr(shell, 'do_d', fail)
    shell._browser_download(DownloadAction(shell.search_generation, item), state)
    assert state.filter_text == 'second'
    assert '模拟下载失败' in '\n'.join(state.report)
    assert not shell.last_command_ok


def test_browser_download_ctrl_c_keeps_existing_interrupt_semantics(shell, monkeypatch):
    shell.onecmd('s 漫画')
    item = SearchItem.from_comic(0, shell.context.searched_results[0])

    def interrupt(arg):
        raise KeyboardInterrupt

    monkeypatch.setattr(shell, 'do_d', interrupt)
    with pytest.raises(KeyboardInterrupt):
        shell._browser_download(
            DownloadAction(shell.search_generation, item),
            BrowserState((item,), '漫画', shell.search_generation),
        )


@pytest.mark.parametrize(
    'plain,interactive,tty,term,expected',
    [
        (False, True, True, 'xterm', True),
        (True, True, True, 'xterm', False),
        (False, False, True, 'xterm', False),
        (False, True, False, 'xterm', False),
        (False, True, True, 'dumb', False),
    ],
)
def test_browser_terminal_detection_preserves_plain_and_direct_commands(  # noqa: PLR0913 - capability matrix
    shell, monkeypatch, plain, interactive, tty, term, expected
):
    monkeypatch.setattr(shell.stdin, 'isatty', lambda: tty)
    monkeypatch.setattr(shell.stdout, 'isatty', lambda: tty)
    monkeypatch.setenv('TERM', term)
    shell.plain = plain
    shell.paginate_output = interactive
    assert shell._browser_available() is expected


def test_browser_terminal_failure_falls_back_without_losing_results(shell, monkeypatch):
    shell.onecmd('s 漫画')
    monkeypatch.setattr(shell, '_browser_available', lambda: True)

    def unavailable(*args, **kwargs):
        raise OSError('terminal unavailable')

    monkeypatch.setattr('downloader.shell.SearchBrowser', unavailable)
    shell.onecmd('browse')
    assert len(shell.context.searched_results) == 2
    assert '已返回文本交互' in shell.console.file.getvalue()


@pytest.mark.parametrize(('chapter', 'end_chapter'), [(None, None), (1, None), (3, None), (2, 3)])
def test_browser_v_downloads_only_confirmed_group_or_chapter_from_correct_comic(
    shell, monkeypatch, chapter, end_chapter
):
    original_info = WorkflowSource.info

    def info(source, url):
        comic = original_info(source, url)
        extra = ComicBook()
        extra.name = '番外'
        extra.vols = [ComicVolume(f'特别篇{i}', f'{source.base_url}/extra/{i}') for i in range(3)]
        comic.books.append(extra)
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', info)
    shell.onecmd('s 漫画')
    shell.onecmd('i 1')  # The text shell currently points at a different source/comic.
    entries = tuple(
        SearchItem.from_comic(i, c) for i, c in enumerate(shell.context.searched_results)
    )
    state = BrowserState(entries, '漫画', shell.search_generation, filter_text='second')
    state.focus = 'details'
    preview = shell.context.searched_results[1]
    detail = Detail.from_comic(entries[1], preview)
    detail.row = 8
    state.remember(entries[1], detail)
    target = CatalogTarget.from_comic(preview, 2, chapter, end_chapter)
    shell._browser_download(DownloadAction(shell.search_generation, entries[1], target), state)
    jobs, errors = shell.job_store.list_jobs()
    assert not errors and len(jobs) == 1
    expected = [url for _, url in target.chapters]
    assert shell.context.source.downloaded_urls == expected
    assert [v.url for v in jobs[0].volumes] == expected
    assert all(v.book_name == '番外' for v in jobs[0].volumes)
    assert jobs[0].source_name == 'second' and jobs[0].state == 'completed'
    assert shell.last_command_ok
    assert state.current is not None
    assert state.filter_text == 'second' and state.current.index == 1
    assert state.focus == 'details' and detail.row == 8
    assert f'等同命令：v {target.arguments}' in state.report


@pytest.mark.parametrize('change', ['reorder', 'url', 'removed', 'group', 'fetch_failure'])
@pytest.mark.parametrize(('chapter', 'end_chapter'), [(None, None), (2, None), (1, 2)])
def test_browser_v_rejects_changed_catalog_or_failed_reload_without_creating_job(
    shell, monkeypatch, change, chapter, end_chapter
):
    shell.onecmd('s 漫画')
    preview = shell.context.searched_results[0]
    item = SearchItem.from_comic(0, preview)
    target = CatalogTarget.from_comic(preview, 1, chapter, end_chapter)
    original_info = WorkflowSource.info

    def info(source, url):
        comic = original_info(source, url)
        if change == 'reorder':
            comic.books[0].vols.reverse()
        elif change == 'url':
            comic.books[0].vols[1].url += '/changed'
        elif change == 'removed':
            comic.books[0].vols = []
        elif change == 'group':
            comic.books[0].name = '其他卷'
        else:
            return None
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', info)
    state = BrowserState((item,), '漫画', shell.search_generation)
    shell._browser_download(DownloadAction(shell.search_generation, item, target), state)
    assert not shell.last_command_ok
    assert not shell.job_store.directory.exists()
    assert '请按 r 刷新' in '\n'.join(state.report)


@pytest.fixture
def multi_book(shell, monkeypatch):
    original = WorkflowSource.info

    def info(source, url):
        comic = original(source, url)
        extra = ComicBook()
        extra.name = '番外'
        extra.vols = [ComicVolume(f'第{i}话', f'{source.base_url}/extra/{i}') for i in range(1, 4)]
        comic.books.append(extra)
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', info)
    shell.onecmd('s 漫画')
    comic = shell.context.searched_results[1]
    item = SearchItem.from_comic(1, comic)
    state = BrowserState(
        tuple(SearchItem.from_comic(i, c) for i, c in enumerate(shell.context.searched_results)),
        '漫画',
        shell.search_generation,
        selected=1,
    )
    detail = Detail.from_comic(item, comic)
    detail.marked = {2: {1}, 1: {1, 3, 4}}
    state.remember(item, detail)
    return state, detail, DownloadAction(shell.search_generation, item, detail.selection())


@pytest.mark.parametrize('mode', ['browser', 'shell', 'direct'])
def test_multi_download_creates_one_ordered_job_without_overlaps(shell, multi_book, mode):
    state, detail, action = multi_book
    args = ['2:1', '1:4,1,3-4', '1:3', '2:1']
    if mode == 'browser':
        shell.onecmd('i 1')
        shell._browser_download(action, state)
        assert not detail.marked
        assert '等同命令：v 1:1,3-4 2:1' in state.report
        assert any(line.startswith('[1] 正篇 · 1  第1话：downloaded') for line in state.report)
        assert any(line.startswith('[2] 番外 · 1  第1话：downloaded') for line in state.report)
    elif mode == 'direct':
        assert main_module._run_command(shell, 'download_vols', [action.item.url, *args]) == 0
    else:
        shell.onecmd('i 2')
        shell.onecmd('v ' + ' '.join(args))
    jobs, errors = shell.job_store.list_jobs()
    assert shell.last_command_ok and not errors and len(jobs) == 1
    job = jobs[0]
    assert job.state == 'completed' and job.source_name == 'second'
    assert [v.book_name for v in job.volumes] == ['正篇', '正篇', '正篇', '番外']
    expected = [f'https://second.test/{path}' for path in ['1', '3', '4', 'extra/1']]
    assert [v.url for v in job.volumes] == shell.context.source.downloaded_urls == expected


@pytest.mark.parametrize('invalid', ['1:1 2:1-999999999', '1:1 3:1', '1:1 1', '1:1-2,'])
def test_bad_multi_selection_never_downloads_a_valid_prefix(shell, multi_book, invalid):
    shell.onecmd('i 2')
    shell.onecmd('v ' + invalid)
    assert not shell.last_command_ok and not shell.job_store.directory.exists()
    assert not getattr(shell.context.source, 'downloaded_urls', [])


@pytest.mark.parametrize('change', ['name', 'url', 'group', 'removed', 'comic'])
def test_multi_selection_checks_every_group_again_before_writing(
    shell, multi_book, change, monkeypatch
):
    state, detail, action = multi_book
    original = WorkflowSource.info

    def changed(source, url):
        comic = original(source, url)
        if change == 'name':
            comic.books[0].vols[2].name += '修订'
        elif change == 'url':
            comic.books[1].vols[0].url += '/changed'
        elif change == 'group':
            comic.books[1].name = '另一卷'
        elif change == 'removed':
            comic.books.pop()
        else:
            comic.name = '另一版本'
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', changed)
    shell._browser_download(action, state)
    assert not shell.last_command_ok and not shell.job_store.directory.exists()
    assert detail.marked_count == 4 and '目录已变更' in '\n'.join(state.report)


def test_multi_retry_reuses_same_job_and_skips_completed_chapters(shell, multi_book, monkeypatch):
    state, detail, action = multi_book
    attempted = []

    def download(source, path, vol_name, url, parent_progress=None):
        attempted.append(url)
        failed = url.endswith('/3') and attempted.count(url) == 1
        return VolumeDownloadResult(vol_name, url, 'failed' if failed else 'downloaded')

    monkeypatch.setattr(WorkflowSource, '__download_vol__', download)
    shell._browser_download(action, state)
    assert not shell.last_command_ok and detail.marked_count == 4
    job_id = shell.last_download_job_id
    assert len(attempted) == 4 and len(shell.job_store.load(job_id).remaining) == 1
    shell.onecmd(f'retry {job_id}')
    assert shell.last_command_ok and shell.job_store.load(job_id).state == 'completed'
    assert len(attempted) == 5 and attempted[-1] == 'https://second.test/3'


def test_archive_workflow_preserves_current_selection_and_supports_both_page_modes(shell):
    shell.onecmd('i https://first.test/comic')
    comic = shell.context.comic
    for index in range(23):
        volumes = [
            JobVolume('正篇', f'V{number:03d}', f'https://first.test/{number}')
            for number in range(1, 36)
        ]
        for volume in volumes:
            volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
        job = DownloadJob('first', f'归档{index:03d}', comic.url, volumes, state='completed')
        shell.job_store.save(job)
        shell.onecmd(f'archive {job.id}')
        assert shell.last_command_ok
    job = shell.job_store.archive_view().list_jobs()[0][0]
    assert shell.context.comic is comic
    assert shell.job_store.list_jobs() == ([], [])
    shell.console.file.seek(0)
    shell.console.file.truncate()
    shell.onecmd('archive')
    text = shell.console.file.getvalue()
    assert '第 1/2 页' in text
    assert 'archive next' in text
    assert 'tasks next' not in text
    shell.onecmd('archive list 2')
    assert shell.last_command_ok
    shell.onecmd('archive list 3')
    assert not shell.last_command_ok
    shell.console.file.seek(0)
    shell.console.file.truncate()
    shell.onecmd(f'archive show {job.id[:12]}')
    text = shell.console.file.getvalue()
    assert 'V030' in text and 'V031' not in text
    assert 'archive next' in text
    assert shell.archive_query.job_id == job.id
    shell.onecmd('archive next')
    assert shell.archive_query.page == 2
    assert 'V035' in shell.console.file.getvalue()
    shell.onecmd('archive next')
    assert not shell.last_command_ok
    assert shell.archive_query.page == 2
    shell.onecmd('archive prev')
    assert shell.last_command_ok
    assert shell.archive_query.page == 1
    shell.onecmd(f'archive show {job.id[:12]} 2')
    assert 'V035' in shell.console.file.getvalue()
    assert main_module._run_command(shell, 'archive', ['restore', job.id]) == 0
    assert len(shell.job_store.list_jobs()[0]) == 1
    shell.onecmd('retry all')
    assert shell.last_command_ok
    assert getattr(shell.context.source, 'downloaded_urls', []) == []
    assert shell.context.comic is comic


def make_archived_jobs(shell, count=23):
    jobs = []
    for index in range(count):
        volume = JobVolume('正篇', '第一话', 'https://first.test/1')
        volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
        job = DownloadJob('first', f'归档{index:03d}', '', [volume], state='completed')
        shell.job_store.save(job)
        shell.job_store.archive(job.id)
        jobs.append(job)
    return jobs


@pytest.mark.parametrize('width', [48, 80, 120])
def test_archive_batch_preview_pagination_apply_and_cancel_are_independent_of_browsing(
    shell, width
):
    shell.console.width = width
    jobs = []
    for index in range(23):
        volume = JobVolume('正篇', '第一话', f'https://example.test/{index}')
        volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
        job = DownloadJob(
            'first',
            f'[red]批次漫画 {index}',
            'https://example.test/comic',
            [volume],
            state='completed',
        )
        shell.job_store.save(job)
        jobs.append(job)
    shell.onecmd('tasks completed find 不匹配')
    shell.onecmd('archive find 另一条件')
    task_query, archive_query = shell.task_query, shell.archive_query
    shell.onecmd('archive batch find 批次漫画 FIRST')
    assert shell.last_command_ok
    store = ArchiveBatchStore(shell.job_store)
    batch_id = next(store.directory.glob('*.json')).stem
    text = shell.console.file.getvalue()
    assert '归档候选预览' in text and '固定候选 23 项' in text
    assert '[red]批次漫画' in text  # Names are rendered literally, never as Rich markup.
    assert len(shell.job_store.list_jobs()[0]) == 23
    assert shell.task_query == task_query and shell.archive_query == archive_query

    shell.onecmd(f'archive batch show {batch_id} 2')
    assert shell.last_command_ok and '第 2/2 页' in shell.console.file.getvalue()
    shell.onecmd(f'archive batch show {batch_id} 3')
    assert not shell.last_command_ok
    assert store.load(batch_id).state == 'ready'
    shell.onecmd(f'archive batch cancel {batch_id}')
    assert shell.last_command_ok and store.load(batch_id).state == 'cancelled'
    shell.onecmd(f'archive batch apply {batch_id}')
    assert not shell.last_command_ok and len(shell.job_store.list_jobs()[0]) == 23

    shell.onecmd('archive batch find 批次漫画 FIRST')
    active = next(path.stem for path in store.directory.glob('*.json') if path.stem != batch_id)
    shell.onecmd(f'archive batch apply {active}')
    assert shell.last_command_ok
    assert len(shell.job_store.archive_view().list_jobs()[0]) == 23
    assert not shell.job_store.list_jobs()[0]
    assert shell.task_query == task_query and shell.archive_query == archive_query
    shell.onecmd(f'archive restore {jobs[0].id}')
    shell.onecmd(f'archive batch apply {active}')
    assert shell.last_command_ok and shell.job_store.load(jobs[0].id).state == 'completed'


@pytest.mark.parametrize('width', [48, 80, 120])
def test_batch_restore_shell_paginates_and_preserves_browsing(shell, width):
    shell.console.width = width
    jobs = make_archived_jobs(shell)
    shell.onecmd('tasks find 不匹配')
    shell.onecmd('archive find 另一条件')
    task_query, archive_query = shell.task_query, shell.archive_query
    shell.onecmd('archive batch restore find 归档 FIRST')
    assert shell.last_command_ok
    store = ArchiveBatchStore(shell.job_store)
    batch_id = next(store.directory.glob('*.json')).stem
    text = shell.console.file.getvalue()
    assert '恢复候选预览' in text and '固定候选 23 项' in text
    assert '归档 → 任务列表' in text
    assert not shell.job_store.list_jobs()[0]
    shell.onecmd(f'archive batch show {batch_id} 2')
    assert shell.last_command_ok and '第 2/2 页' in shell.console.file.getvalue()
    shell.onecmd(f'archive batch show {batch_id} 3')
    assert not shell.last_command_ok
    assert store.load(batch_id).state == 'ready'
    shell.onecmd(f'archive batch apply {batch_id}')
    assert shell.last_command_ok
    assert {j.id for j in shell.job_store.list_jobs()[0]} == {j.id for j in jobs}
    assert not shell.job_store.archive_view().list_jobs()[0]
    assert shell.task_query == task_query and shell.archive_query == archive_query
    shell.onecmd('archive batch restore')
    assert shell.last_command_ok
    assert '没有符合条件的已完成归档' in shell.console.file.getvalue()


def test_archive_find_navigation_is_read_only_and_independent_of_tasks(shell):
    shell.onecmd('i https://first.test/comic')
    comic = shell.context.comic
    jobs = make_archived_jobs(shell)
    store = shell.job_store.archive_view()
    before = {path: path.read_bytes() for path in store.directory.glob('*.json')}
    shell.onecmd('tasks find 未完成')
    task_query = shell.task_query
    shell.onecmd('archive find 归档 FIRST')
    assert shell.last_command_ok
    assert shell.archive_query.keyword == '归档 FIRST'
    shell.onecmd('archive next')
    assert shell.archive_query.page == 2
    assert shell.archive_query.keyword == '归档 FIRST'
    previous = shell.archive_query
    for command in ('archive next', 'archive list 0', 'archive next find other'):
        shell.onecmd(command)
        assert not shell.last_command_ok
        assert shell.archive_query == previous
    shell.onecmd('archive prev')
    assert shell.last_command_ok
    assert shell.archive_query.page == 1
    shell.onecmd('archive prev')
    assert not shell.last_command_ok
    assert shell.archive_query.page == 1
    shell.onecmd(f'archive find {jobs[0].id.upper()}')
    assert shell.last_command_ok
    assert '匹配 1 / 23 项' in shell.console.file.getvalue()
    assert all(path.read_bytes() == data for path, data in before.items())
    assert shell.task_query == task_query
    assert shell.context.comic is comic
    assert shell.current_source_name == 'first'
    assert shell.job_store.list_jobs() == ([], [])


def test_archive_find_empty_result_and_reset_are_distinct_from_empty_archive(shell):
    make_archived_jobs(shell, 1)
    shell.onecmd('archive find 不存在')
    assert shell.last_command_ok
    text = shell.console.file.getvalue()
    assert '匹配 0 / 1 项' in text
    assert '没有符合查找条件的归档' in text
    assert '暂无归档' not in text
    shell.onecmd('archive')
    assert shell.last_command_ok
    assert shell.archive_query.keyword == ''
    assert shell.archive_query.page == 1


def test_archive_refresh_after_external_restore_preserves_query_on_page_shrink(shell):
    jobs = make_archived_jobs(shell, 21)
    shell.onecmd('archive list 2 find 归档')
    assert shell.last_command_ok
    query = shell.archive_query
    external_store = type(shell.job_store)(shell.job_store.output_path)
    external_store.restore(jobs[0].id)
    shell.onecmd('archive list 2 find 归档')
    assert not shell.last_command_ok
    assert shell.archive_query == query
    shell.onecmd('archive prev')
    assert shell.last_command_ok
    assert shell.archive_query.page == 1
    assert '匹配 20 / 20 项' in shell.console.file.getvalue()


def test_unreadable_archive_does_not_claim_there_are_no_records(shell):
    store = shell.job_store.archive_view()
    store.directory.mkdir(parents=True)
    (store.directory / ('f' * 32 + '.json')).write_text('broken', encoding='utf-8')
    shell.onecmd('archive')
    assert not shell.last_command_ok
    text = shell.console.file.getvalue()
    assert '没有可读取的归档计划' in text
    assert '无法读取 1 条记录' in text
    assert '暂无归档' not in text


def test_archive_direct_navigation_keeps_query_and_rejects_session_commands(shell):
    make_archived_jobs(shell)
    assert main_module._run_command(shell, 'archive', ['find', '归档', 'FIRST']) == 0
    assert 'archive list 2 find 归档 FIRST' in shell.console.file.getvalue()
    assert main_module._run_command(shell, 'archive', ['list', '2', 'find', '归档']) == 0
    assert shell.archive_query.page == 2
    assert main_module._run_command(shell, 'archive', ['next']) == 1
    assert shell.archive_query.page == 2


def test_archive_find_prefixes_consider_nonmatching_records_and_restore_one_id(shell):
    jobs = make_archived_jobs(shell, 2)
    store = shell.job_store.archive_view()
    for index, job in enumerate(jobs):
        shell.job_store.restore(job.id)
        (shell.job_store.directory / f'{job.id}.json').unlink()
        job.id = 'a' * 12 + str(index) * 20
        shell.job_store.save(job)
        shell.job_store.archive(job.id)
    shell.onecmd('archive find 归档000')
    assert shell.last_command_ok
    text = shell.console.file.getvalue()
    assert jobs[0].id[:13] in text
    assert jobs[1].id[:13] not in text
    query = shell.archive_query
    shell.onecmd(f'archive restore {jobs[1].id[:13]}')
    assert shell.last_command_ok
    assert shell.archive_query == query
    assert [job.id for job in store.list_jobs()[0]] == [jobs[0].id]
    shell.onecmd('archive find 归档001')
    assert '匹配 0 / 1 项' in shell.console.file.getvalue()


def test_archive_corrupt_records_report_failure_without_hiding_valid_plans(shell):
    shell.onecmd('d https://first.test/comic')
    job = shell.job_store.list_jobs()[0][0]
    shell.onecmd(f'archive {job.id}')
    archived = shell.job_store.archive_view()
    (archived.directory / ('f' * 32 + '.json')).write_text('broken', encoding='utf-8')
    shell.console.file.seek(0)
    shell.console.file.truncate()
    assert main_module._run_command(shell, 'archive', ['find', '漫画']) == 1
    text = shell.console.file.getvalue()
    assert job.id[:12] in text
    assert '无法读取归档记录' in text
    assert '无法读取 1 条记录（未计入统计）' in text
    assert main_module._run_command(shell, 'archive', ['show', job.id]) == 0


def test_archive_errors_leave_shell_usable_and_produce_failure_exit_code(shell):
    shell.onecmd('archive')
    assert shell.last_command_ok
    job = DownloadJob(
        'first', '未完成计划', '', [JobVolume('正篇', '第一话', 'https://first.test/1')]
    )
    shell.job_store.save(job)
    assert main_module._run_command(shell, 'archive', [job.id]) == 1
    assert shell.job_store.load(job.id).state == 'pending'
    assert main_module._run_command(shell, 'archive', ['restore', 'abcd']) == 1
    shell.onecmd('archive list 0')
    assert not shell.last_command_ok
    shell.onecmd('help archive')
    assert '不改变漫画文件' in shell.console.file.getvalue()
    shell.onecmd('tasks')
    assert shell.last_command_ok


def test_blank_line_does_not_repeat_download(shell, monkeypatch):
    calls = []
    monkeypatch.setattr(shell, 'do_d', calls.append)
    shell.onecmd('d 1')
    shell.onecmd('')
    shell.onecmd('   ')
    assert calls == ['1']


def test_retry_all_handles_plans_and_standalone_chapters_without_duplicate_attempts(
    shell, monkeypatch
):
    job = DownloadJob(
        'first',
        '漫画',
        'https://first.test/comic',
        [
            JobVolume('正篇', '第一话', 'https://first.test/1'),
            JobVolume('正篇', '第二话', 'https://first.test/2'),
        ],
    )
    shell.job_store.save(job)
    tasks = [
        shell.task_store.start(
            source_name='first',
            volume_name=f'第{index}话',
            source_url=f'https://first.test/{index}',
            target_path=shell.task_store.output_dir / f'comic/book/{index}',
        )
        for index in (1, 3)
    ]
    attempts = []

    def retry_job(job_id):
        attempts.append(('job', job_id))
        shell.last_command_ok = False

    def retry_chapter(task):
        attempts.append(('chapter', task.task_id))
        return VolumeDownloadResult(task.volume_name, task.source_url, 'downloaded')

    monkeypatch.setattr(shell, '_retry_job', retry_job)
    monkeypatch.setattr(shell, '_retry_download_task', retry_chapter)
    shell.do_retry('all')
    assert attempts == [('job', job.id), ('chapter', tasks[1].task_id)]
    assert shell.last_command_ok is False


def test_retry_without_selection_lists_both_record_types(shell):
    job = DownloadJob(
        'first',
        '漫画',
        'https://first.test/comic',
        [
            JobVolume('正篇', '第一话', 'https://first.test/1'),
        ],
    )
    shell.job_store.save(job)
    task = shell.task_store.start(
        source_name='first',
        volume_name='独立章节',
        source_url='https://first.test/2',
        target_path=shell.task_store.output_dir / 'comic/book/2',
    )
    assert main_module._run_command(shell, 'retry', []) == 0
    rendered = shell.console.file.getvalue()
    assert job.id[:12] in rendered
    assert task.task_id in rendered


@pytest.mark.parametrize(
    ('status', 'exit_code'), [('healthy', 0), ('degraded', 1), ('unavailable', 1)]
)
def test_source_check_cli_reports_health_and_resets_previous_failure(
    shell, monkeypatch, status, exit_code
):
    monkeypatch.setattr(
        shell,
        '_check_source',
        lambda name: SourceVerification(status=status, checked_at='2026-09-29T00:00:00+00:00'),
    )
    shell.last_command_ok = False
    assert main_module._run_command(shell, 'check', ['first']) == exit_code
    assert main_module._run_command(shell, 'sources', []) == 0


def test_eof_closes_context_and_stops_loop(shell, monkeypatch):
    closed = []
    monkeypatch.setattr(shell.context, 'destroy', lambda: closed.append(True))
    assert shell.onecmd('EOF') is True
    assert closed == [True]


def test_source_change_invalidates_details_but_preserves_results(shell):
    shell.onecmd('s 测试')
    shell.onecmd('i 1')
    shell.onecmd('source second')
    assert shell.context.comic is None
    assert len(shell.context.searched_results) == 2
    shell.onecmd('v 1')
    assert shell.last_command_ok is False
    assert not hasattr(shell.context.source, 'downloaded_urls')


@pytest.mark.parametrize('selection', ['1', 'first'])
def test_direct_source_selection(shell, selection):
    assert not shell.onecmd(f'source {selection}')
    assert shell.current_source_name == 'first'
    assert shell.last_command_ok is True


@pytest.mark.parametrize('input_text', ['\n', 'q\n', 'invalid\nq\n', ''])
def test_source_menu_can_cancel(shell, input_text):
    shell.stdin = StringIO(input_text)
    assert not shell.onecmd('source')
    assert shell.current_source_name is None


def test_source_menu_without_enabled_sources_does_not_prompt(shell, monkeypatch):
    shell.source_options = []
    monkeypatch.setattr(shell, '_read_prompt_line', lambda _: pytest.fail('unexpected prompt'))
    shell.onecmd('source')
    assert shell.last_command_ok is False


@pytest.mark.parametrize('command', ['i invalid', 'i 0', 'i'])
def test_invalid_info_cannot_leave_previous_comic_downloadable(shell, command):
    shell.onecmd('i https://first.test/comic')
    assert shell.context.comic is not None
    shell.onecmd(command)
    assert shell.context.comic is None
    shell.onecmd('d')
    assert shell.last_command_ok is False


def test_parser_exception_is_recoverable_and_clears_stale_details(shell, monkeypatch):
    shell.onecmd('i https://first.test/comic')

    def fail_info(url):
        raise ValueError('网页格式已改变 [red]')

    monkeypatch.setattr(shell.context.source, 'info', fail_info)
    assert not shell.onecmd('i https://first.test/another')
    assert shell.context.comic is None
    assert shell.last_command_ok is False
    assert not shell.onecmd('status')
    assert '网页格式已改变 [red]' in shell.console.file.getvalue()


@pytest.mark.parametrize(
    'url, expected',
    [
        ('https://first.test/comic', True),
        ('https://FIRST.test/comic', True),
        ('http://first.test/comic', True),
        ('https://first.test:443/comic', True),
        ('http://first.test:80/comic', True),
        ('https://first.test.evil.test/comic', False),
        ('https://first.test@evil.test/comic', False),
        ('https://user@first.test/comic', False),
        ('https://first.test:bad/comic', False),
        ('https://first.test:123/comic', False),
        ('file://first.test/comic', False),
        ('https://[invalid', False),
    ],
)
def test_source_url_matching_uses_host(url, expected):
    assert url_belongs_to_source(url, 'https://first.test') is expected


@pytest.mark.parametrize(
    'status, exit_code',
    [
        ('downloaded', 0),
        ('skipped', 0),
        ('partial', 1),
        ('failed', 1),
    ],
)
def test_download_exit_code_reflects_actual_summary(shell, monkeypatch, status, exit_code):
    shell.onecmd('source first')
    monkeypatch.setattr(
        shell.context.source,
        '__download_vol__',
        lambda path, name, url, progress: VolumeDownloadResult(name, url, status),
    )
    assert main_module._run_command(shell, 'download', ['https://first.test/comic']) == exit_code


def test_invalid_range_exit_code_and_no_download(shell):
    result = main_module._run_command(
        shell, 'download_vols', ['https://first.test/comic', '1', '9']
    )
    assert result == 1
    assert not hasattr(shell.context.source, 'downloaded_urls')


def test_empty_download_plan_is_failure(shell, monkeypatch):
    shell.onecmd('source first')
    monkeypatch.setattr(shell.context.source, 'info', lambda url: Comic())
    assert main_module._run_command(shell, 'download', ['https://first.test/comic']) == 1


def test_lookalike_url_is_rejected_even_when_source_selected(shell, monkeypatch):
    shell.onecmd('source first')
    monkeypatch.setattr(
        shell.context.source, 'info', lambda url: pytest.fail('unsupported URL was fetched')
    )
    assert main_module._run_command(shell, 'info', ['https://first.test.evil.test/comic']) == 1


def test_empty_group_does_not_initialize_download_driver(shell, monkeypatch):
    shell.onecmd('i https://first.test/comic')
    shell.context.comic.books[0].vols = []
    monkeypatch.setattr(
        shell, '_ensure_source_download_ready', lambda: pytest.fail('empty group needs no driver')
    )
    shell.onecmd('v 1')
    assert shell.last_command_ok is False


def test_search_all_failures_and_empty_success_are_distinct(shell, monkeypatch):
    def fail_search(self, keyword):
        raise OSError('离线')

    monkeypatch.setattr(WorkflowSource, 'search', fail_search)
    assert main_module._run_command(shell, 'search', ['漫画']) == 1
    assert '所有搜索源均失败' in shell.console.file.getvalue()
    monkeypatch.setattr(WorkflowSource, 'search', lambda self, keyword: [])
    assert main_module._run_command(shell, 'search', ['漫画']) == 0


def test_shell_task_history_and_retry_after_new_session(shell, monkeypatch, tmp_path):
    shell.onecmd('i https://first.test/comic')
    source = shell.context.source
    original_download = source.__download_vol__

    def interrupted(path, name, url, progress):
        if url.endswith('/3'):
            raise KeyboardInterrupt
        return original_download(path, name, url, progress)

    monkeypatch.setattr(source, '__download_vol__', interrupted)
    with pytest.raises(KeyboardInterrupt):
        shell.onecmd('v 1 2 4')
    jobs, errors = shell.job_store.list_jobs()
    assert not errors
    job = jobs[0]
    assert len(job.volumes) == 3
    assert job.state == 'interrupted'
    shell.onecmd(f'tasks {job.id[:12]}')
    assert '已中断' in shell.console.file.getvalue()

    restarted = Shell(str(tmp_path))
    try:
        assert main_module._run_command(restarted, 'retry', [job.id[:12]]) == 0
        assert restarted.context.comic is None
        assert isinstance(restarted.context.source, WorkflowSource)
        assert restarted.context.source.downloaded_urls == [
            'https://first.test/3',
            'https://first.test/4',
        ]
        assert len(restarted.job_store.list_jobs()[0]) == 1
        assert restarted.job_store.load(job.id).state == 'completed'
    finally:
        restarted.context.destroy()


def test_tasks_does_not_initialize_browser_or_create_history_directory(shell, monkeypatch):
    monkeypatch.setattr(shell.context, 'ensure_driver', lambda _: pytest.fail('unexpected browser'))
    assert main_module._run_command(shell, 'tasks', []) == 0
    assert not shell.job_store.directory.exists()


def make_browsable_jobs(shell, count):
    jobs = []
    for index in range(count):
        job = DownloadJob(
            'first',
            f'漫画{index:03d}',
            'https://first.test/comic',
            [
                JobVolume('正篇', f'第{number:03d}话', f'https://first.test/{number}')
                for number in range(1, 66)
            ],
            id=f'{index + 1:032x}',
            state='failed',
        )
        for volume in job.volumes:
            volume.result = VolumeDownloadResult(volume.name, volume.url, 'failed', message='超时')
        shell.job_store.save(job)
        jobs.append(job)
    return jobs


def test_task_pages_filters_and_stable_details(shell):
    jobs = make_browsable_jobs(shell, 23)
    shell.onecmd('tasks unfinished')
    output = shell.console.file
    first = output.getvalue()
    assert '漫画022' in first
    assert '漫画000' not in first
    assert 'tasks next' in first
    shell.onecmd('tasks next')
    assert shell.task_query.page == 2
    assert '漫画000' in output.getvalue()
    shell.onecmd('tasks next')
    assert shell.last_command_ok is False
    assert shell.task_query.page == 2
    shell.onecmd(f'tasks {jobs[0].id} failed 2')
    assert shell.task_query.job_id == jobs[0].id
    assert shell.task_query.status == 'failed'
    detail = output.getvalue()[len(first) :]
    assert '第031话' in detail
    assert '第060话' in detail
    assert '第061话' not in detail
    shell.onecmd('tasks next')
    assert '第065话' in output.getvalue()
    assert shell.task_query.page == 3
    shell.onecmd('tasks prev')
    assert shell.task_query.page == 2
    shell.onecmd('tasks')
    assert shell.task_query.job_id is None
    assert shell.task_query.status == 'all'
    assert shell.task_query.page == 1


def test_task_filter_does_not_change_retry_scope_or_current_comic(shell):
    shell.onecmd('i https://first.test/comic')
    comic = shell.context.comic
    job = make_browsable_jobs(shell, 1)[0]
    job.volumes[0].result = None
    shell.job_store.save(job)
    shell.onecmd(f'tasks {job.id} failed')
    assert shell.context.comic is comic
    assert len(shell.job_store.load(job.id).remaining) == 65
    shell.onecmd(f'retry {job.id}')
    assert len(shell.context.source.downloaded_urls) == 65
    assert shell.job_store.load(job.id).state == 'completed'


def test_task_browser_refreshes_changed_records_and_handles_no_matches(shell):
    job = make_browsable_jobs(shell, 1)[0]
    shell.onecmd('tasks completed')
    assert shell.last_command_ok is True
    assert '匹配 0 / 1 项' in shell.console.file.getvalue()
    for volume in job.volumes:
        volume.result = VolumeDownloadResult(volume.name, volume.url, 'skipped')
    job.state = 'completed'
    shell.job_store.save(job)
    shell.onecmd('tasks completed')
    assert '匹配 1 / 1 项' in shell.console.file.getvalue()
    shell.onecmd(f'tasks {job.id} failed')
    assert shell.last_command_ok is True
    assert '没有符合当前筛选的章节' in shell.console.file.getvalue()


@pytest.mark.parametrize('archived', [False, True])
def test_chapter_find_keeps_original_indices_and_query_across_pages(shell, archived):
    job = make_browsable_jobs(shell, 1)[0]
    for index, volume in enumerate(job.volumes):
        volume.book_name = '[Side]' if index % 2 else '正篇'
        if archived:
            volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
    job.state = 'completed' if archived else 'failed'
    shell.job_store.save(job)
    if archived:
        shell.job_store.archive(job.id)
    command = f'archive show {job.id}' if archived else f'tasks {job.id} failed'
    navigate = 'archive' if archived else 'tasks'
    shell.onecmd(f'{command} find [SIDE] 话')
    output = shell.console.file
    assert shell.last_command_ok and '匹配 32 / 65 项' in output.getvalue()
    assert '第002话' in output.getvalue() and '第001话' not in output.getvalue()
    output.seek(0)
    output.truncate()
    shell.onecmd(f'{navigate} next')
    text = output.getvalue()
    assert shell.last_command_ok and '第 2/2 页' in text
    assert '第062话' in text and '第064话' in text and '第060话' not in text
    shell.onecmd(f'{navigate} next')
    assert not shell.last_command_ok
    shell.onecmd(f'{navigate} prev')
    assert shell.last_command_ok


def test_task_detail_navigation_keeps_resolved_id_if_prefix_becomes_ambiguous(shell):
    job = make_browsable_jobs(shell, 1)[0]
    job.id = 'abcd' + '0' * 28
    shell.job_store.save(job)
    shell.onecmd('tasks abcd')
    assert shell.task_query.job_id == job.id
    job.id = 'abcd' + '1' * 28
    shell.job_store.save(job)
    shell.onecmd('tasks next')
    assert shell.last_command_ok is True
    assert shell.task_query.job_id == 'abcd' + '0' * 28


def test_corrupt_task_is_reported_without_hiding_valid_tasks(shell):
    job = make_browsable_jobs(shell, 1)[0]
    (shell.job_store.directory / f'{"f" * 32}.json').write_text('{broken', encoding='utf-8')
    shell.onecmd('tasks')
    assert shell.last_command_ok is False
    assert job.comic_name in shell.console.file.getvalue()
    assert '无法读取任务记录' in shell.console.file.getvalue()


def test_direct_task_command_limits_output_and_provides_explicit_page_commands(shell):
    make_browsable_jobs(shell, 23)
    assert main_module._run_command(shell, 'tasks', ['failed']) == 0
    output = shell.console.file.getvalue()
    assert 'tasks failed 2' in output
    assert 'tasks next' not in output
    assert '漫画000' not in output
    assert main_module._run_command(shell, 'tasks', ['failed', '2']) == 0
    assert '漫画000' in shell.console.file.getvalue()


def test_task_find_keeps_query_across_pages_and_preserves_comic(shell):
    shell.onecmd('i https://first.test/comic')
    comic = shell.context.comic
    jobs = make_browsable_jobs(shell, 23)
    shell.onecmd('tasks failed find 漫画 FIRST')
    assert shell.last_command_ok
    assert shell.task_query.keyword == '漫画 FIRST'
    shell.onecmd('tasks next')
    assert shell.task_query.page == 2
    assert shell.task_query.keyword == '漫画 FIRST'
    shell.onecmd('tasks next')
    assert not shell.last_command_ok
    assert shell.task_query.page == 2
    shell.onecmd('tasks find 漫画000')
    assert shell.task_query.page == 1
    assert shell.context.comic is comic
    assert len(shell.job_store.load(jobs[0].id).remaining) == 65
    shell.onecmd('tasks find 不存在的漫画')
    assert shell.last_command_ok
    assert '匹配 0 / 23 项' in shell.console.file.getvalue()
    shell.onecmd('tasks')
    assert shell.task_query.keyword == ''


def test_direct_find_navigation_keeps_explicit_query(shell):
    make_browsable_jobs(shell, 23)
    assert main_module._run_command(shell, 'tasks', ['failed', 'find', '漫画']) == 0
    assert 'tasks failed 2 find 漫画' in shell.console.file.getvalue()
    assert main_module._run_command(shell, 'tasks', ['failed', '2', 'find', '漫画']) == 0
    assert '漫画000' in shell.console.file.getvalue()


def test_full_download_saves_all_groups(shell, monkeypatch):
    shell.onecmd('i https://first.test/comic')
    extra = ComicBook()
    extra.name = '番外'
    extra.vols = [ComicVolume('特别篇', 'https://first.test/extra')]
    shell.context.comic.books.append(extra)
    shell.onecmd('d')
    job = shell.job_store.list_jobs()[0][0]
    assert len(job.volumes) == 6
    assert job.volumes[-1].book_name == '番外'
    assert job.state == 'completed'


def test_partial_catalog_warns_before_downloading_only_available_chapters(shell, monkeypatch):
    original = WorkflowSource.info

    def partial_info(self, url):
        comic = original(self, url)
        comic.parse_warnings = ['追加章节请求失败，当前列表可能不完整。']
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', partial_info)
    shell.onecmd('i https://first.test/comic')
    assert '章节解析提示' in shell.console.file.getvalue()
    shell.console.file.seek(0)
    shell.console.file.truncate(0)
    shell.onecmd('d https://first.test/comic')
    assert shell.last_command_ok is True
    output = shell.console.file.getvalue()
    assert output.index('章节解析提示') < output.index('下载任务已保存')
    job = shell.job_store.list_jobs()[0][0]
    assert len(job.volumes) == 5
    assert job.state == 'completed'


def test_unavailable_driver_keeps_retryable_plan(shell, monkeypatch):
    shell.onecmd('i https://first.test/comic')
    monkeypatch.setattr(shell, '_ensure_source_download_ready', lambda: False)
    shell.onecmd('v 1 2 3')
    jobs, _ = shell.job_store.list_jobs()
    assert shell.last_command_ok is False
    assert len(jobs) == 1
    assert len(jobs[0].remaining) == 2
    assert jobs[0].state == 'pending'


def test_retry_missing_source_preserves_job(shell):
    shell.onecmd('i https://first.test/comic')
    shell.onecmd('v 1 2 3')
    job = shell.job_store.list_jobs()[0][0]
    job.volumes[0].result = None
    job.state = 'interrupted'
    job.source_name = 'removed'
    shell.job_store.save(job)
    shell.onecmd(f'retry {job.id[:12]}')
    assert shell.last_command_ok is False
    assert shell.job_store.load(job.id).state == 'interrupted'


def make_search_results(source, count):
    results = []
    for index in range(1, count + 1):
        comic = Comic()
        comic.name = f'{source.profile.source_name}-{index:03d}'
        comic.url = f'{source.base_url}/{index}'
        results.append(comic)
    return results


def prepare_search_paging(shell, monkeypatch):
    calls = []

    def search(source, keyword):
        calls.append((source.profile.source_name, keyword, 'first'))
        source.search_next_url = f'{source.base_url}/page2'
        return make_search_results(source, 25)

    def next_page(source, keyword, url):
        calls.append((source.profile.source_name, keyword, url))
        source.search_next_url = None
        results = make_search_results(source, 26)
        return [results[0], results[-1], results[-1]]

    monkeypatch.setattr(WorkflowSource, 'supports_search_pagination', True)
    monkeypatch.setattr(WorkflowSource, 'search', search)
    monkeypatch.setattr(WorkflowSource, 'search_next_page', next_page)
    shell.onecmd('s 分页 漫画')
    for cursor in shell.search_pages.values():
        cursor.last_attempt = float('-inf')
    return calls


@pytest.mark.parametrize('width', [48, 80, 120])
def test_more_appends_unique_rows_keeps_original_selection_filter_and_comic(
    shell, monkeypatch, width
):
    shell.console.width = width
    calls = prepare_search_paging(shell, monkeypatch)
    original = list(shell.context.searched_results)
    shell.onecmd('i 2')
    current_comic, current_source = shell.context.comic, shell.current_source_name
    shell.onecmd('f first')
    shell.onecmd('p 2')
    entries = tuple(SearchItem.from_comic(i, c) for i, c in enumerate(original))
    state = BrowserState(
        entries, shell.search_keyword, shell.search_generation, filter_text='first'
    )
    state.selected = 24
    state.list_scroll = 20
    state.focus = 'details'
    cached = Detail(['缓存详情'], current_comic)
    state.remember(entries[24], cached)
    shell.browser_state = state
    action = DownloadAction(shell.search_generation, entries[24])
    shell.onecmd('more first')
    assert shell.last_command_ok
    assert calls[-1] == ('first', '分页 漫画', 'https://first.test/page2')
    assert len(calls) == 3
    assert shell.context.searched_results[:50] == original
    assert len(shell.context.searched_results) == 51
    assert shell.context.searched_results[-1].url == 'https://first.test/26'
    assert shell.search_filter == 'first' and shell.search_page == 2
    assert shell.search_result_indices == [*range(25), 50]
    assert shell.browser_state is state and state.current == entries[24]
    assert state.details[entries[24].key] is cached and state.focus == 'details'
    assert state.list_scroll == 20
    assert action.matches(shell.search_generation, shell.context.searched_results)
    assert shell.context.comic is current_comic and shell.current_source_name == current_source
    assert shell.search_pages['first'].pages == 2 and shell.search_pages['first'].next_url is None
    assert shell.search_pages['second'].pages == 1
    text = ''.join(shell.console.file.getvalue().split())
    assert '新增1条' in text and '网站搜索分页' in text
    assert '新增原序号51–51' in text
    shell.onecmd('more first')
    assert shell.last_command_ok and len(calls) == 3  # Terminal page does not refetch.
    shell.onecmd('i 51')
    assert shell.context.comic.url == 'https://first.test/26'


def test_more_partial_retry_deduplicates_and_only_advances_after_complete_page(shell, monkeypatch):
    prepare_search_paging(shell, monkeypatch)
    attempts = []

    def page(source, keyword, url):
        attempts.append(url)
        results = make_search_results(source, 27)
        source.search_next_url = f'{source.base_url}/page3'
        if len(attempts) == 1:
            source.search_error = '部分条目损坏'
            return [results[25]]
        return results[25:]

    monkeypatch.setattr(WorkflowSource, 'search_next_page', page)
    shell.onecmd('more first')
    cursor = shell.search_pages['first']
    assert not shell.last_command_ok
    assert cursor.pages == 1 and cursor.next_url == 'https://first.test/page2'
    assert len(shell.context.searched_results) == 51
    shell.onecmd('more first')
    assert not shell.last_command_ok and len(attempts) == 1
    assert '请等待' in shell.console.file.getvalue()
    cursor.last_attempt = float('-inf')
    shell.onecmd('more first')
    assert shell.last_command_ok
    assert attempts == ['https://first.test/page2'] * 2
    assert len(shell.context.searched_results) == 52
    assert cursor.pages == 2 and cursor.next_url == 'https://first.test/page3'


def test_browse_key_retries_partial_page_and_preserves_live_filter_and_selection(
    shell, monkeypatch
):
    prepare_search_paging(shell, monkeypatch)
    shell.onecmd('i 1')
    monkeypatch.setattr('downloader.shell.SEARCH_PAGE_INTERVAL', 600)
    original_comic = shell.context.comic
    attempts = []
    messages = []
    cached = Detail(['已加载的目录'], original_comic, range_start=(1, 2))

    def page(source, keyword, url):
        attempts.append(url)
        results = make_search_results(source, 27)
        if len(attempts) == 1:
            source.search_error = '条目缺失'
            return results[25:26]
        return results[25:]

    monkeypatch.setattr(WorkflowSource, 'search_next_page', page)
    monkeypatch.setattr(shell, '_browser_available', lambda: True)

    def terminal(state, worker, path, overwrite):
        messages.append(state.message)
        turn = len(messages)
        if turn == 1:
            state.remember(state.items[24], cached)
            keys = '/first-02\r\x1b[Fmq'  # Highlight first-025, then fetch.
        else:
            assert state.current == state.items[24] and state.details[state.current.key] is cached
            assert state.filter_text == 'first-02'
            if turn == 3:
                shell.search_pages['first'].last_attempt = float('-inf')
            keys = 'mq' if turn < 4 else 'mjq'
        browser = SearchBrowser(state, worker, path, overwrite, input=pipe, output=DummyOutput())
        pipe.send_text(keys)
        return browser

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        monkeypatch.setattr('downloader.shell.SearchBrowser', terminal)
        shell.onecmd('browse')

    assert attempts == ['https://first.test/page2'] * 2
    assert '本页不完整' in messages[1] and '条目缺失' in messages[1]
    assert '请等待' in messages[2]
    assert '已到末页' in messages[3] and '新增 1 条（#52）' in messages[3]
    assert '筛选命中 1 条' in messages[3]
    assert shell.browser_state.current.index == 51
    assert shell.search_result_indices == [*range(19, 25), 50, 51]
    assert shell.context.comic is original_comic and cached.range_start == (1, 2)
    assert not shell.job_store.directory.exists()


def test_more_failure_and_interrupt_preserve_cursor_results_and_browser(shell, monkeypatch):
    prepare_search_paging(shell, monkeypatch)
    original = list(shell.context.searched_results)
    cursor = shell.search_pages['first']

    def fail(*args):
        raise RuntimeError('网络故障')

    monkeypatch.setattr(WorkflowSource, 'search_next_page', fail)
    shell.onecmd('more first')
    assert not shell.last_command_ok and cursor.pages == 1
    assert cursor.next_url == 'https://first.test/page2'
    assert shell.context.searched_results == original

    def interrupt(*args):
        raise KeyboardInterrupt

    cursor.last_attempt = float('-inf')
    monkeypatch.setattr(WorkflowSource, 'search_next_page', interrupt)
    with pytest.raises(KeyboardInterrupt):
        shell.onecmd('more first')
    assert cursor.pages == 1 and cursor.next_url == 'https://first.test/page2'
    assert shell.context.searched_results == original


def test_browser_discards_stale_page_action_and_returns_to_list_on_interrupt(shell, monkeypatch):
    prepare_search_paging(shell, monkeypatch)
    original = list(shell.context.searched_results)
    calls = []
    messages = []

    def interrupt(source, keyword, url):
        calls.append(url)
        raise KeyboardInterrupt

    class Browser:
        def __init__(self, state, *args):
            self.state = state

        def run(self):
            messages.append(self.state.message)
            action = self.state.next_page_action()
            if len(messages) == 1:
                return replace(action, url='old-page')
            return action if len(messages) == 2 else None

    monkeypatch.setattr(WorkflowSource, 'search_next_page', interrupt)
    monkeypatch.setattr(shell, '_browser_available', lambda: True)
    monkeypatch.setattr('downloader.shell.SearchBrowser', Browser)
    shell.onecmd('browse')

    assert calls == ['https://first.test/page2']
    assert '分页已变更' in messages[1] and '已中断' in messages[2]
    assert shell.search_pages['first'].next_url == calls[0]
    assert shell.context.searched_results == original
    assert not shell.last_command_ok


def test_more_requires_search_or_supported_source_and_new_search_resets_cursors(shell, monkeypatch):
    shell.onecmd('more')
    assert not shell.last_command_ok
    shell.onecmd('s 漫画')
    shell.onecmd('more first')
    assert not shell.last_command_ok and not shell.search_pages
    calls = prepare_search_paging(shell, monkeypatch)
    for command in ('more', 'more unknown', 'more first extra', 'more 0', 'more 3'):
        shell.onecmd(command)
    assert len(calls) == 2
    shell.onecmd('more 1')
    assert shell.last_command_ok and len(calls) == 3
    shell.onecmd('s 新关键词')
    assert shell.search_keyword == '新关键词'
    assert len(shell.context.searched_results) == 50
    assert all(c.pages == 1 and not c.visited for c in shell.search_pages.values())
    assert shell.browser_state is None
    shell.onecmd('more first')
    assert (
        not shell.last_command_ok and len(calls) == 5
    )  # Initial-page request also starts cooldown.


def test_search_pagination_keeps_all_results_and_original_selection_indices(shell, monkeypatch):
    searches = []

    def search(self, keyword):
        searches.append(self.profile.source_name)
        return make_search_results(self, 25)

    monkeypatch.setattr(WorkflowSource, 'search', search)
    shell.onecmd('s 漫画')
    assert len(shell.context.searched_results) == 50
    assert 'first-020' in shell.console.file.getvalue()
    assert 'first-021' not in shell.console.file.getvalue()
    shell.onecmd('p 2')
    assert 'first-021' in shell.console.file.getvalue()
    shell.onecmd('i 21')
    assert shell.context.comic.url == 'https://first.test/21'
    assert sorted(searches) == ['first', 'second']


def test_long_chapter_pagination_preserves_download_range(shell):
    shell.onecmd('i https://first.test/comic')
    book = shell.context.comic.books[0]
    book.vols = [ComicVolume(f'V{i:04d}', f'https://first.test/{i}') for i in range(1, 126)]
    shell._print_comic_info(shell.context.comic)
    assert 'V0060' in shell.console.file.getvalue()
    assert 'V0061' not in shell.console.file.getvalue()
    shell.onecmd('ch 1 2')
    assert 'V0061' in shell.console.file.getvalue()
    assert 'V0120' in shell.console.file.getvalue()
    assert 'V0121' not in shell.console.file.getvalue()
    shell.onecmd('v 1 61 62')
    assert shell.context.source.downloaded_urls == [
        'https://first.test/61',
        'https://first.test/62',
    ]


def test_filter_navigation_preserves_selection_and_never_searches_again(shell, monkeypatch):
    searches = []

    def search(self, keyword):
        searches.append(keyword)
        results = make_search_results(self, 25)
        for comic in results:
            comic.author = '测试作者'
        return results

    monkeypatch.setattr(WorkflowSource, 'search', search)
    shell.onecmd('s 漫画')
    original = list(shell.context.searched_results)
    shell.onecmd('f SECOND 测试作者')
    assert shell.search_result_indices == list(range(25, 50))
    assert shell.search_page == 1
    shell.onecmd('p next')
    assert shell.search_page == 2
    assert 'second-025' in shell.console.file.getvalue()
    shell.onecmd('p')
    assert shell.search_page == 2
    shell.onecmd('p next')
    assert shell.last_command_ok is False
    assert shell.search_page == 2
    shell.onecmd('p prev')
    assert shell.search_page == 1
    shell.onecmd('i 46')
    assert shell.context.comic.url == 'https://second.test/21'
    shell.onecmd('d 46')
    assert shell.last_command_ok is True
    assert shell.job_store.list_jobs()[0][0].comic_url == 'https://second.test/21'
    assert shell.context.searched_results == original
    assert searches == ['漫画', '漫画']
    shell.onecmd('f')
    assert shell.search_result_indices is None
    assert shell.search_filter == ''
    assert shell.search_page == 1


@pytest.mark.parametrize('term', ['测试漫画源', '[red]', 'FIRST'])
def test_filter_matches_literal_titles_and_source_names(shell, term):
    shell.onecmd('s 漫画')
    shell.onecmd(f'f {term}')
    assert shell.last_command_ok is True
    assert shell.search_result_indices == ([0] if term == 'FIRST' else [0, 1])


def test_empty_filter_results_are_recoverable_and_new_search_resets_view(shell):
    shell.onecmd('f 漫画')
    assert shell.last_command_ok is False
    shell.onecmd('s 漫画')
    shell.onecmd('i 1')
    comic = shell.context.comic
    shell.onecmd('f 无匹配内容')
    assert shell.last_command_ok is True
    assert shell.search_result_indices == []
    assert shell.context.comic is comic
    shell.onecmd('status')
    assert '匹配 0 / 2 条' in shell.console.file.getvalue()
    shell.onecmd('p next')
    assert shell.last_command_ok is False
    shell.onecmd('f')
    assert shell.search_result_indices is None
    shell.onecmd('f first')
    shell.onecmd('s 新搜索')
    assert shell.search_filter == ''
    assert shell.search_result_indices is None
    assert shell.search_page == 1


def test_chapter_navigation_remembers_each_group_and_resets_for_new_comic(shell):
    shell.onecmd('i https://first.test/comic')
    book = shell.context.comic.books[0]
    book.vols = [ComicVolume(f'V{i}', f'https://first.test/{i}') for i in range(125)]
    shell.context.comic.books.append(book)
    shell.onecmd('ch 1 next')
    shell.onecmd('ch 2 3')
    shell.onecmd('ch 1')
    assert shell.chapter_pages == {0: 2, 1: 3}
    shell.onecmd('ch 1 prev')
    shell.onecmd('ch 1 prev')
    assert shell.last_command_ok is False
    assert shell.chapter_pages == {0: 1, 1: 3}
    shell.onecmd('i https://second.test/comic')
    assert shell.chapter_pages == {}


@pytest.mark.parametrize(
    'command',
    [
        'p 0',
        'p x',
        'p 99',
        'ch',
        'ch 1 0',
        'ch 2',
        'ch 1 x',
    ],
)
def test_invalid_page_does_not_clear_current_selection(shell, command):
    shell.onecmd('s 漫画')
    shell.onecmd('i 1')
    comic = shell.context.comic
    results = list(shell.context.searched_results)
    assert not shell.onecmd(command)
    assert shell.last_command_ok is False
    assert shell.context.comic is comic
    assert shell.context.searched_results == results


def test_direct_search_command_prints_all_results_without_interactive_pagination(
    shell, monkeypatch
):
    monkeypatch.setattr(
        WorkflowSource, 'search', lambda self, keyword: make_search_results(self, 25)
    )
    assert main_module._run_command(shell, 'search', ['漫画']) == 0
    assert 'first-025' in shell.console.file.getvalue()
    assert 'second-025' in shell.console.file.getvalue()
    assert '第 1/3 页' not in shell.console.file.getvalue()


def test_direct_info_command_prints_all_chapters(shell, monkeypatch):
    def info(self, url):
        comic = Comic()
        comic.url = url
        comic.name = '漫画'
        book = ComicBook()
        book.name = '正篇'
        book.vols = [ComicVolume(f'V{i:04d}', f'https://first.test/{i}') for i in range(1, 126)]
        comic.books = [book]
        return comic

    monkeypatch.setattr(WorkflowSource, 'info', info)
    assert main_module._run_command(shell, 'info', ['https://first.test/comic']) == 0
    assert 'V0125' in shell.console.file.getvalue()


def test_slow_browser_initialization_does_not_block_http_progress(shell, monkeypatch):
    binding = shell.source_bindings['first']
    shell.source_bindings['first'] = replace(
        binding, profile=replace(binding.profile, search_requires_driver=True)
    )
    entered = threading.Event()
    release = threading.Event()
    updates = []

    def ensure_driver(manager, profile):
        entered.set()
        assert release.wait(3), 'HTTP progress was blocked by browser initialization'
        return True

    def search(self, keyword):
        if self.profile.source_name == 'second':
            assert entered.wait(3)
        return make_search_results(self, 1)

    class Status:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def update(self, message):
            updates.append(str(message))
            if 'second' in str(message):
                release.set()

    monkeypatch.setattr(DriverManager, 'ensure_driver', ensure_driver)
    monkeypatch.setattr(WorkflowSource, 'search', search)
    monkeypatch.setattr(shell.presenter, 'status', lambda *a, **kw: Status())
    shell.onecmd('s 漫画')
    assert shell.last_command_ok is True
    assert 'second' in updates[0]
    assert [comic.source for comic in shell.context.searched_results] == ['first', 'second']


@pytest.mark.parametrize('fail', [False, True])
def test_search_browser_lifetime_stays_on_worker_thread(shell, monkeypatch, fail):
    binding = shell.source_bindings['first']
    shell.source_bindings['first'] = replace(
        binding, profile=replace(binding.profile, search_requires_driver=True)
    )
    events = []

    class Driver:
        def quit(self):
            events.append(('close', threading.get_ident()))

    def init_driver(manager, profile):
        events.append(('create', threading.get_ident()))
        manager.current_driver = Driver()
        return True

    def search(source, keyword):
        if source.driver is not None:
            events.append(('search', threading.get_ident()))
            if fail:
                raise RuntimeError('search failure')
        return []

    monkeypatch.setattr(DriverManager, 'init_driver', init_driver)
    monkeypatch.setattr(WorkflowSource, 'search', search)
    shell.onecmd('s 漫画')
    assert [action for action, _ in events] == ['create', 'search', 'close']
    assert len({thread for _, thread in events}) == 1
    assert events[0][1] != threading.get_ident()
    assert shell.context.driver is None
    assert shell.context.drivers == {}


def test_known_unavailable_sources_are_reported_and_not_counted_as_success(shell, monkeypatch):
    monkeypatch.setattr(WorkflowSource, 'search_unavailable_reason', '需要验证码')
    monkeypatch.setattr(WorkflowSource, 'search', lambda *a: pytest.fail('should not search'))
    shell.onecmd('s 漫画')
    assert shell.last_command_ok is False
    assert all(outcome.state == 'skipped' for outcome in shell.search_outcomes)
    assert '需要验证码' in shell.console.file.getvalue()


def test_partial_results_are_visible_even_when_no_source_fully_succeeds(shell, monkeypatch):
    def partial(self, keyword):
        self.search_error = '部分条目损坏'
        return make_search_results(self, 1)

    monkeypatch.setattr(WorkflowSource, 'search', partial)
    assert main_module._run_command(shell, 'search', ['漫画']) == 1
    assert len(shell.context.searched_results) == 2
    assert 'first-001' in shell.console.file.getvalue()
    assert '部分结果' in shell.console.file.getvalue()
