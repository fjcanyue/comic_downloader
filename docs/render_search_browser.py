"""Export the actual keyboard browser screen using synthetic data, without network access."""

from __future__ import annotations

import asyncio
import sys
from io import StringIO
from pathlib import Path

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console
from rich.style import Style
from rich.text import Text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from downloader.models import Comic, ComicBook, ComicVolume
from downloader.search_browser.loader import PreviewWorker
from downloader.search_browser.state import BrowserState, Detail, SearchItem
from downloader.search_browser.view import WIDE_COLUMNS, SearchBrowser


class ScreenOutput(DummyOutput):
    def __init__(self, width: int):
        self.width = width

    def get_size(self):
        return Size(rows=30, columns=self.width)


def screen_suffix(width, confirmation, chapter, chapter_range, catalog_find):
    if catalog_find:
        return f'find-{width}' + ('-jump' if catalog_find == 'jump' else '')
    if chapter_range:
        return f'range-{width}' + ('-confirm' if confirmation else '')
    if chapter:
        return 'chapter-confirm' if confirmation else 'chapter'
    return 'confirm' if confirmation else ('wide' if width >= WIDE_COLUMNS else 'narrow')


async def render(  # noqa: PLR0912, PLR0913, PLR0915 - render and export one complete demo screen
    width: int,
    *,
    confirmation: bool = False,
    chapter: bool = False,
    chapter_range: bool = False,
    catalog_find: str = '',
    folded: bool = False,
    multi: bool = False,
) -> None:
    items = tuple(
        SearchItem(i, 'demo', f'https://example.test/comic/{i}', name, '演示作者')
        for i, name in enumerate(['星海旅人', '星海旅人 · 特别篇', '星海纪事', '银河漫游'])
    )
    state = BrowserState(items, '星海 · 演示数据', 1, source_names={'demo': '演示漫画源'})
    comic = Comic()
    comic.name = items[0].name
    comic.author = '演示作者'
    comic.metadata = [
        {'k': '简介', 'v': '少年在星际旅行中寻找失落的故乡，与伙伴一起探索未知世界。'}
    ]
    book = ComicBook()
    book.name = '正篇'
    book.vols = [
        ComicVolume(f'第 {i + 1} 话 · 新的旅程', f'https://example.test/v/{i}') for i in range(50)
    ]
    comic.books = [book]
    if folded or multi:
        for group, (title, count) in enumerate(
            [('番外 · 故乡来信', 8), ('特别篇', 3), ('待更新卷', 0)], 2
        ):
            extra = ComicBook()
            extra.name = title
            extra.vols = [
                ComicVolume(f'第 {i} 话 · 故乡的线索', f'https://example.test/{group}/{i}')
                for i in range(1, count + 1)
            ]
            comic.books.append(extra)
    if catalog_find:
        book.vols[39].name = '第 40 话 · 故乡的线索'
        book.vols[44].name = '第 45 话 · 重返故乡'
    detail = Detail.from_comic(items[0], comic)
    state.remember(items[0], detail)
    worker = PreviewWorker(lambda item, stop: comic)
    with create_pipe_input() as pipe:
        browser = SearchBrowser(
            state, worker, 'D:/Comics', False, input=pipe, output=ScreenOutput(width)
        )
        task = asyncio.create_task(browser.app.run_async(pre_run=browser.start))
        try:
            await asyncio.sleep(0.15)
            if multi:
                browser._focus('details')
                pipe.send_text('g1 2\r g1 5\rxg1 8\rxzg2 2\rx')
                await asyncio.sleep(0.2)
            if folded:
                browser._focus('details')
                pipe.send_text('z')
                await asyncio.sleep(0.15)
                if confirmation:
                    row = next(row for row, target in detail.targets.items() if target == (1, None))
                    detail.row = browser.detail_control.source_rows.index(row)
                else:
                    pipe.send_text('g2 5\r')
                    await asyncio.sleep(0.15)
                browser.app.invalidate()
                await asyncio.sleep(0.15)
            if catalog_find:
                browser._focus('details')
                pipe.send_text('f故乡\r')
                await asyncio.sleep(0.15)
                if catalog_find == 'jump':
                    pipe.send_text('g1 45')
                    await asyncio.sleep(0.15)
            if chapter:
                browser._focus('details')
                browser.detail_control.wrapped()
                selected = next(row for row, target in detail.targets.items() if target == (1, 5))
                detail.row = browser.detail_control.source_rows.index(selected)
                if chapter_range:
                    detail.range_start = (1, 2)
                browser.app.invalidate()
                await asyncio.sleep(0.15)
            if confirmation:
                pipe.send_text('b' if multi else 'v' if chapter or folded else 'd')
                await asyncio.sleep(0.15)
            screen = browser.app.renderer.last_rendered_screen
            if screen is None:
                raise RuntimeError('No rendered browser screen')
            text = Text()
            for y in range(30):
                for x in range(width):
                    cell = screen.data_buffer[y][x]
                    if cell.char == '':
                        continue
                    attrs = browser.app._merged_style.get_attrs_for_style_str(cell.style)
                    text.append(
                        cell.char,
                        Style(
                            color=f'#{attrs.color}' if attrs.color else None,
                            bgcolor=f'#{attrs.bgcolor}' if attrs.bgcolor else None,
                            bold=attrs.bold,
                            italic=attrs.italic,
                            reverse=attrs.reverse,
                        ),
                    )
                text.append('\n')
            console = Console(
                file=StringIO(),
                width=width,
                record=True,
                force_terminal=True,
                color_system='truecolor',
                _environ={},
            )
            console.print(text, end='', soft_wrap=True)
            if multi:
                print(text.plain)
                return
            suffix = screen_suffix(width, confirmation, chapter, chapter_range, catalog_find)
            if folded:
                suffix = f'fold-{width}' + ('-confirm' if confirmation else '')
            svg = console.export_svg(title='漫画下载器 · 键盘浏览 · 演示数据')
            Path(__file__).with_name(f'search-browser-{suffix}.svg').write_text(
                '\n'.join(line.rstrip() for line in svg.splitlines()) + '\n', encoding='utf-8'
            )
        finally:
            browser._finish()
            await task
            browser.close()


async def main() -> None:
    if '--multi' in sys.argv:
        for width in (48, 80, 120):
            await render(width, multi=True)
        await render(48, multi=True, confirmation=True)
        return
    if '--fold' in sys.argv:
        for width in (48, 80, 120):
            await render(width, folded=True)
        await render(80, folded=True, confirmation=True)
        return
    if '--find' in sys.argv:
        for width in (48, 80, 120):
            await render(width, catalog_find='find')
        await render(48, catalog_find='jump')
        return
    await render(120)
    await render(80)
    await render(80, confirmation=True)
    await render(120, chapter=True)
    await render(120, chapter=True, confirmation=True)
    await render(120, chapter=True, chapter_range=True)
    await render(80, chapter=True, chapter_range=True)
    await render(48, chapter=True, chapter_range=True)
    await render(80, chapter=True, chapter_range=True, confirmation=True)


if __name__ == '__main__':
    asyncio.run(main())
