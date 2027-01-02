"""Link previews for generated sites and standalone pages."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
import unittest

from scripts.link_preview import Head, main, on_post_page, render

SITE = "https://example.org/project/"
PAGE = SITE + "guide/"
IMAGE = SITE + "assets/card.png"
ALT = 'The printer & its "four colours"'
ROW = dict(canonical=PAGE, image=IMAGE, alt=ALT)
DOCUMENT = """<!doctype html>
<html><head><title>Build &amp; run</title>
<meta name="description" content="First steps">
<link rel="canonical" href="https://example.org/project/guide/">
<script>const tag = "</head>";</script>
</head><body>Keep the original markup.</body></html>"""


class PreviewTest(unittest.TestCase):
    """Checks the page renderer, the MkDocs hook and the command."""

    def test_fill_gaps_without_rewriting(self):
        """Missing fields are added once and the rest of the page stays as it was."""
        for newline in ("\n", "\r\n"):
            source = DOCUMENT.replace("\n", newline)
            result = render(source, **ROW)
            self.assertEqual(result, render(result, **ROW))
            self.assertEqual(result.count('rel="canonical"'), 1)
            self.assertIn('const tag = "</head>";', result)
            self.assertTrue(result.endswith(source[source.rindex("</head>") :]))
            parser = Head()
            parser.feed(result)
            for family in ("og", "twitter"):
                self.assertEqual(parser.fields[family + ":title"], "Build & run")
                self.assertEqual(parser.fields[family + ":description"], "First steps")
                self.assertEqual(parser.fields[family + ":image"], IMAGE)
                self.assertEqual(parser.fields[family + ":image:alt"], ALT)
            self.assertEqual(parser.fields["og:url"], PAGE)

    def test_empty_head_with_explicit_values(self):
        """Given values fill an empty head, escaped."""
        result = render("<head></head>", title="A < B", description="How to", **ROW)
        self.assertIn("<title>A &lt; B</title>", result)
        self.assertIn('<meta name="description" content="How to">', result)
        self.assertIn('<link rel="canonical" href="' + PAGE + '">', result)

    def test_invalid_or_ambiguous_values(self):
        """Conflicting, empty or repeated fields and unsafe addresses are refused."""
        for tag in (
            '<meta property="og:image" content="other.png">',
            '<meta name="twitter:card" content="summary">',
            '<link rel="canonical" href="other/">',
            '<meta property="og:title">',
            '<meta name="description" content="First steps">',
        ):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                render(DOCUMENT.replace("<head>", "<head>" + tag), **ROW)
        for value in (
            "",
            "relative",
            "http://example.org/",
            "https://example.org/#part",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                render(DOCUMENT, **dict(ROW, image=value))
        with self.assertRaises(ValueError):
            render("<head>", **ROW)

    def test_mkdocs_uses_site_root_on_nested_pages(self):
        """A nested page gets the picture address from the site root; a bad path is refused."""
        with TemporaryDirectory() as folder:
            page = SimpleNamespace(canonical_url=PAGE)
            row = {"image_path": "assets/card.png", "alt": ALT}
            config = dict(site_url=SITE, docs_dir=folder, extra=dict(link_preview=row))
            asset = Path(folder) / row["image_path"]
            asset.parent.mkdir()
            asset.write_bytes(b"fixture")
            self.assertEqual(
                on_post_page(DOCUMENT, page=page, config=config),
                render(DOCUMENT, **ROW),
            )
            for path in (
                "missing.png",
                "../outside.png",
                str(asset),
                "assets/../assets/card.png",
            ):
                row["image_path"] = path
                with self.subTest(path=path), self.assertRaises(ValueError):
                    on_post_page(DOCUMENT, page=page, config=config)

    def test_static_command_rejects_conflict_before_writing(self):
        """The command writes only on a change and leaves a conflicting page alone."""
        with TemporaryDirectory() as folder:
            page = Path(folder) / "index.html"
            page.write_bytes(DOCUMENT.encode())
            args = [
                "preview",
                str(page),
                "--canonical",
                PAGE,
                "--image",
                IMAGE,
                "--alt",
                ALT,
            ]
            with patch("sys.argv", args):
                main()
            original = page.read_bytes()
            self.assertIn(b"og:image", original)
            with (
                patch("sys.argv", args),
                patch.object(Path, "write_bytes", side_effect=AssertionError),
            ):
                main()
            with (
                patch("sys.argv", [*args, "--title", "Wrong"]),
                self.assertRaises(ValueError),
            ):
                main()
            self.assertEqual(page.read_bytes(), original)
