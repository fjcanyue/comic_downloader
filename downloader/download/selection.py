"""One-based, inclusive chapter selections shared by the shell and keyboard browser."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import NamedTuple

from downloader.download.jobs import JobVolume
from downloader.models import Comic, filter_dir_name


class Span(NamedTuple):
    group: int
    start: int
    end: int


def parse_selection(args: list[str]) -> list[Span]:
    """Validate syntax before loading a source. Never expand an unchecked range."""
    spans = []
    for arg in args:
        group, _, entries = arg.partition(':')
        if not re.fullmatch(r'[0-9]{1,9}', group) or int(group) < 1:
            raise ValueError('分组序号从 1 开始，例如 1:2,4-6 2:1。')
        for entry in entries.split(','):
            match = re.fullmatch(r'([0-9]{1,9})(?:-([0-9]{1,9}))?', entry)
            if not match:
                raise ValueError('多选格式为 分组:话号,起始-截止，例如 1:2,4-6 2:1。')
            start, end = int(match[1]), int(match[2] or match[1])
            if not 1 <= start <= end:
                raise ValueError('话序号从 1 开始，起始序号不能大于截止序号。')
            spans.append(Span(int(group), start, end))
    return spans


def _merge(spans: Iterable[Span]) -> tuple[Span, ...]:
    merged: list[Span] = []
    for span in sorted(spans):
        if merged and merged[-1].group == span.group and span.start <= merged[-1].end + 1:
            previous = merged[-1]
            merged[-1] = Span(span.group, previous.start, max(previous.end, span.end))
        else:
            merged.append(span)
    return tuple(merged)


class SelectedChapter(NamedTuple):
    group: int
    number: int
    book_name: str
    name: str
    url: str


@dataclass(frozen=True)
class ChapterSelection:
    """Freeze exactly the chosen positions, including their output names and URLs."""

    comic_name: str | None
    spans: tuple[Span, ...]
    chapters: tuple[SelectedChapter, ...]

    @classmethod
    def from_comic(cls, comic: Comic, spans: Iterable[Span]) -> ChapterSelection:
        merged = _merge(spans)
        if not merged:
            raise ValueError('还没有勾选章节，请先按 x 勾选卷、单话或范围。')
        chapters = []
        destinations = set()
        for group, start, end in merged:
            if not 1 <= group <= len(comic.books):
                raise ValueError(f'分组 {group} 不存在，请核对目录。')
            book = comic.books[group - 1]
            if not 1 <= start <= end <= len(book.vols):
                raise ValueError(f'分组 {group} 共 {len(book.vols)} 话，请核对所选范围。')
            title = book.name or '默认章节'
            directory = Path(filter_dir_name(title))
            for number in range(start, end + 1):
                volume = book.vols[number - 1]
                destination = directory / filter_dir_name(volume.name)
                if destination in destinations:
                    raise ValueError(f'第 {group} 卷第 {number} 话与其他所选章节保存路径冲突。')
                destinations.add(destination)
                chapters.append(SelectedChapter(group, number, title, volume.name, volume.url))
        return cls(comic.name, merged, tuple(chapters))

    @property
    def arguments(self) -> str:
        parts = []
        for group, spans in groupby(self.spans, key=lambda span: span.group):
            ranges = [str(a) if a == b else f'{a}-{b}' for _, a, b in spans]
            parts.append(f'{group}:{",".join(ranges)}')
        return ' '.join(parts)

    @property
    def description(self) -> str:
        return f'涉及 {len({s.group for s in self.spans})} 卷，共选 {len(self.chapters)} 话'

    def matches(self, comic: Comic) -> bool:
        try:
            return self == self.from_comic(comic, self.spans)
        except ValueError:
            return False

    def job_volumes(self) -> list[JobVolume]:
        return [JobVolume(c.book_name, c.name, c.url) for c in self.chapters]
