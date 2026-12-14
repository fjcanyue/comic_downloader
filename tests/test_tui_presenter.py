from __future__ import annotations

from datetime import timedelta, timezone
from io import StringIO

import pytest
from rich.cells import cell_len
from rich.console import Console

import downloader.tui as tui_module
from downloader.download.archive_batch import ArchiveBatch, ArchiveEntry
from downloader.download.job_archive import ArchiveQuery
from downloader.download.job_browser import JobSummary, TaskQuery
from downloader.download.jobs import DownloadJob, JobVolume
from downloader.models import (
    Comic,
    ComicBook,
    ComicVolume,
    DownloadSummary,
    ImageDownloadFailure,
    SearchOutcome,
    VolumeDownloadResult,
)
from downloader.tui import (
    RetryTaskView,
    SourceStat,
    SourceView,
    TerminalPresenter,
    format_local_timestamp,
)


@pytest.mark.parametrize('width', [48, 80, 120])
@pytest.mark.parametrize('state', ['ready', 'finished', 'cancelled'])
def test_restore_batch_feedback_is_literal_bounded_and_directional(width, state):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    entry = ArchiveEntry(
        JobSummary('a' * 32, '[red]漫画[/]', 'test', 'completed', '', 1, 0),
        'b' * 64,
        status='restored' if state == 'finished' else 'pending',
    )
    batch = ArchiveBatch(
        'c' * 32, 'D:/Comics', '[blue]漫画', '', [entry], state=state, operation='restore'
    )
    presenter.archive_batch(batch)
    presenter.archive_batches([batch])
    text = output.getvalue()
    plain = ''.join(text.replace('│', '').split())
    assert '[red]漫画[/]' in plain and '[blue]漫画' in plain
    assert '归档→任务列表' in plain and '批量恢复' in plain
    assert max(cell_len(line) for line in text.splitlines()) <= width
    if state == 'ready':
        assert '预览未移动任何任务' in plain
        assert f'archivebatchapply{batch.id}' in plain
        assert f'archivebatchcancel{batch.id}' in plain
    elif state == 'finished':
        assert '已恢复1' in plain and '恢复不会自动下载' in plain
    else:
        assert 'archivebatchrestore可重新预览' in plain


@pytest.mark.parametrize('width', [40, 80, 120])
def test_archive_views_show_literal_names_and_only_archive_navigation(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    volume = JobVolume('正篇', '第一话', 'https://example.test/1')
    volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
    job = DownloadJob('fixture', '[red]漫画[/]', '', [volume], state='completed')
    presenter.download_jobs([job], archived=True)
    presenter.download_job(job, archived=True)
    presenter.archive_navigation(ArchiveQuery(page=2), 45, 20, interactive=False)
    text = output.getvalue()
    plain = ''.join(text.replace('│', '').split())
    assert '[red]漫画[/]' in plain
    assert '已归档计划' in text
    assert '归档计划详情' in text
    assert f'archiverestore{job.id}' in plain
    assert 'archivelist1' in plain and 'archivelist3' in plain
    assert 'retry' not in text and 'tasks next' not in text


@pytest.mark.parametrize('width', [40, 80, 120])
@pytest.mark.parametrize('interactive', [True, False])
def test_archive_query_feedback_wraps_and_keeps_literal_keywords(width, interactive):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    query = ArchiveQuery(page=2, keyword='[red]猎人[/] MoRui')
    presenter.archive_position(query, 45, 80, 20, unreadable=2)
    presenter.archive_navigation(query, 45, 20, interactive=interactive)
    text = output.getvalue()
    plain = ''.join(text.replace('│', '').split())
    assert '[red]猎人[/]MoRui' in plain
    assert '匹配45/80项' in plain
    assert '第2/3页' in plain
    assert '无法读取2条记录（未计入统计）' in plain
    assert '仅含归档计划' in plain
    assert max(cell_len(line) for line in text.splitlines()) <= width
    if interactive:
        assert 'archiveprev上一页' in plain
        assert 'archivenext下一页' in plain
    else:
        assert 'archivelist1find[red]猎人[/]MoRui上一页' in plain
        assert 'archivelist3find[red]猎人[/]MoRui下一页' in plain


@pytest.mark.parametrize('width', [40, 80, 120])
def test_catalog_warnings_are_visible_literal_and_bounded(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    comic = Comic()
    comic.name = '详情回归'
    comic.parse_warnings = ['[red]追加章节失败[/]', *[f'提示{i}' for i in range(8)]]
    presenter.comic_info(comic)
    presenter.comic_parse_notes(comic, downloading=True)
    rendered = output.getvalue()
    assert '章节解析提示' in rendered
    assert '[red]追加章节失败[/]' in rendered
    assert '提示7' not in rendered
    assert '另有 4 项提示' in rendered
    assert '任务完成不代表网站全书已完整获取' in ''.join(rendered.replace('│', '').split())


@pytest.mark.parametrize('width', [40, 80, 120])
def test_filtered_search_shows_original_ids_literal_filter_and_navigation(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    comics = []
    for index in range(50):
        comic = Comic()
        comic.name = f'漫画{index + 1:03d}'
        comic.source = 'fixture'
        comics.append(comic)
    presenter.search_results(
        '漫画',
        comics,
        {'fixture': '测试源'},
        1.2,
        result_indices=list(range(25, 50)),
        filter_text='[red]',
        page=2,
    )
    rendered = output.getvalue()
    assert '[red]' in rendered
    assert '匹配 25 / 50 条' in rendered
    assert '漫画046' in rendered
    assert '漫画050' in rendered
    assert '漫画045' not in rendered
    assert 'p prev' in rendered
    assert 'p next' not in rendered
    assert '46' in rendered
    assert '第 2/2 页' in rendered


def test_empty_filter_shows_clear_action_instead_of_network_search_failure():
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=80, color_system=None))
    presenter.search_results('漫画', [Comic()], {}, 0.1, result_indices=[], filter_text='missing')
    rendered = output.getvalue()
    assert '匹配 0 / 1 条' in rendered
    assert 'f 清除筛选' in rendered
    assert '未找到与' not in rendered


def test_narrow_help_keeps_command_descriptions_readable():
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=40, color_system=None))
    presenter.welcome(['fixture'])
    rendered = output.getvalue()
    assert '…' not in rendered
    assert 'next/prev' in rendered
    assert '筛选缓存结果' in rendered


