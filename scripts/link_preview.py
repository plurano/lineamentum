"""Fill missing preview fields in a rendered page without reserializing the HTML."""

import argparse
from html import escape
from html.parser import HTMLParser
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit


class Head(HTMLParser):
    """Reads the title, canonical address and preview fields of one HTML head."""

    def __init__(self):
        """Start with no fields and no head seen."""
        super().__init__()
        self.fields = {}
        self.title = []
        self.in_title = False
        self.templates = 0
        self.open = False
        self.end = None

    def remember(self, key, value):
        """Store one field; an empty or repeated one is an error."""
        if not value or not value.strip() or key in self.fields:
            raise ValueError(f"empty or duplicate {key}")
        self.fields[key] = value

    def handle_starttag(self, tag, attrs):
        """Collect the tracked fields of a tag inside the head."""
        if tag == "head":
            if self.open or self.end:
                raise ValueError("duplicate head")
            self.open = True
        if not self.open:
            return
        if tag == "template":
            self.templates += 1
            return
        if self.templates:
            return
        if tag == "title":
            self.in_title = True
        if tag not in ("meta", "link"):
            return
        attributes = dict(attrs)
        if len(attrs) != len(attributes):
            raise ValueError(f"duplicate attribute on {tag}")
        if (
            tag == "link"
            and "canonical" in (attributes.get("rel") or "").lower().split()
        ):
            self.remember("canonical", attributes.get("href"))
        if tag == "meta":
            keys = dict.fromkeys(
                (attributes.get(name) or "").lower() for name in ("property", "name")
            )
            for key in keys:
                if key in TRACKED:
                    self.remember(key, attributes.get("content"))

    def handle_data(self, data):
        """Collect the text of the title."""
        if self.in_title:
            self.title.append(data)

    def handle_endtag(self, tag):
        """Close a template, store the finished title, or mark where the head ends."""
        if tag == "template" and self.open and self.templates:
            self.templates -= 1
        if tag == "title" and self.in_title:
            self.remember("title", "".join(self.title).strip())
            self.in_title = False
        if tag == "head" and self.open:
            if self.templates:
                # Fields added here would land inside the template and do nothing.
                raise ValueError("unclosed template in head")
            self.end = self.getpos()
            self.open = False


TRACKED = {"description", "twitter:card", "og:url", "og:type"}
TRACKED.update(
    f"{p}:{k}"
    for p in ("og", "twitter")
    for k in ("title", "description", "image", "image:alt")
)


def metadata(title, description, canonical, image, alt):
    """Return the fields a page must have; refuse unsafe addresses and empty text."""
    for url in (canonical, image):
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or any(c.isspace() or not c.isprintable() or c == "\\" for c in url)
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
            or parts.netloc.endswith(":")
            or "#" in url
        ):
            raise ValueError(
                "expected an absolute HTTPS URL with a valid port and"
                " without credentials or fragment"
            )
    if not all(s and s.strip() for s in (title, description, alt)):
        raise ValueError("title, description and image alternative text are required")
    fields = {
        "canonical": canonical,
        "description": description,
        "og:url": canonical,
        "og:type": "website",
        "twitter:card": "summary_large_image",
    }
    for prefix in ("og", "twitter"):
        fields[f"{prefix}:title"] = title
        fields[f"{prefix}:description"] = description
        fields[f"{prefix}:image"] = image
        fields[f"{prefix}:image:alt"] = alt
    return fields


def element(key, value):
    """Return the HTML element for one field, with the value escaped."""
    safe = escape(value, quote=True)
    if key == "canonical":
        return f'<link rel="canonical" href="{safe}">'
    if key == "title":
        return f"<title>{safe}</title>"
    attribute = "property" if key.startswith("og:") else "name"
    return f'<meta {attribute}="{key}" content="{safe}">'


def render(output, *, canonical, image, alt, title=None, description=None):
    """Return the page with its missing fields added; refuse a field with another value."""
    head = Head()
    head.feed(output)
    head.close()
    if not head.end or head.in_title:
        raise ValueError("expected a complete HTML head")
    fields = head.fields
    if title is not None:
        title = title.strip()
    expected = metadata(
        fields.get("title") if title is None else title,
        fields.get("description") if description is None else description,
        canonical,
        image,
        alt,
    )
    if title:
        expected["title"] = title
    additions = []
    for key, value in expected.items():
        if key in fields and fields[key] != value:
            raise ValueError(f"{canonical}: conflicting {key}")
        if key not in fields:
            additions.append(element(key, value))
    if not additions:
        return output
    line, column = head.end
    offset = (
        sum(len(part) + 1 for part in output.split("\n", line - 1)[: line - 1]) + column
    )
    return output[:offset] + "\n".join(additions) + "\n" + output[offset:]


def on_post_page(output, *, page, config, **kwargs):
    """MkDocs hook. The site's own title and description remain authoritative."""
    row = config["extra"]["link_preview"]
    relative = row["image_path"]
    root = Path(config["docs_dir"]).resolve()
    picture = (root / relative).resolve()
    if (
        not picture.is_relative_to(root)
        or not picture.is_file()
        or picture.stat().st_size == 0
    ):
        raise ValueError("expected a nonempty image inside docs_dir")
    if picture.relative_to(root).as_posix() != relative:
        raise ValueError("expected a normalized relative image path")
    site = config.get("site_url") or ""
    if "?" in site:
        raise ValueError("expected site_url without query")
    image = site.rstrip("/") + "/" + quote(relative)
    return render(output, canonical=page.canonical_url, image=image, alt=row["alt"])


def main():
    """Fill the preview fields of one standalone HTML file in place."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", type=Path)
    for name in ("canonical", "image", "alt", "title", "description"):
        parser.add_argument("--" + name, required=name in ("canonical", "image", "alt"))
    args = vars(parser.parse_args())
    target = args.pop("page").resolve()
    original = target.read_bytes().decode("utf-8")
    result = render(original, **args)
    if result == original:
        return
    mode = stat.S_IMODE(target.stat().st_mode)
    temp = None
    try:
        with NamedTemporaryFile(
            "wb", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as handle:
            temp = Path(handle.name)
            handle.write(result.encode("utf-8"))
        os.chmod(temp, mode)
        os.replace(temp, target)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
