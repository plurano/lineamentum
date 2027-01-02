"""Link previews for generated sites and standalone pages."""

import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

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
                patch(
                    "scripts.link_preview.NamedTemporaryFile",
                    side_effect=AssertionError,
                ),
                patch("scripts.link_preview.os.replace", side_effect=AssertionError),
            ):
                main()
            with (
                patch("sys.argv", [*args, "--title", "Wrong"]),
                self.assertRaises(ValueError),
            ):
                main()
            self.assertEqual(page.read_bytes(), original)

    def test_meta_reads_both_property_and_name(self):
        """A tracked key in either attribute counts; the same key in both counts once."""
        conflict = '<meta property="custom:card" name="twitter:card" content="summary">'
        with self.assertRaisesRegex(ValueError, "conflicting twitter:card"):
            render(DOCUMENT.replace("<head>", "<head>" + conflict), **ROW)
        for tag in (
            '<meta property="custom:card" name="twitter:card" content="summary_large_image">',
            '<meta property="twitter:card" name="TWITTER:CARD" content="summary_large_image">',
        ):
            with self.subTest(tag=tag):
                result = render(DOCUMENT.replace("<head>", "<head>" + tag), **ROW)
                expected_count = 2 if "TWITTER:CARD" in tag else 1
                self.assertEqual(result.lower().count("twitter:card"), expected_count)
                parser = Head()
                parser.feed(result)
                self.assertEqual(parser.fields["twitter:card"], "summary_large_image")

    def test_template_tags_in_head_are_ignored(self):
        """Tags inside nested templates are ignored while head boundaries still apply."""
        inert = (
            "<template><title>Draft</title>"
            '<meta name="description" content="Draft">'
            '<template><link rel="canonical" href="other/"></template>'
            '<meta property="og:image" content="other.png"></template>'
        )
        source = DOCUMENT.replace("<head>", "<head>" + inert)
        result = render(source, **ROW)
        self.assertIn(inert, result)
        parser = Head()
        parser.feed(result)
        self.assertEqual(parser.fields["title"], "Build & run")
        with self.assertRaisesRegex(ValueError, "duplicate head"):
            render("<head><template><head></template></head>", **ROW)
        with self.assertRaisesRegex(ValueError, "unclosed template"):
            render(DOCUMENT.replace("</head><body>", "<template></head><body>"), **ROW)

    def test_static_command_replaces_symlink_target_atomically(self):
        """Writes go through a sibling temporary file, preserve mode and follow symlinks."""
        with TemporaryDirectory() as folder:
            real_dir = Path(folder) / "real"
            real_dir.mkdir()
            real = real_dir / "index.html"
            real.write_bytes(DOCUMENT.encode())
            os.chmod(real, 0o640)
            link = Path(folder) / "link.html"
            link.symlink_to(real)
            args = [
                "preview",
                str(link),
                "--canonical",
                PAGE,
                "--image",
                IMAGE,
                "--alt",
                ALT,
            ]
            for target, fail in (
                ("scripts.link_preview.NamedTemporaryFile", _failing_temp),
                ("scripts.link_preview.os.replace", OSError("disk full")),
            ):
                with (
                    self.subTest(target=target),
                    patch("sys.argv", args),
                    patch(target, side_effect=fail),
                    self.assertRaises(OSError),
                ):
                    main()
                self.assertEqual(list(real_dir.iterdir()), [real])
                self.assertEqual(real.read_bytes(), DOCUMENT.encode())
            with patch("sys.argv", args):
                main()
            self.assertTrue(link.is_symlink())
            self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
            self.assertIn(b"og:image", real.read_bytes())
            self.assertEqual(list(real_dir.iterdir()), [real])

    def test_invalid_ports_and_unchecked_url_parts_are_rejected(self):
        """Invalid or out-of-range ports, empty fragments and control characters fail."""
        for bad in (
            "https://example.org:invalid/",
            "https://example.org:99999/",
            "https://example.org:0/",
            "https://example.org:/",
            "https://example.org/#",
            "https://example.org/\x07",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                render(DOCUMENT, **dict(ROW, image=bad))
        valid_port = "https://example.org:8443/assets/card.png"
        self.assertIn(valid_port, render(DOCUMENT, **dict(ROW, image=valid_port)))

    def test_mkdocs_percent_encodes_image_path_and_checks_site_url(self):
        """Reserved characters in image_path are percent-encoded while slashes stay."""
        cases = [("assets/card #2.png", "assets/card%20%232.png")]
        if os.name != "nt":
            cases.append(("assets/card?2.png", "assets/card%3F2.png"))
        with TemporaryDirectory() as folder:
            (Path(folder) / "assets").mkdir()
            page = SimpleNamespace(canonical_url=PAGE)
            for raw, encoded in cases:
                (Path(folder) / raw).write_bytes(b"fixture")
                row = {"image_path": raw, "alt": ALT}
                config = dict(
                    site_url=SITE, docs_dir=folder, extra=dict(link_preview=row)
                )
                with self.subTest(raw=raw):
                    result = on_post_page(DOCUMENT, page=page, config=config)
                    parser = Head()
                    parser.feed(result)
                    self.assertEqual(parser.fields["og:image"], SITE + encoded)
            bad_config = dict(config, site_url="https://example.org/project?v=1")
            with self.assertRaises(ValueError):
                on_post_page(DOCUMENT, page=page, config=bad_config)

    def test_padded_title_and_description_stay_idempotent(self):
        """A second identical run with padded text changes nothing; conflicts still fail."""
        with TemporaryDirectory() as folder:
            page = Path(folder) / "index.html"
            page.write_bytes(b"<head></head>")
            args = [
                "preview",
                str(page),
                "--canonical",
                PAGE,
                "--image",
                IMAGE,
                "--alt",
                ALT,
                "--title",
                " Guide ",
                "--description",
                " First steps ",
            ]
            with patch("sys.argv", args):
                main()
            written = page.read_bytes()
            with (
                patch("sys.argv", args),
                patch("scripts.link_preview.os.replace", side_effect=AssertionError),
            ):
                main()
            self.assertEqual(page.read_bytes(), written)
            for flag in (
                ("--title", " Other "),
                ("--description", " Other "),
                ("--title", "   "),
            ):
                with (
                    self.subTest(flag=flag),
                    patch("sys.argv", [*args[:8], *flag]),
                    self.assertRaises(ValueError),
                ):
                    main()

    def test_og_type_single_canonical_conflict_and_existing_outside_file(self):
        """Asserts og:type, single conflicting canonical and an existing outside image."""
        parser = Head()
        parser.feed(render(DOCUMENT, **ROW))
        self.assertEqual(parser.fields["og:type"], "website")
        single_wrong_canonical = DOCUMENT.replace(PAGE, SITE + "other/")
        with self.assertRaisesRegex(ValueError, "conflicting canonical"):
            render(single_wrong_canonical, **ROW)
        with TemporaryDirectory() as folder:
            docs = Path(folder) / "docs"
            docs.mkdir()
            (Path(folder) / "outside.png").write_bytes(b"fixture")
            page = SimpleNamespace(canonical_url=PAGE)
            row = {"image_path": "../outside.png", "alt": ALT}
            config = dict(
                site_url=SITE, docs_dir=str(docs), extra=dict(link_preview=row)
            )
            with self.assertRaisesRegex(ValueError, "inside docs_dir"):
                on_post_page(DOCUMENT, page=page, config=config)


def _failing_temp(*args, **kwargs):
    """Open a real temporary file whose write method fails as on a full disk."""
    handle = NamedTemporaryFile(*args, **kwargs)
    handle.write = Mock(side_effect=OSError("disk full"))
    return handle
