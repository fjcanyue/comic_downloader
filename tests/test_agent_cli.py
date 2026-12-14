from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import main
import pytest

from downloader.comic import ComicSource
from downloader.download.job_store import JobStore
from downloader.models import Comic, ComicBook, ComicVolume
from downloader.shell import Shell
from downloader.sources.profiles import SourceBinding, SourceProfile

BASE = 'https://comics.test'
JPEG = b'\xff\xd8\xff\xe0' + bytes(12) + b'\xff\xd9'


class FixtureSource(ComicSource):
    def search(self, keyword):
        return [self.info(BASE + '/batman')] if keyword == '蝙蝠侠' else []

    def info(self, url):
        batman = url.endswith('/batman')
        comic = Comic()
        comic.name = '蝙蝠侠 新52' if batman else '王者天下'
        comic.url = url
        group = ComicBook()
        group.name = '单行本' if batman else '连载'
        numbers = range(1, 7) if batman else range(6, 0, -1)
        for number in numbers:
            name = f'第{number}卷' if batman else f'{number}话'
            group.vols.append(ComicVolume(name, f'{url}/{number}'))
        comic.books = [group]
        return comic

    def __parse_imgs__(self, url):
        return [url + '/page.jpg']

    def _download_image(self, context, index, img_url_part):
        (Path(context.path) / f'{index + 1:04d}.jpg').write_bytes(JPEG)


@pytest.fixture
def invoke(monkeypatch, capsys):
    binding = SourceBinding(
        'fixture',
        FixtureSource,
        SourceProfile(
            'fixture',
            'FixtureSource',
            enabled=True,
            deprecated=False,
            base_url=BASE,
        ),
    )
    monkeypatch.setattr(Shell, '_discover_source_bindings', lambda *a, **kw: {'fixture': binding})

    def call(*args, expected=0):
        monkeypatch.setattr(sys, 'argv', ['comic_downloader', 'agent', *map(str, args)])
        code = main.main()
        out, err = capsys.readouterr()
        assert code == expected, (out, err)
        return json.loads(out)

    return call


def test_select_last_three_volumes_with_stable_urls(invoke, tmp_path):
    url = invoke('search', '蝙蝠侠')['results'][0]['url']
    group = invoke('catalog', url, '--edges', 2)['groups'][0]
    assert group['total'] == 6
    assert [c['name'] for c in group['chapters']] == ['第1卷', '第2卷', '第5卷', '第6卷']
    chapters = invoke('catalog', url)['groups'][0]['chapters']
    args = ['download', url, '--root', tmp_path, '--group', group['name']]
    for c in chapters[-3:]:
        args.extend(['--chapter', c['url']])
    result = invoke(*args)
    assert result['ok']
    assert [r['name'] for r in result['results']] == ['第4卷', '第5卷', '第6卷']
    assert len(list(tmp_path.rglob('*.zip'))) == 3
    assert all(r['status'] == 'skipped' for r in invoke(*args)['results'])
    assert not invoke(*args, '--chapter', url + '/missing', expected=1)['ok']


def test_preview_apply_then_recheck_descending_series(invoke, tmp_path):
    directory = tmp_path / '王者天下'
    group = directory / '连载'
    group.mkdir(parents=True)
    with zipfile.ZipFile(group / '004话.zip', 'w') as archive:
        archive.writestr('0001.jpg', JPEG)
    assert invoke('local', directory)['source_urls'] == []
    url = BASE + '/kingdom'
    args = ['updates', directory, url, '--group', '连载', '--newest', 'first']
    preview = invoke(*args)
    assert preview['anchor']['name'] == '4话'
    assert [c['name'] for c in preview['new_chapters']] == ['5话', '6话']
    assert not (tmp_path / '.comic_downloader').exists()
    result = invoke(*args, '--apply')
    assert [r['status'] for r in result['results']] == ['downloaded', 'downloaded']
    assert sorted(p.name for p in group.glob('*.zip')) == ['004话.zip', '5话.zip', '6话.zip']
    assert invoke('local', directory)['source_urls'] == [url]
    JobStore(str(tmp_path)).archive(result['job_id'])
    assert invoke('local', directory)['source_urls'] == [url]
    assert invoke(*args, '--apply')['new_chapters'] == []
    assert JobStore(str(tmp_path)).list_jobs()[0] == []
    other = invoke(
        'updates',
        directory,
        BASE + '/other',
        '--group',
        '连载',
        '--newest',
        'first',
        '--apply',
        expected=1,
    )
    assert '其他来源' in other['error']


def test_no_anchor_or_broken_latest_zip_never_submits_whole_series(invoke, tmp_path):
    group = tmp_path / '蝙蝠侠 新52' / '单行本'
    group.mkdir(parents=True)
    args = ['updates', group.parent, BASE + '/batman', '--group', '单行本', '--newest', 'last']
    assert '无法判断' in invoke(*args, '--apply', expected=1)['error']
    with zipfile.ZipFile(group / '第4卷.zip', 'w') as archive:
        archive.writestr('0001.jpg', JPEG)
    assert [c['name'] for c in invoke(*args)['new_chapters']] == ['第5卷', '第6卷']
    (group / '第5卷.zip').write_bytes(b'truncated')
    assert '校验失败' in invoke(*args, '--apply', expected=1)['error']
    assert JobStore(str(tmp_path)).list_jobs()[0] == []


def test_unavailable_source_and_partial_download_return_failure(invoke, monkeypatch, tmp_path):
    empty = invoke('search', '不存在的标题')
    assert empty['ok'] and empty['sources'][0]['status'] == 'empty'

    def unavailable(self, keyword):
        raise OSError('测试源暂时不可用')

    monkeypatch.setattr(FixtureSource, 'search', unavailable)
    failed = invoke('search', '蝙蝠侠', expected=1)
    assert not failed['ok'] and failed['sources'][0]['status'] == 'failed'
    monkeypatch.setattr(
        FixtureSource, '__parse_imgs__', lambda self, url: [] if url.endswith('/6') else [url]
    )
    url = BASE + '/batman'
    partial = invoke(
        'download',
        url,
        '--root',
        tmp_path,
        '--group',
        '单行本',
        '--chapter',
        url + '/5',
        '--chapter',
        url + '/6',
        expected=1,
    )
    assert [r['status'] for r in partial['results']] == ['downloaded', 'failed']
    assert [v.name for v in JobStore(str(tmp_path)).load(partial['job_id']).remaining] == ['第6卷']


def test_agent_search_accepts_timeout_options(invoke, monkeypatch):
    observed_configs = []
    original_init = Shell.__init__

    def spy_init(self, *args, **kwargs):
        observed_configs.append(kwargs.get('runtime_config'))
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(Shell, '__init__', spy_init)

    first = invoke('search', '蝙蝠侠', '--search-timeout', '8', '--search-driver-timeout', '20')
    second = invoke('--search-timeout', '6.5', 'search', '蝙蝠侠')

    assert first['ok'] is True
    assert second['ok'] is True
    assert observed_configs[0].search.timeout_seconds == 8.0
    assert observed_configs[0].search.driver_timeout_seconds == 20.0
    assert observed_configs[1].search.timeout_seconds == 6.5
    assert observed_configs[1].search.driver_timeout_seconds is None
