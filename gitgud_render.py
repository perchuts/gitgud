"""Render gitgud's reports as Markdown or as compact terminal text.

Every command that prints more than a sentence builds a document once, as a list of blocks
(heading, para, fields, items, table, code), and this module lays it out. Markdown keeps links and bold
text: `gitgud notes` and `gitgud mashup report` print it when redirected or piped, for saving or
pasting. The terminal layout drops URLs (in links) and Markdown syntax, aligns columns and
key/value fields, wraps long text to the terminal width and colors a few styles, only when
writing to a terminal with NO_COLOR unset. Output that isn't a terminal is only wrapped to an
explicit COLUMNS, so piped text otherwise keeps one logical line per line.
"""

import os
import re
import shutil
import sys
import textwrap
from collections import namedtuple

# Styles a span can carry. Markdown renders "bold" and "code" (a command or flag, in backticks);
# the terminal maps the others to an ANSI code and shows code as plain text.
COLORS = {"bold": "1", "dim": "2", "good": "32", "bad": "31", "warn": "33", "note": "36", "upsolve": "35"}
# The user can color the bars (--bar-color): a style "ansi:CODE" carries its own code. Names are the
# bright variants, since the plain blue is hard to read on many dark themes.
BAR_COLORS = {"red": "91", "green": "92", "yellow": "93", "blue": "94", "magenta": "95", "cyan": "96", "white": "97"}
CUSTOM = "ansi:"
MAX_WIDTH = 120        # wider terminals still get lines short enough to read
FALLBACK_WIDTH = 100   # a terminal whose width can't be read
MIN_WIDTH = 40
UNWRAPPED = 10 ** 6    # the width used when the output isn't a terminal
INDENT, GAP = 2, 2     # indent of tables, fields and items; space between columns
MIN_WRAP = 16          # the wrapped last column of a table never gets narrower than this
HANGING = 2            # extra indent of the wrapped lines of a list item
TAB_SIZE = 4           # spaces a tab in running text becomes in the terminal (code keeps its tabs)
NO_BREAK = "\xa0"      # stands in for the spaces of a code span while wrapping
HEADING_STYLES = {1: "bold", 2: "bold", 3: "bold"}  # deeper headings are dim labels

# A piece of text with an optional style (see COLORS) and link. Markdown shows the link;
# the terminal shows only the text.
Span = namedtuple("Span", "text style url", defaults=(None, None))


def bar_style(color):
    """The style of a --bar-color value: a name in BAR_COLORS, RRGGBB (24-bit) or "none"."""
    if color == "none":
        return None
    if color in BAR_COLORS:
        return CUSTOM + BAR_COLORS[color]
    return CUSTOM + "38;2;" + ";".join(str(channel) for channel in bytes.fromhex(color))


def heading(line, level=2):
    return ("heading", line, level)


def title(line):
    return heading(line, 1)


def para(*lines, style=None):
    """One or more short lines. Markdown makes each a paragraph; `style` applies to unstyled spans."""
    return ("para", lines, style)


def fields(pairs):
    """(key, value) pairs: "- Key: value" in Markdown, aligned columns in the terminal."""
    return ("fields", pairs)


def items(lines, style=None):
    return ("items", lines, style)


def table(columns, rows):
    """`columns` are (header, "<" or ">") pairs; each cell is a str or a single Span. With every
    header empty the terminal shows no header row (e.g. a bar chart)."""
    return ("table", columns, rows)


def code(text, language=""):
    """Source code or an example, printed exactly as it is: never wrapped, and fenced in Markdown."""
    return ("code", text, language)


def spans(line, style=None):
    """A line as a list of Spans: a str, a Span or a list of both."""
    if isinstance(line, (str, Span)):
        line = [line]
    return [s._replace(style=s.style or style) if isinstance(s, Span) else Span(str(s), style) for s in line]