@pytest.mark.parametrize('width', [40, 80, 120])
def test_search_report_keeps_error_literal_and_explains_empty_results(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    presenter.search_report(
        [
            SearchOutcome('broken', [], '[red]HTTP 500[/]', 1.2),
            SearchOutcome('empty', [], None, 0.2),
            SearchOutcome('captcha', [], '使用 URL', 0, skipped=True),
        ]
    )
    rendered = output.getvalue()
    assert 'broken' in rendered
    assert '[red]HTTP 500[/]' in rendered
    assert '未检出' in rendered
    assert '跳过' in rendered
    assert '使用 URL' in rendered
    assert '可重试或改用漫画URL' in ''.join(rendered.split())


@pytest.mark.parametrize('width', [40, 80, 120])
def test_task_list_and_details_show_recovery_actions(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    volume = JobVolume('正篇', '[red]第一话[/]', 'https://example.test/1')
    volume.result = VolumeDownloadResult(volume.name, volume.url, 'failed', message='网络超时')
    job = DownloadJob('test', '测试漫画', 'https://example.test/comic', [volume], state='failed')
    presenter.download_jobs([job])
    assert job.id[:12] in output.getvalue()
    presenter.download_job(job)
    rendered = output.getvalue()
    assert job.id[:12] in rendered
    assert '测试漫画' in rendered
    assert '网络超时' in rendered
    assert 'retry' in rendered
    assert '0/1' in rendered


@pytest.mark.parametrize('width', [40, 80, 120])
def test_task_detail_filter_retains_original_chapter_numbers_and_literal_errors(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    volumes = [JobVolume('正篇', f'话{i:03d}', f'https://example.test/{i}') for i in range(1, 36)]
    volumes[30].result = VolumeDownloadResult(
        '话031', volumes[30].url, 'partial', message='[red]失败[/]'
    )
    job = DownloadJob('test', '漫画', 'https://example.test/comic', volumes, state='failed')
    presenter.task_position(TaskQuery(job.id, 'failed'), 1, 35, 30)
    presenter.download_job(job, volume_indices=[30])
    rendered = output.getvalue()
    assert '匹配 1 / 35 项' in rendered
    assert '话031' in rendered
    assert '话001' not in rendered
    assert '[red]失败[/]' in rendered
    assert '筛选不改变重试范围' in ''.join(rendered.split())
    assert '31' in rendered


def test_direct_task_navigation_provides_explicit_commands():
    presenter, output = presenter_with_output()
    presenter.task_navigation(TaskQuery(status='unfinished', page=2), 43, 20, interactive=False)
    rendered = output.getvalue()
    assert 'tasks unfinished 1' in rendered
    assert 'tasks unfinished 3' in rendered
    assert 'tasks next' not in rendered


@pytest.mark.parametrize('width', [40, 80, 120])
def test_task_overview_and_find_render_literal_text_and_source(width):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    job = JobSummary(
        'a' * 32, '[red]漫画[/]', 'fixture', 'failed', '2026-10-26T12:34:00+00:00', 5, 3
    )
    presenter.task_overview([job], unreadable=2)
    presenter.task_position(TaskQuery(keyword='[red]漫画[/]'), 1, 1, 20)
    presenter.download_jobs([job])
    rendered = output.getvalue()
    compact = ''.join(rendered.split())
    assert '全部计划1' in compact
    assert '无法读取2条记录' in compact
    assert '[red]漫画[/]' in compact
    assert 'fixture' in rendered
    assert '2/5' in rendered
    if width >= 100:
        assert format_local_timestamp(job.updated_at, '%Y-%m-%d %H:%M') in rendered
        assert '（UTC）' not in rendered
    assert all(cell_len(line) <= width for line in rendered.splitlines())


def test_format_local_timestamp_converts_utc_and_handles_edge_cases():
    plus8 = timezone(timedelta(hours=8))
    minus5 = timezone(timedelta(hours=-5))

    assert format_local_timestamp('2026-10-26T22:34:56+00:00', tz=plus8) == '2026-10-27 06:34:56'
    assert (
        format_local_timestamp('2026-10-26T22:34:56+00:00', '%Y-%m-%d %H:%M', tz=plus8)
        == '2026-10-27 06:34'
    )
    assert format_local_timestamp('2026-10-26T02:15:00Z', tz=minus5) == '2026-10-25 21:15:00'
    assert format_local_timestamp('2026-10-26T12:00:00+02:00', tz=plus8) == '2026-10-26 18:00:00'
    assert format_local_timestamp('2026-10-26T12:34:56', tz=plus8) == '2026-10-26 12:34:56'
    assert format_local_timestamp('') == ''
    assert format_local_timestamp('   ') == ''
    assert format_local_timestamp('invalid-time', tz=plus8) == 'invalid-time'


@pytest.mark.parametrize('width', [40, 80, 120])
def test_task_and_archive_views_display_created_and_updated_in_local_timezone(monkeypatch, width):
    plus8 = timezone(timedelta(hours=8))
    monkeypatch.setattr(
        tui_module,
        '_to_local_datetime',
        lambda value, tz=None: value.astimezone(plus8 if tz is None else tz),
    )

    volume = JobVolume('正篇', '第一话', 'https://example.test/1')
    volume.result = VolumeDownloadResult(volume.name, volume.url, 'downloaded')
    job = DownloadJob(
        'fixture',
        '时区测试漫画',
        'https://example.test/comic',
        [volume],
        id='a' * 32,
        state='completed',
        created_at='2026-10-26T17:05:09+00:00',
        updated_at='2026-10-26T22:34:56+00:00',
    )
    entry = ArchiveEntry(JobSummary.from_job(job), 'b' * 64)
    batch = ArchiveBatch(
        'c' * 32,
        'D:/Comics',
        '',
        '2026-10-26T23:10:15+00:00',
        [entry],
        state='ready',
    )

    def render(action) -> str:
        buf = StringIO()
        presenter = TerminalPresenter(Console(file=buf, width=width, color_system=None))
        action(presenter)
        rendered = buf.getvalue()
        assert '（UTC）' not in rendered
        assert '+00:00' not in rendered
        assert all(cell_len(line) <= width for line in rendered.splitlines())
        return rendered

    jobs_text = render(lambda p: p.download_jobs([job]))
    if width >= 100:
        assert '更新时间' in jobs_text
        assert '2026-10-27 06:34' in jobs_text
        assert '2026-10-26 22:34' not in jobs_text

    detail_text = render(lambda p: p.download_job(job))
    assert '创建时间：2026-10-27 01:05:09' in detail_text
    assert '更新时间：2026-10-27 06:34:56' in detail_text

    batch_text = render(lambda p: p.archive_batch(batch))
    assert '2026-10-2707:10:15' in ''.join(batch_text.replace('│', '').split())

    batches_text = render(lambda p: p.archive_batches([batch]))
    assert '2026-10-27' in batches_text and '07:10:15' in batches_text
    assert '23:10:15' not in batches_text
    if width >= 80:
        assert '2026-10-27 07:10:15' in batches_text


def test_external_text_is_rendered_literally():
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.name = '[red]漫画[/red]'
    comic.author = '作者[/]'
    presenter.search_results('[bold]关键词[/bold]', [comic], {}, 0.1)
    presenter.output_path('D:/[red]漫画[/red]')
    presenter.error('网络[/]错误')
    rendered = output.getvalue()
    assert '[red]漫画[/red]' in rendered
    assert '[bold]关键词[/bold]' in rendered
    assert '作者[/]' in rendered
    assert 'D:/[red]漫画[/red]' in rendered
    assert '网络[/]错误' in rendered


def test_narrow_search_keeps_selection_readable_and_details_expose_url():
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=40, color_system=None))
    comic = Comic()
    comic.name = '漫画名'
    comic.author = '作者名'
    comic.source = 'test'
    comic.url = 'https://example.test/comic'
    presenter.search_results('漫画', [comic], {'test': '测试源'}, 0.1)
    rendered = output.getvalue()
    assert '漫画名' in rendered
    assert '测试源' in rendered
    assert '窄屏模式' in rendered
    assert comic.url not in rendered
    presenter.comic_info(comic)
    assert comic.url in output.getvalue()
    assert comic.author in output.getvalue()


@pytest.mark.parametrize('width, expected_columns', [(40, 2), (80, 4), (120, 6)])
def test_chapter_table_adapts_to_terminal_width(width, expected_columns):
    output = StringIO()
    presenter = TerminalPresenter(Console(file=output, width=width, color_system=None))
    book = ComicBook()
    book.name = '[正篇]'
    book.vols = [ComicVolume(f'第{i}话', 'url') for i in range(1, 8)]
    table = presenter.chapter_table(0, book)
    presenter.print(table)
    assert len(table.columns) == expected_columns
    rendered = output.getvalue()
    assert '7 话' in rendered
    assert '[正篇]' in rendered
    for i in range(1, 8):
        assert f'第{i}话' in rendered


def presenter_with_output() -> tuple[TerminalPresenter, StringIO]:
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None, width=120)
    return TerminalPresenter(console), output


