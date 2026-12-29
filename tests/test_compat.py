import warnings
from pathlib import Path
from typing import List
from unittest.mock import Mock

import pytest
import sphinx

from bs4 import Tag
from docutils import nodes
from sphinx.environment.adapters.asset import ImageAdapter
from sphinxcontrib.drawio import DrawIOConverter

# This tests two things:
# - That it doesn't convert when unnecessary
# - That it doesn't error.


@pytest.mark.sphinx("latex", testroot="imgconverter")
def test_pdfnoconvert(tex_images: List[Path]):
    (image,) = tex_images
    # It should not convert a PDF into another format.
    if sphinx.version_info[:2] < (7, 2):
        assert image.basename() == "box.pdf"
    else:
        assert image.name == "box.pdf"


@pytest.mark.sphinx("html", testroot="imgconverter")
def test_noconvert(directives: List[Tag]):
    # it should not convert an SVG output from sphinx into another format
    (image,) = directives
    assert image["src"] == "_images/box.svg"
    assert image["alt"] == "_images/box.svg"


def test_original_drawio_uri(tmp_path):
    source = "example.drawio"
    (tmp_path / source).touch()
    exported = tmp_path / "example.png"
    converter = Mock()
    converter.app.srcdir = tmp_path
    converter.env.original_image_uri = {}
    converter.get_conversion_rule.return_value = ("application/x-drawio", "image/png")
    converter._drawio_export.return_value = exported
    node = nodes.image(candidates={"*": source})

    DrawIOConverter.handle(converter, node)

    assert node["uri"] == node["candidates"]["*"] == str(exported)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        adapter = ImageAdapter(converter.env)
        assert adapter.get_original_image_uri(node["uri"]) == source
