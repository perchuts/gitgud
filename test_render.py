"""gitgud_render: the same document as Markdown and as aligned, wrapped, sparingly colored terminal text."""
import io
import os
import re
import unittest
from unittest.mock import patch

import gitgud_render as render

ANSI = re.compile("\x1b\\[[0-9]+m")


class Terminal(io.StringIO):
    def isatty(self):
        return True


class RenderTests(unittest.TestCase):
    def test_terminal_tables_wrap_the_last_column_and_keep_alignment_with_colors(self):
        doc = [render.title("Report"), render.para([render.Span("Gym", url="https://example.test"), " · done"]),
               render.table([("When", ">"), ("Event", "<"), ("Note", "<")],
                            [["0:01:00", render.Span("WA", "bad"), "word " * 30], ["10:00:00", "AC", "x|y"]])]
        plain = render.terminal(doc, width=60, color=False)
        lines = plain.splitlines()
        self.assertEqual(lines[:2], ["Report", "Gym · done"])
        self.assertTrue(all(len(line) <= 60 for line in lines))
        column = lines[4].index("word")
        self.assertTrue(all(line.index("word") == column for line in lines[5:-1]))
        self.assertEqual(lines[-1], "  10:00:00  AC     x|y")
        colored = render.terminal(doc, width=60, color=True)
        self.assertIn("\x1b[31mWA\x1b[0m", colored)
        self.assertEqual(ANSI.sub("", colored), plain)
        markdown = render.markdown(doc)
        self.assertIn("[Gym](https://example.test) · done", markdown)
        self.assertIn("| 10:00:00 | AC | x\\|y |", markdown)

    def test_mixed_styles_wrap_keep_their_colors_and_commands_stay_whole(self):
        line = ["Report the time you worked on it with ", render.Span("gitgud done TIME", "code"),
                ", then ", render.Span("check", "good"), " it " + "again " * 6]
        doc = [render.para(line, style="dim"), render.fields([("Key", "value " * 12), ("Longer key", "short")]),
               render.items(["item " * 12])]
        plain = render.terminal(doc, width=40, color=False)
        self.assertTrue(all(len(row) <= 40 for row in plain.splitlines()), plain)
        self.assertIn("gitgud done TIME", plain, "a command never breaks across lines")
        self.assertNotIn("`", plain)
        self.assertRegex(plain, r"\n  Key         value value value value\n              value")
        self.assertRegex(plain, r"\n  item item item .*\n    item", "wrapped items hang under their first line")
        colored = render.terminal(doc, width=40, color=True)
        self.assertEqual(ANSI.sub("", colored), plain)
        self.assertIn("\x1b[32mcheck\x1b[0m", colored)
        self.assertIn("\x1b[2mReport the time", colored)
        markdown = render.markdown(doc)
        self.assertIn("with `gitgud done TIME`, then check it", markdown)
        self.assertIn("- Key: value value", markdown)

    def test_headings_get_space_before_them_and_none_after(self):
        doc = [render.title("Title"), render.para("intro"), render.heading("Section"),
               render.heading("Item", 3), render.fields([("Key", "value")])]
        self.assertEqual(render.terminal(doc, width=60, color=False), "Title\nintro\n\nSection\n\nItem\n  Key  value")
        self.assertEqual(render.markdown(doc), "# Title\n\nintro\n\n## Section\n\n### Item\n\n- Key: value")

    def test_only_a_terminal_is_wrapped_and_colored(self):
        long_line = [render.para("word " * 40)]
        environment = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
        with patch.dict(os.environ, {**environment, "COLUMNS": "50", "TERM": "xterm"}, clear=True):
            with patch("sys.stdout", Terminal()):
                self.assertEqual(render.auto_format(), "terminal")
                self.assertTrue(render.use_color())
                self.assertTrue(all(len(row) <= 50 for row in render.terminal(long_line).splitlines()))
                with patch.dict(os.environ, {"NO_COLOR": "1"}):
                    self.assertFalse(render.use_color())
            with patch("sys.stdout", io.StringIO()):
                self.assertEqual(render.auto_format(), "markdown")
                self.assertFalse(render.use_color())
                self.assertEqual(len(render.terminal(long_line).splitlines()), 4, "an explicit COLUMNS still counts")
                del os.environ["COLUMNS"]
                self.assertEqual(len(render.terminal(long_line).splitlines()), 1, "otherwise piped text isn't wrapped")

    def test_line_breaks_tabs_and_code_keep_their_text(self):
        source = "int main() {\n\tint n;\n\n    cin >> n;  // " + "long " * 20 + "\n}\n"
        plain = render.terminal([render.code(source, "cpp")], width=40, color=False)
        self.assertEqual(plain, source.rstrip("\n"), "code is never wrapped or reindented")
        self.assertEqual(render.markdown([render.code(source, "cpp")]), f"```cpp\n{source}```")
        self.assertEqual(render.markdown([render.code("a\n```\nb")]), "````\na\n```\nb\n````")
        doc = [render.para("first line\nsecond\tline", render.Span("third\nfourth", "good")),
               render.items(["one\ntwo"]), render.fields([("Key", "up\ndown")]),
               render.table([("A", "<"), ("B", "<")], [["x\ny", "p\nq"]])]
        text = render.terminal(doc, width=60, color=False)
        self.assertEqual(text.splitlines(), ["first line", "second    line", "third", "fourth", "", "  one", "    two", "",
                                             "  Key  up", "       down", "", "  A    B", "  x y  p q"])
        self.assertEqual(ANSI.sub("", render.terminal(doc, width=60, color=True)), text)
        self.assertIn("| x y | p q |", render.markdown(doc), "a line break would end the row")


if __name__ == "__main__":
    unittest.main()