# ---------------------------------------------------------------------------
# 搜索结果
# ---------------------------------------------------------------------------
def test_search_results_render_table_with_source_author_name_and_url():
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.source = 'morui'
    comic.author = '作者'
    comic.name = '漫画名'
    comic.url = 'https://example.test/comic'

    presenter.search_results(
        '猎人',
        [comic],
        {'morui': '摩锐漫画'},
        1.25,
    )

    rendered = output.getvalue()
    assert '搜索结果' in rendered
    assert '猎人' in rendered
    assert '1.2s' in rendered
    assert '摩锐漫画' in rendered
    assert '作者' in rendered
    assert '漫画名' in rendered
    assert 'https://example.test/comic' in rendered


def test_search_results_render_empty_message():
    presenter, output = presenter_with_output()

    presenter.search_results('不存在', [], {}, 0.1)

    assert '未找到与 "不存在" 相关的结果。' in output.getvalue()


def test_search_results_footer_resolves_markup_not_literal():
    """Footer 是富文本标记字符串，必须被渲染为样式而不是字面 [cyan] 文本。"""
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.source = 'morui'
    comic.name = '漫画名'
    comic.url = 'https://example.test/comic'

    presenter.search_results('猎人', [comic] * 3, {'morui': '摩锐漫画'}, 83.4)

    rendered = output.getvalue()
    assert '[cyan]' not in rendered
    assert '3' in rendered
    assert '条结果' in rendered
    assert '83.4s' in rendered


