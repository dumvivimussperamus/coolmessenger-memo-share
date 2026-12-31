import re
import unittest
from pathlib import Path

CSS = (Path(__file__).parent.parent / "static" / "styles.css").read_text(encoding="utf-8")


def luminance(color):
    parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in parts]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ThemeTests(unittest.TestCase):
    def test_every_theme_is_readable(self):
        themes = re.findall(r':root\[data-theme="(\w+)"\] \{(.*?)\n\}', CSS, re.S)
        self.assertEqual({"coral", "forest", "sky", "dark"}, {name for name, _ in themes})
        backgrounds = ("canvas", "surface", "surface-strong", "chip", "soft")
        pairs = [(text, back) for text in ("text", "muted", "accent-text") for back in backgrounds] + [
            ("on-primary", "primary"), ("on-primary", "primary-dark"), ("ok-text", "ok-soft"), ("on-danger", "danger"),
            ("danger", "surface-strong"), ("danger", "canvas"), ("primary", "surface-strong"), ("primary", "soft")]
        for name, body in themes:
            colors = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", body))
            for text, back in pairs:
                with self.subTest(theme=name, text=text, back=back):
                    self.assertGreaterEqual(contrast(colors[text], colors[back]), 4.5)

    def test_text_follows_size_setting(self):
        self.assertNotRegex(CSS.split("* { box-sizing", 1)[1].replace("html", "", 0).split("body {", 1)[1], r"font-size: \d+(?:\.\d+)?px")


if __name__ == "__main__":
    unittest.main()
