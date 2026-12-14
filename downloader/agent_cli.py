"""Non-interactive commands used by the portable comic-library agent skill."""

from __future__ import annotations

import argparse
import json
import math
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from loguru import logger

from downloader.download.archive import archive_candidates
from downloader.download.integrity import validate_comic_archive
from downloader.download.job_store import JobStore
from downloader.download.jobs import JobVolume
from downloader.models import Comic, ComicBook, ComicVolume, filter_dir_name
from downloader.runtime_config import RuntimeConfig
from downloader.shell import Shell
from downloader.sources import validate_runtime_config_sources

# JobStore scopes locks to a library. Its chapter-task index is shared by all the titles in it.
AGENT_DOWNLOAD_LOCK = uuid5(NAMESPACE_URL, 'comic_downloader/agent/download').hex


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError('必须为大于 0 的数字') from None
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('必须为大于 0 的数字')
    return number


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog='comic_downloader agent', description='漫画搜索与下载 JSON 接口'
    )
    cli.add_argument('--config', help='下载器运行配置文件')
    cli.add_argument(
        '--search-timeout',
        type=positive_float,
        help='HTTP 源单源搜索超时（秒）',
    )
    cli.add_argument(
        '--search-driver-timeout',
        type=positive_float,
        help='浏览器源单源搜索超时（秒）',
    )
    commands = cli.add_subparsers(dest='command', required=True)
    search_cmd = commands.add_parser('search', help='跨源搜索')
    search_cmd.add_argument('keyword')
    search_cmd.add_argument(
        '--search-timeout',
        type=positive_float,
        default=argparse.SUPPRESS,
        help='HTTP 源单源搜索超时（秒）',
    )
    search_cmd.add_argument(
        '--search-driver-timeout',
        type=positive_float,
        default=argparse.SUPPRESS,
        help='浏览器源单源搜索超时（秒）',
    )
    commands.add_parser('local', help='读取本地作品目录与已有任务来源').add_argument(
        'directory', type=Path
    )
    info = commands.add_parser('catalog', help='读取作品与分组的章节目录')
    info.add_argument('url')
    info.add_argument('--edges', type=int, help='每个分组只列开头和末尾各 N 条')
    download = commands.add_parser('download', help='按目录中的章节 URL 下载')
    download.add_argument('url')
    download.add_argument('--root', type=Path, required=True, help='漫画库根目录')
    download.add_argument('--group', required=True)
    download.add_argument('--chapter', action='append', required=True, help='可重复传入')
    updates = commands.add_parser('updates', help='从本地已有的最新章节向后追更')
    updates.add_argument('directory', type=Path, help='已有作品目录')
    updates.add_argument('url')
    updates.add_argument('--group', required=True)
    updates.add_argument(
        '--newest', required=True, choices=['first', 'last'], help='最新一话位于目录哪端'
    )
    updates.add_argument('--apply', action='store_true', help='自动下载发现的新话')
    return cli


def local_series(directory: Path) -> dict:
    if not directory.is_dir():
        raise ValueError(f'找不到作品目录：{directory}')
    store = JobStore(str(directory.parent))
    urls = set()
    warnings = []
    for records in (store, store.archive_view()):
        jobs, errors = records.list_jobs()
        warnings.extend(errors)
        for job in jobs:
            if job.comic_url and directory == directory.parent / filter_dir_name(job.comic_name):
                urls.add(job.comic_url)
    return {
        'directory': str(directory),
        'groups': sorted(path.name for path in directory.iterdir() if path.is_dir()),
        'source_urls': sorted(urls),
        'warnings': warnings,
    }


def chapter(volume: ComicVolume) -> dict:
    return {'name': volume.name, 'url': volume.url}


def catalog(comic: Comic, edges: int | None) -> dict:
    if edges is not None and edges < 1:
        raise ValueError('--edges 必须为正整数。')
    groups = []
    for book in comic.books:
        volumes = book.vols
        if edges and len(volumes) > edges * 2:
            volumes = volumes[:edges] + volumes[-edges:]
        groups.append(
            {
                'name': book.name or '默认章节',
                'total': len(book.vols),
                'chapters': [chapter(v) for v in volumes],
            }
        )
    return {
        'name': comic.name,
        'author': comic.author,
        'url': comic.url,
        'metadata': comic.metadata,
        'warnings': comic.parse_warnings,
        'groups': groups,
    }


def select_group(comic: Comic, name: str) -> ComicBook:
    # Distinct source labels can map to the same local directory or ZIP.
    component = Path(filter_dir_name(name))
    matches = [b for b in comic.books if Path(filter_dir_name(b.name or '默认章节')) == component]
    if len(matches) != 1 or (matches[0].name or '默认章节') != name:
        raise ValueError('分组缺失或目录名冲突，请重新查看 catalog。')
    book = matches[0]
    names = {Path(filter_dir_name(v.name)) for v in book.vols}
    if not book.vols or len(names) != len(book.vols):
        raise ValueError('分组为空或存在同名章节，无法唯一定位本地 ZIP。')
    return book