def test_search_results_render_placeholder_for_missing_fields():
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.source = 'morui'
    comic.url = 'https://example.test/comic'

    presenter.search_results('猎人', [comic], {'morui': '摩锐漫画'}, 0.2)

    rendered = output.getvalue()
    assert '[未提供]' in rendered


# ---------------------------------------------------------------------------
# 动漫详情
# ---------------------------------------------------------------------------
def test_comic_info_renders_metadata_and_chapter_table():
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.name = '漫画名'
    comic.metadata = [{'k': '作者', 'v': '作者名'}]
    book = ComicBook()
    book.name = '正篇'
    book.vols = [
        ComicVolume('第1话', 'https://example.test/1'),
        ComicVolume('第2话', 'https://example.test/2'),
    ]
    comic.books = [book]

    presenter.comic_info(comic)

    rendered = output.getvalue()
    assert '漫画名' in rendered
    assert '作者名' in rendered
    assert '正篇' in rendered
    assert '第1话' in rendered
    assert '第2话' in rendered


def test_comic_info_renders_author_and_source_when_present():
    presenter, output = presenter_with_output()
    comic = Comic()
    comic.name = '漫画名'
    comic.author = '作者名'
    comic.source = 'morui'
    comic.books = []

    presenter.comic_info(comic)

    rendered = output.getvalue()
    assert '漫画名' in rendered
    assert '作者名' in rendered
    assert 'morui' in rendered


