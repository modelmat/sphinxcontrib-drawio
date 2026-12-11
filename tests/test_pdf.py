import re
import sphinx
from pathlib import Path
from typing import List

import pytest


@pytest.mark.sphinx("latex", testroot="image", srcdir="pdf_image")
def test_pdf_image(tex_images: List[Path]):
    (image,) = tex_images
    if sphinx.version_info[:2] < (7, 2):
        assert image.basename() == "box.pdf"
    else:
        assert image.name == "box.pdf"


@pytest.mark.sphinx("latex", testroot="image", srcdir="pdf_image_crop")
def test_pdf_image_crop(tex_images: List[Path]):
    (image,) = tex_images
    w, h = map(float, get_mediabox(image))
    assert abs(w - 88.08) <= 3.0 and abs(h - 47.04) <= 3.0


RE_MEDIABOX = re.compile(
    rb"/MediaBox\s*\[\s*0(?:\.0+)?\s+0(?:\.0+)?\s+([\d.]+)\s+([\d.]+)\s*\]"
)


def get_mediabox(filename):
    data = filename.read_bytes()
    m = RE_MEDIABOX.search(data)
    assert m is not None, "Could not find MediaBox in exported PDF"
    return tuple(g.decode("ascii") for g in m.groups())