def split_lines(line, style=None):
    """The lines of a text that has line breaks in it, as lists of Spans, for the terminal layout. Tabs and
    other odd whitespace become plain spaces: wrapping would turn them into spaces anyway, and the
    styles are placed by looking for the wrapped text in the original."""
    lines = [[]]
    for s in spans(line, style):
        for i, text in enumerate(s.text.replace("\r\n", "\n").replace("\t", " " * TAB_SIZE).split("\n")):
            if i:
                lines.append([])
            lines[-1].append(s._replace(text=re.sub(r"[\r\v\f]", " ", text)))
    return lines


def plain(line):
    return "".join(s.text for s in spans(line))


def markdown(doc):
    def inline(line, cell=False):
        out = []
        for s in spans(line):
            text = " ".join(s.text.replace("|", "\\|").splitlines()) if cell else s.text  # both would end the cell
            if s.style == "code" and text:
                text = f"`{text}`"
            if s.url:
                text = f"[{text}]({s.url})"
            if s.style == "bold" and text:
                text = f"**{text}**"
            out.append(text)
        return "".join(out)

    blocks = []
    for kind, *rest in doc:
        if kind == "heading":
            line, level = rest
            blocks.append("#" * level + " " + inline(line))
        elif kind == "para":
            blocks.extend(inline(line) for line in rest[0])
        elif kind == "fields":
            blocks.append("\n".join(f"- {key}: {inline(value)}" for key, value in rest[0]))
        elif kind == "items":
            blocks.append("\n".join("- " + inline(line) for line in rest[0]))
        elif kind == "code":
            text, language = rest
            longest = max((len(run) for run in re.findall("`+", text)), default=0)
            fence = "`" * max(3, longest + 1)  # code can have fences of its own
            blocks.append(f"{fence}{language}\n{text.rstrip(chr(10))}\n{fence}")
        else:
            columns, rows = rest
            lines = ["| " + " | ".join(header for header, _ in columns) + " |", "|---" * len(columns) + "|"]
            lines += ["| " + " | ".join(inline(c, cell=True) for c in row) + " |" for row in rows]
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def terminal_width(stream=None):
    """The width to lay out for: COLUMNS or the terminal's; None (don't wrap) when writing
    elsewhere without COLUMNS."""
    stream = stream or sys.stdout
    if not stream.isatty() and not os.environ.get("COLUMNS"):
        return None
    return max(MIN_WIDTH, min(MAX_WIDTH, shutil.get_terminal_size((FALLBACK_WIDTH, 24)).columns))