# ---------------------------------------------------------------------------
# 下载汇总
# ---------------------------------------------------------------------------
def test_download_summary_renders_success_counts_for_clean_run():
    presenter, output = presenter_with_output()
    summary = DownloadSummary()
    summary.add(
        VolumeDownloadResult(name='第1话', url='https://example.test/1', status='downloaded')
    )
    summary.add(VolumeDownloadResult(name='第2话', url='https://example.test/2', status='skipped'))

    presenter.download_summary(summary)

    rendered = output.getvalue()
    assert '下载完成' in rendered
    assert '成功 1' in rendered
    assert '跳过 1' in rendered
    assert '失败 0' in rendered


def test_download_summary_renders_detail_table_with_badges_when_failures_exist():
    presenter, output = presenter_with_output()
    summary = DownloadSummary()
    summary.add(
        VolumeDownloadResult(
            name='第1话',
            url='https://example.test/1',
            status='downloaded',
            image_count=10,
            downloaded_count=10,
        )
    )
    summary.add(
        VolumeDownloadResult(
            name='第2话',
            url='https://example.test/2',
            status='skipped',
            archive_path='C:/downloads/第2话.zip',
        )
    )
    summary.add(
        VolumeDownloadResult(
            name='第3话',
            url='https://example.test/3',
            status='failed',
            image_count=8,
            downloaded_count=0,
            message='未解析到任何图片',
        )
    )
    summary.add(
        VolumeDownloadResult(
            name='第4话',
            url='https://example.test/4',
            status='partial',
            image_count=5,
            downloaded_count=3,
            failed_images=[ImageDownloadFailure(index=4, url='u', file_path='p', error='超时')],
        )
    )

    presenter.download_summary(summary)

    rendered = output.getvalue()
    assert '下载汇总' in rendered
    assert '失败 1' in rendered
    assert '部分 1' in rendered
    # 详情表头
    assert '状态' in rendered
    assert '图片' in rendered
    # 卷名都出现
    assert '第1话' in rendered
    assert '第2话' in rendered
    assert '第3话' in rendered
    assert '第4话' in rendered
    # 状态徽标文本
    assert '已下载' in rendered
    assert '已跳过' in rendered
    assert '失败' in rendered
    assert '部分失败' in rendered
    # 图片计数
    assert '10/10' in rendered
    assert '3/5' in rendered
    # 失败图片展开
    assert '超时' in rendered


def test_download_summary_renders_warn_for_empty_run():
    presenter, output = presenter_with_output()
    summary = DownloadSummary()

    presenter.download_summary(summary)

    assert '没有下载任何章节' in output.getvalue()


# ---------------------------------------------------------------------------
# 提示符
# ---------------------------------------------------------------------------
def test_prompt_includes_current_source_when_selected():
    presenter, _ = presenter_with_output()

    assert presenter.prompt(None) == '动漫下载器> '
    assert presenter.prompt('morui') == '动漫下载器[morui]> '


