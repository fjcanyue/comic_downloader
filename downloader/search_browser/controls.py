from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable

from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from rich.cells import chop_cells

from downloader.search_browser.state import BrowserState, plain


class ResultsControl(UIControl):
    def __init__(self, state: BrowserState) -> None:
        self.state = state

    def is_focusable(self) -> bool:
        return True

    def create_content(self, width: int, height: int) -> UIContent:
        def line(index: int) -> StyleAndTextTuples:
            if not self.state.indices:
                return [('', '无匹配结果；按 / 修改或清空筛选。')]
            item = self.state.items[self.state.indices[index]]
            selected = index == self.state.selected
            return [
                (
                    'class:selected' if selected else '',
                    f'{">" if selected else " "} {item.index + 1:>3}  '
                    f'[{plain(item.source)}] {plain(item.name)}',
                )
            ]

        return UIContent(
            get_line=line,
            line_count=max(1, len(self.state.indices)),
            cursor_position=Point(0, self.state.selected),
            show_cursor=False,
        )


class LinesControl(UIControl):
    """Read only text: compute lines once on data change, render only visible rows."""

    def __init__(  # noqa: PLR0913 - independent rendering and reflow callbacks
        self,
        lines: Callable[[], list[str]],
        row: Callable[[], int],
        *,
        focusable=True,
        highlight: Callable[[], bool] | None = None,
        on_reflow: Callable[[int], None] | None = None,
        row_style: Callable[[int], str] | None = None,
        row_marker: Callable[[int], str] | None = None,
        visible_rows: Callable[[], tuple[int, ...] | None] | None = None,
        line_text: Callable[[int, str], str] | None = None,
        anchor: Callable[[], int | None] | None = None,
    ):
        self.lines = lines
        self.row = row
        self.focusable = focusable
        self.source_lines: list[str] | None = None
        self.width = 80
        self.wrapped_lines: list[str] = []
        self.source_rows: list[int] = []
        self.highlight = highlight
        self.on_reflow = on_reflow
        self.row_style = row_style
        self.row_marker = row_marker
        self.visible_rows = visible_rows
        self.visible_source_rows: tuple[int, ...] | None = None
        self.line_text = line_text
        self.anchor = anchor

    def is_focusable(self) -> bool:
        return self.focusable

    def wrapped(self, width: int | None = None) -> list[str]:
        source = self.lines()
        visible = self.visible_rows() if self.visible_rows else None
        width = max(2, width if width is not None else self.width)
        if (
            source is not self.source_lines
            or visible is not self.visible_source_rows
            or width != self.width
        ):
            anchor = self.anchor() if self.anchor else None
            if source is self.source_lines and self.source_rows:
                anchor = self.source_rows[min(max(0, self.row()), len(self.source_rows) - 1)]
            self.source_lines = source
            self.visible_source_rows = visible
            self.width = width
            self.wrapped_lines = []
            self.source_rows = []
            rows = visible if visible is not None else range(len(source or ['']))
            for index in rows:
                line = source[index] if source else ''
                if self.line_text:
                    line = self.line_text(index, line)
                parts = chop_cells(plain(line), width) or ['']
                self.wrapped_lines.extend(parts)
                self.source_rows.extend([index] * len(parts))
            if anchor is not None and self.on_reflow is not None:
                # A hidden chapter anchors to its visible group header, including after reflow.
                visible_anchor = self.source_rows[
                    max(0, bisect_right(self.source_rows, anchor) - 1)
                ]
                self.on_reflow(self.source_rows.index(visible_anchor))
        return self.wrapped_lines

    def source_row(self) -> int:
        self.wrapped()
        return self.source_rows[min(max(0, self.row()), len(self.source_rows) - 1)]

    def create_content(self, width: int, height: int) -> UIContent:
        lines = self.wrapped(width)
        row = min(max(0, self.row()), len(lines) - 1)

        def render_line(index: int) -> StyleAndTextTuples:
            source = self.source_rows[index]
            style = self.row_style(source) if self.row_style else ''
            if self.highlight and self.highlight() and source == self.source_rows[row]:
                style = 'class:selected'
            text = lines[index]
            # Replace reserved indentation on the first visual line only. Marking one
            # chapter should never rewrap a long catalog or move the cursor.
            if self.row_marker and (index == 0 or source != self.source_rows[index - 1]):
                marker = self.row_marker(source)
                if marker:
                    text = marker + text[len(marker) :]
                    style = style or 'class:marked'
            return [(style, text)]

        return UIContent(
            get_line=render_line,
            line_count=len(lines),
            cursor_position=Point(0, row),
            show_cursor=False,
        )