def use_color(stream=None):
    """Color only an interactive terminal, and respect https://no-color.org."""
    stream = stream or sys.stdout
    return stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def terminal(doc, width=None, color=None):
    width = width or terminal_width() or UNWRAPPED
    color = use_color() if color is None else color

    def paint(text, style):
        code = None
        if color and style:
            code = style.removeprefix(CUSTOM) if style.startswith(CUSTOM) else COLORS.get(style)
        return f"\x1b[{code}m{text}\x1b[0m" if code and text else text

    def wrap(text, room, long_words=False):
        return textwrap.wrap(text, max(room, 1), break_on_hyphens=False, break_long_words=long_words) or [""]

    def lines_of(line, style=None, first="", rest=None):
        """The lines of a text, each wrapped by wrapped_line."""
        rest = first if rest is None else rest
        return [chunk for i, part in enumerate(split_lines(line, style))
                for chunk in wrapped_line(part, rest if i else first, rest)]

    def wrapped_line(parts, first, rest):
        """Word-wrap a line behind the `first` prefix (and `rest` on later lines), keeping the
        style of every character. Long words (URLs) never break."""
        # A command stays on one line: its spaces don't break while wrapping.
        text = "".join(s.text.replace(" ", NO_BREAK) if s.style == "code" else s.text for s in parts)
        styles = [s.style for s in parts for _ in s.text]
        wrapper = textwrap.TextWrapper(max(width, len(rest) + 1), initial_indent=first, subsequent_indent=rest,
                                       break_on_hyphens=False, break_long_words=False)
        out, position = [], 0
        for i, chunk in enumerate(wrapper.wrap(text) or [first]):
            prefix = rest if i else first
            content = chunk[len(prefix):]
            start = text.find(content, position) if content else position
            position = start + len(content)
            runs, k = [], start  # paint each run of characters that share a style
            while k < position:
                end = k
                while end < position and styles[end] == styles[k]:
                    end += 1
                runs.append(paint(text[k:end].replace(NO_BREAK, " "), styles[k]))
                k = end
            out.append(prefix + "".join(runs))
        return out

    def grid(columns, rows):
        texts = [[" ".join(plain(c).splitlines()).replace("\t", " ") for c in row] for row in rows]
        headers = [header for header, _ in columns]
        widths = [max([len(header)] + [len(t[i]) for t in texts]) for i, header in enumerate(headers)]
        last = len(columns) - 1
        room = width - INDENT - sum(widths[:last]) - GAP * last
        widths[last] = max(min(widths[last], room), min(widths[last], MIN_WRAP))
        out = []

        def emit(cells, styles):
            # The last column breaks even long words, so that the columns stay aligned.
            wrapped = [wrap(text, widths[i], long_words=True) if i == last else [text] for i, text in enumerate(cells)]
            for k in range(max(map(len, wrapped))):
                parts = []
                for i, (_, align) in enumerate(columns):
                    text = wrapped[i][k] if k < len(wrapped[i]) else ""
                    pad = " " * (widths[i] - len(text))
                    shown = paint(text, styles[i])
                    parts.append(pad + shown if align == ">" else shown + pad)
                out.append((" " * INDENT + (" " * GAP).join(parts)).rstrip())

        if any(headers):
            emit(headers, ["dim"] * len(columns))
        for row, cells in zip(rows, texts):
            emit(cells, [spans(c)[0].style if len(spans(c)) == 1 else None for c in row])
        return out

    def keyed(pairs):
        if not pairs:
            return []
        key_width = max(len(key) for key, _ in pairs)
        out = []
        for key, value in pairs:
            label = " " * INDENT + paint(key, "dim") + " " * (key_width - len(key) + GAP)
            lines = lines_of(value, first=" " * (INDENT + key_width + GAP))
            out += [label + lines[0].lstrip(" ")] + lines[1:]
        return out

    blocks = []
    for kind, *rest in doc:
        if kind == "heading":
            line, level = rest
            blocks.append((kind, lines_of(line, HEADING_STYLES.get(level, "dim"))))
        elif kind == "para":
            lines, style = rest
            blocks.append((kind, [chunk for line in lines for chunk in lines_of(line, style)]))
        elif kind == "fields":
            blocks.append((kind, keyed(rest[0])))
        elif kind == "items":
            lines, style = rest
            pad = " " * INDENT
            blocks.append((kind, [chunk for line in lines
                                  for chunk in lines_of(line, style, pad, pad + " " * HANGING)]))
        elif kind == "code":
            blocks.append((kind, rest[0].rstrip("\n").split("\n")))
        else:
            blocks.append((kind, grid(*rest)))
    out = []
    for i, (kind, lines) in enumerate(blocks):
        # A heading sits right on top of what it introduces; other blocks are separated.
        if i and (kind == "heading" or blocks[i - 1][0] != "heading"):
            out.append("")
        out.extend(lines)
    return "\n".join(out)


def render(doc, fmt="terminal"):
    return markdown(doc) if fmt == "markdown" else terminal(doc)


def show(doc, fmt="terminal"):
    print(render(doc, fmt))


def auto_format():
    """The layout a report gets when none is asked for: terminal text, or Markdown when piped."""
    return "terminal" if sys.stdout.isatty() else "markdown"