# ---------------------------------------------------------------------------
# 欢迎与退出
# ---------------------------------------------------------------------------
def test_welcome_renders_title_commands_and_sources():
    presenter, output = presenter_with_output()

    presenter.welcome(['摩锐漫画', '读漫屋'])

    rendered = output.getvalue()
    assert '动漫下载器' in rendered
    assert '命令速查' in rendered
    assert 's' in rendered and 'i' in rendered and 'd' in rendered
    assert 'v' in rendered and 'source' in rendered and 'q' in rendered
    assert '已启用 2 个动漫源' in rendered
    assert 'sources' in rendered


def test_welcome_renders_without_sources():
    presenter, output = presenter_with_output()

    presenter.welcome()

    rendered = output.getvalue()
    assert '动漫下载器' in rendered
    assert '命令速查' in rendered


def test_farewell_renders_message():
    presenter, output = presenter_with_output()

    presenter.farewell()

    rendered = output.getvalue()
    assert '再会' in rendered
    assert '动漫下载器' in rendered


# ---------------------------------------------------------------------------
# 语义化提示
# ---------------------------------------------------------------------------
def test_semantic_methods_render_with_markers():
    presenter, output = presenter_with_output()

    presenter.info('普通信息')
    presenter.success('成功信息')
    presenter.warn('警告信息')
    presenter.error('错误信息')

    rendered = output.getvalue()
    assert '成功 成功信息' in rendered
    assert '注意 警告信息' in rendered
    assert '错误 错误信息' in rendered
    assert '普通信息' in rendered


def test_source_catalog_renders_capabilities_and_current_source():
    presenter, output = presenter_with_output()

    presenter.source_catalog(
        [
            SourceView(1, 'morui', '摩锐漫画', 'seleniumbase', True, True, selected=True),
            SourceView(
                2,
                'dumanwu',
                '读漫屋',
                'requests',
                False,
                True,
                supports_info=False,
                verification_status='healthy',
                last_verified_at='2026-08-08T00:00:00+08:00',
            ),
        ]
    )

    rendered = output.getvalue()
    assert '动漫源 · 2 个已启用' in rendered
    assert '摩锐漫画' in rendered
    assert '读漫屋' in rendered
    assert 'morui' in rendered
    assert 'SeleniumBase' in rendered
    assert 'HTTP' in rendered
    assert '浏览器' in rendered
    assert '详情' in rendered
    assert '未检查' in rendered
    assert '不支持' in rendered
    assert '正常' in rendered
    assert '2026-08-08' in rendered
    assert '>' in rendered
    assert max(len(line) for line in rendered.splitlines()) <= 112


def test_source_catalog_hides_code_column_on_narrow_terminal():
    output = StringIO()
    presenter = TerminalPresenter(
        Console(file=output, force_terminal=False, color_system=None, width=72)
    )

    presenter.source_catalog([SourceView(1, 'morui', '摩锐漫画', 'cloakbrowser', True, True)])

    rendered = output.getvalue()
    assert 'morui' not in rendered
    assert 'CloakBrowser' in rendered


def test_source_catalog_renders_empty_configuration_state():
    presenter, output = presenter_with_output()

    presenter.source_catalog([])

    rendered = output.getvalue()
    assert '没有启用的动漫源' in rendered
    assert 'sources.<名称>.enabled' in rendered


def test_source_feedback_uses_gbk_safe_characters():
    presenter, output = presenter_with_output()

    presenter.source_selected('摩锐漫画', 'morui')
    presenter.source_unchanged('摩锐漫画')

    output.getvalue().encode('gbk')


def test_source_not_found_escapes_user_markup():
    presenter, output = presenter_with_output()

    presenter.source_not_found('[red]unknown[/]', 7)

    rendered = output.getvalue()
    assert '[red]unknown[/]' in rendered
    assert '1 到 7' in rendered


def test_retry_tasks_render_pending_downloads_and_commands():
    presenter, output = presenter_with_output()

    presenter.retry_tasks(
        [
            RetryTaskView(
                index=1,
                task_id='abc123def456',
                source_name='摩锐漫画',
                volume_name='第 12 话',
                status='partial',
                attempts=2,
                updated_at='2026-08-08T10:00:00+00:00',
                message='1 张图片失败',
            )
        ]
    )

    rendered = output.getvalue()
    assert '下载恢复 · 1 个待处理' in rendered
    assert '摩锐漫画' in rendered
    assert '第 12 话' in rendered
    assert '部分失败' in rendered
    assert 'abc123def456' in rendered
    assert 'retry all' in rendered


