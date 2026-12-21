"""Render small report documents as Markdown or as compact terminal text.

Report code builds a document once, as a list of blocks (title, heading, para, table, items),
and this module lays it out. Markdown keeps links and bold text: it is what a redirected or
piped report prints. The terminal layout drops URLs and Markdown syntax, aligns table columns,
wraps the last column of a table (notes, comparisons) to the terminal width, and colors a few
styles, only when writing to a terminal with NO_COLOR unset.
"""

import os
import shutil
import sys
import textwrap
from collections import namedtuple

# Styles a span can carry. Markdown only renders "bold"; the terminal maps each to an ANSI code.
COLORS = {"bold": "1", "dim": "2", "good": "32", "bad": "31", "warn": "33", "note": "36", "upsolve": "35"}
MAX_WIDTH = 120       # wider terminals still get lines short enough to read
FALLBACK_WIDTH = 100  # when the width can't be read
MIN_WIDTH = 40
INDENT, GAP = 2, 2    # table indent and space between columns
MIN_WRAP = 16         # the wrapped last column of a table never gets narrower than this

# A piece of text with an optional style (see COLORS) and link. Markdown shows the link;
# the terminal shows only the text.
Span = namedtuple("Span", "text style url", defaults=(None, None))


def title(line):
    return ("title", line)


def heading(line):
    return ("heading", line)


def para(*lines, style=None):
    """One or more short lines. Markdown makes each a paragraph; `style` applies to unstyled spans."""
    return ("para", lines, style)


def table(columns, rows):
    """`columns` are (header, "<" or ">") pairs; each cell is a str or a single Span."""
    return ("table", columns, rows)


def items(lines):
    return ("items", lines)


def spans(line, style=None):
    """A line as a list of Spans: a str, a Span or a list of both."""
    if isinstance(line, (str, Span)):
        line = [line]
    return [s._replace(style=s.style or style) if isinstance(s, Span) else Span(str(s), style) for s in line]


def plain(line):
    return "".join(s.text for s in spans(line))


def markdown(doc):
    def inline(line, cell=False):
        out = []
        for s in spans(line):
            text = s.text.replace("|", "\\|") if cell else s.text  # a "|" would end the cell
            if s.url:
                text = f"[{text}]({s.url})"
            if s.style == "bold" and text:
                text = f"**{text}**"
            out.append(text)
        return "".join(out)

    blocks = []
    for kind, *rest in doc:
        if kind == "title":
            blocks.append("# " + inline(rest[0]))
        elif kind == "heading":
            blocks.append("## " + inline(rest[0]))
        elif kind == "para":
            blocks.extend(inline(line) for line in rest[0])
        elif kind == "items":
            blocks.append("\n".join("- " + inline(line) for line in rest[0]))
        else:
            columns, rows = rest
            lines = ["| " + " | ".join(header for header, _ in columns) + " |", "|---" * len(columns) + "|"]
            lines += ["| " + " | ".join(inline(c, cell=True) for c in row) + " |" for row in rows]
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def terminal_width():
    return max(MIN_WIDTH, min(MAX_WIDTH, shutil.get_terminal_size((FALLBACK_WIDTH, 24)).columns))


def use_color(stream=None):
    """Color only an interactive terminal, and respect https://no-color.org."""
    stream = stream or sys.stdout
    return stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def terminal(doc, width=None, color=None):
    width = width or terminal_width()
    color = use_color() if color is None else color

    def paint(text, style):
        code = COLORS.get(style) if color else None
        return f"\x1b[{code}m{text}\x1b[0m" if code and text else text

    def lines_of(line, style=None, indent=""):
        """Word-wrap a line that has one style; a line mixing styles is short and stays whole."""
        parts = spans(line, style)
        if len({s.style for s in parts}) > 1:
            return [indent + "".join(paint(s.text, s.style) for s in parts)]
        text = "".join(s.text for s in parts)
        wrapped = textwrap.wrap(text, width - len(indent), break_on_hyphens=False) or [""]
        return [indent + paint(chunk, parts[0].style) for chunk in wrapped]

    def grid(columns, rows):
        texts = [[plain(c) for c in row] for row in rows]
        widths = [max([len(header)] + [len(t[i]) for t in texts]) for i, (header, _) in enumerate(columns)]
        last = len(columns) - 1
        room = width - INDENT - sum(widths[:last]) - GAP * last
        widths[last] = max(min(widths[last], room), min(widths[last], MIN_WRAP))
        out = []

        def emit(cells, styles):
            wrapped = [textwrap.wrap(text, widths[i], break_on_hyphens=False) or [""] if i == last else [text]
                       for i, text in enumerate(cells)]
            for k in range(max(map(len, wrapped))):
                parts = []
                for i, (_, align) in enumerate(columns):
                    text = wrapped[i][k] if k < len(wrapped[i]) else ""
                    pad = " " * (widths[i] - len(text))
                    shown = paint(text, styles[i])
                    parts.append(pad + shown if align == ">" else shown + pad)
                out.append((" " * INDENT + (" " * GAP).join(parts)).rstrip())

        emit([header for header, _ in columns], ["dim"] * len(columns))
        for row, cells in zip(rows, texts):
            emit(cells, [spans(c)[0].style if len(spans(c)) == 1 else None for c in row])
        return out

    blocks = []
    for kind, *rest in doc:
        if kind == "title":
            blocks.append(("title", lines_of(rest[0], "bold")))
        elif kind == "heading":
            blocks.append((kind, lines_of(rest[0], "bold")))
        elif kind == "para":
            lines, style = rest
            blocks.append((kind, [chunk for line in lines for chunk in lines_of(line, style)]))
        elif kind == "items":
            blocks.append((kind, [chunk for line in rest[0] for chunk in lines_of(line, indent=" " * INDENT)]))
        else:
            blocks.append((kind, grid(*rest)))
    out = []
    for i, (kind, lines) in enumerate(blocks):
        # A title or heading sits right on top of what it introduces; other blocks are separated.
        if i and blocks[i - 1][0] not in ("title", "heading"):
            out.append("")
        out.extend(lines)
    return "\n".join(out)


def render(doc, fmt):
    return markdown(doc) if fmt == "markdown" else terminal(doc)