def newer_chapters(
    directory: Path, book: ComicBook, newest: str
) -> tuple[ComicVolume, list[ComicVolume]]:
    """Stop at the newest valid local archive, leaving historical gaps alone."""
    ordered = reversed(book.vols) if newest == 'last' else iter(book.vols)
    newer = []
    for volume in ordered:
        archives = [p for p in archive_candidates(directory, volume.name) if p.is_file()]
        if any(validate_comic_archive(path).ok for path in archives):
            return volume, list(reversed(newer))
        if archives:
            raise ValueError(f'本地章节 ZIP 校验失败，请先核对：{archives[0]}')
        newer.append(volume)
    raise ValueError('本地没有与该分组匹配的有效章节 ZIP，无法判断从哪一话追更。')


def search(shell: Shell, keyword: str) -> dict:
    shell.do_s(keyword, show_results=False)
    return {
        'ok': shell.last_command_ok,
        'results': [
            {'name': c.name, 'author': c.author, 'source': c.source, 'url': c.url}
            for c in shell.context.searched_results
        ],
        'sources': [
            {'source': o.source_name, 'status': o.state, 'error': o.error_message}
            for o in shell.search_outcomes
        ],
    }


def download_chapters(shell: Shell, comic: Comic, group: str, selected: list[ComicVolume]) -> dict:
    summary = shell._start_job(comic, [JobVolume(group, v.name, v.url) for v in selected])
    if summary is None:
        raise ValueError('下载任务未能执行，请查看错误输出。')
    return {
        'ok': summary.ok,
        'job_id': shell.last_download_job_id,
        'results': [
            {
                'name': r.name,
                'url': r.url,
                'status': r.status,
                'archive': r.archive_path,
                'message': r.message,
            }
            for r in summary.volume_results
        ],
    }


def process(shell: Shell, args: argparse.Namespace, root: Path) -> dict:
    if args.command == 'search':
        return search(shell, args.keyword)
    if not args.url.startswith(('https://', 'http://')):
        raise ValueError('请提供受支持来源的完整作品 URL。')
    shell.do_i(args.url, show_details=False)
    comic = shell.context.comic
    if comic is None or not comic.name:
        raise ValueError('未能读取作品详情，请检查漫画源和 URL。')
    if args.command == 'catalog':
        return catalog(comic, args.edges)
    book = select_group(comic, args.group)
    directory = root / filter_dir_name(comic.name)
    if args.command == 'updates' and directory != args.directory.resolve():
        raise ValueError('本地目录名与远端作品名不匹配，请核对作品和版本。')
    writing = args.command == 'download' or args.apply
    with shell.job_store.lock(AGENT_DOWNLOAD_LOCK) if writing else nullcontext():
        if args.command == 'updates':
            local = local_series(directory)
            if local['source_urls'] and args.url not in local['source_urls']:
                raise ValueError('作品目录的下载记录指向其他来源，请核对来源 URL。')
            anchor, selected = newer_chapters(
                directory / filter_dir_name(args.group), book, args.newest
            )
            result = {
                'anchor': chapter(anchor),
                'new_chapters': [chapter(v) for v in selected],
                'warnings': comic.parse_warnings + local['warnings'],
            }
            if not args.apply or not selected:
                return result
        else:
            by_url = {v.url: v for v in book.vols}
            urls = list(dict.fromkeys(args.chapter))
            if any(url not in by_url for url in urls):
                raise ValueError('章节已变化或不属于该分组，请重新读取 catalog。')
            selected = [by_url[url] for url in urls]
            result = {'warnings': comic.parse_warnings}
        return {**result, **download_chapters(shell, comic, args.group, selected)}


def run(args: argparse.Namespace) -> dict:
    if args.command == 'local':
        return local_series(args.directory.resolve())
    if args.command == 'updates':
        if not args.directory.is_dir():
            raise ValueError(f'找不到作品目录：{args.directory}')
        root = args.directory.resolve().parent
    else:
        root = getattr(args, 'root', Path.cwd()).resolve()
    config = RuntimeConfig.load(args.config) if args.config else None
    if config:
        validate_runtime_config_sources(config)
    search_timeout = getattr(args, 'search_timeout', None)
    search_driver_timeout = getattr(args, 'search_driver_timeout', None)
    if search_timeout is not None or search_driver_timeout is not None:
        config = (config or RuntimeConfig()).with_search_overrides(
            timeout_seconds=search_timeout,
            driver_timeout_seconds=search_driver_timeout,
        )
    shell = Shell(str(root), runtime_config=config)
    shell.plain = True
    shell.paginate_output = False
    try:
        return process(shell, args, root)
    except Exception as exc:
        return {'ok': False, 'error': str(exc), 'job_id': shell.last_download_job_id}
    finally:
        shell.context.destroy()


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    logger.remove()
    logger.add(sys.stderr, level='WARNING')
    try:
        with redirect_stdout(sys.stderr):
            result = {'ok': True, **run(args)}
    except KeyboardInterrupt:
        print(json.dumps({'ok': False, 'error': 'interrupted'}))
        return 130
    except Exception as exc:
        result = {'ok': False, 'error': str(exc)}
    print(json.dumps(result, ensure_ascii=(sys.stdout.encoding or '').lower() != 'utf-8'))
    return 0 if result['ok'] else 1