def test_retry_tasks_render_empty_state():
    presenter, output = presenter_with_output()

    presenter.retry_tasks([])

    rendered = output.getvalue()
    assert '没有待恢复的下载任务' in rendered
    assert '自动记录' in rendered


def test_output_path_renders_path_in_panel():
    presenter, output = presenter_with_output()

    presenter.output_path('C:/downloads/comics')

    assert 'C:/downloads/comics' in output.getvalue()


# ---------------------------------------------------------------------------
# help 命令速查
# ---------------------------------------------------------------------------
def test_help_renders_command_cheatsheet_panel():
    presenter, output = presenter_with_output()

    presenter.help()

    rendered = output.getvalue()
    assert '命令速查' in rendered
    assert 's' in rendered and 'i' in rendered and 'd' in rendered
    assert 'v' in rendered and 'source' in rendered and 'q' in rendered


# ---------------------------------------------------------------------------
# 搜索结果源状态汇总
# ---------------------------------------------------------------------------
def _comic(source: str = 'morui', name: str = '漫画名') -> Comic:
    comic = Comic()
    comic.source = source
    comic.name = name
    comic.url = 'https://example.test/comic'
    return comic


def test_search_results_renders_source_stats_when_provided():
    presenter, output = presenter_with_output()

    presenter.search_results(
        '猎人',
        [_comic()],
        {'morui': '摩锐漫画'},
        2.5,
        source_stats=[
            SourceStat(display_name='摩锐漫画', ok=True, duration=1.2),
            SourceStat(display_name='读漫屋', ok=False, duration=0.5, error='timeout'),
        ],
    )

    rendered = output.getvalue()
    assert '源状态:' in rendered
    stats_section = rendered.split('源状态:', 1)[1].splitlines()
    stats_lines = [line for line in stats_section if line.strip()]
    assert len(stats_lines) == 2
    assert '成功 摩锐漫画 (1.2s)' in stats_lines[0]
    assert '失败 读漫屋 (timeout)' in stats_lines[1]


def test_search_results_omits_source_stats_line_when_not_provided():
    presenter, output = presenter_with_output()

    presenter.search_results('猎人', [_comic()], {'morui': '摩锐漫画'}, 1.0)

    assert '源状态' not in output.getvalue()


def test_search_results_renders_source_stats_for_empty_results():
    """无搜索结果时也应展示各源执行状态，便于排查失败的源。"""
    presenter, output = presenter_with_output()

    presenter.search_results(
        '不存在',
        [],
        {},
        0.1,
        source_stats=[SourceStat(display_name='摩锐漫画', ok=True, duration=0.1)],
    )

    rendered = output.getvalue()
    assert '未找到' in rendered
    assert '源状态' in rendered
    assert '摩锐漫画' in rendered


def test_search_waiting_lists_pending_sources_and_folds_long_lists():
    short = TerminalPresenter.search_waiting(5, 7, 6.4, ['摩锐漫画', '图库漫画'])
    assert short.plain == '搜索 5/7 · 已用 6.4s · 等待: 摩锐漫画, 图库漫画'

    folded = TerminalPresenter.search_waiting(
        1, 6, 1.2, ['读漫屋', '看漫画', '摩锐漫画', '图库漫画', '31漫画']
    )
    assert folded.plain == '搜索 1/6 · 已用 1.2s · 等待: 读漫屋, 看漫画, 摩锐漫画 等 5 个源'


# ---------------------------------------------------------------------------
# 章节表自适应列数
# ---------------------------------------------------------------------------
def test_chapter_table_columns_adapt_to_console_width():
    """窄终端应收敛到更少列数，宽终端可展开更多列；卷名始终可见。"""
    narrow = Console(width=64, force_terminal=False, color_system=None)
    wide = Console(width=200, force_terminal=False, color_system=None)
    book = ComicBook()
    book.name = '正篇'
    book.vols = [ComicVolume(f'第{i}话', f'https://example.test/{i}') for i in range(1, 7)]

    narrow_table = TerminalPresenter(narrow).chapter_table(0, book)
    wide_table = TerminalPresenter(wide).chapter_table(0, book)

    # 宽终端列数应不少于窄终端
    assert len(wide_table.columns) >= len(narrow_table.columns)
    # 至少 2 列（序号+名称对），且宽终端应在窄终端之上
    assert len(narrow_table.columns) >= 2
    assert len(wide_table.columns) > len(narrow_table.columns)
