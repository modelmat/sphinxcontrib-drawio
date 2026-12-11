"""Integration tests for drawio default transparency, dark theme, _dark siblings, and pairing."""

from __future__ import annotations

import shutil
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image
from sphinx.application import Sphinx

from sphinxcontrib.drawio import _drawio_supports_theme_flag


def _sample_drawio_xml() -> str:
    return (
        '<mxfile host="Electron" type="device" pages="1">'
        '<diagram id="diag1" name="Page-1">'
        '<mxGraphModel dx="800" dy="600" grid="1" gridSize="10">'
        "<root>"
        '<mxCell id="0"/>'
        '<mxCell id="1" parent="0"/>'
        '<mxCell id="2" value="Hello DrawIO" style="rounded=1;whiteSpace=wrap;html=1;" '
        'vertex="1" parent="1"><mxGeometry x="40" y="40" width="120" height="60" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )


def _sample_dark_sibling_xml() -> str:
    return (
        '<mxfile host="Electron" type="device" pages="1">'
        '<diagram id="diag2" name="Page-1">'
        '<mxGraphModel dx="800" dy="600" grid="1" gridSize="10">'
        "<root>"
        '<mxCell id="0"/>'
        '<mxCell id="1" parent="0"/>'
        '<mxCell id="2" value="Custom Dark Sibling" style="rounded=1;fillColor=#1E293B;fontColor=#F8FAFC;" '
        'vertex="1" parent="1"><mxGeometry x="40" y="40" width="150" height="60" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )


def test_default_transparency_and_theme_flag(tmp_path: Path):
    bin_path = shutil.which("drawio")
    assert bin_path is not None
    assert _drawio_supports_theme_flag(bin_path) is True

    src = tmp_path / "src_png"
    src.mkdir()
    (src / "sample.drawio").write_text(_sample_drawio_xml(), encoding="utf-8")
    (src / "conf.py").write_text(
        """
extensions = ["sphinxcontrib.drawio"]
drawio_builder_export_format = {"html": "png"}
drawio_no_sandbox = True
drawio_disable_gpu = True
""",
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Drawio\n======\n\n.. drawio-image:: sample.drawio\n",
        encoding="utf-8",
    )
    out = tmp_path / "out_png"
    app = Sphinx(str(src), str(src), str(out), str(tmp_path / "dt_png"), "html")
    assert app.config.drawio_default_transparency is True
    app.build(force_all=True)
    assert app.statuscode == 0

    png_path = out / "_images" / "sample.png"
    assert png_path.is_file()
    im = Image.open(png_path)
    assert im.mode == "RGBA"
    assert im.getpixel((0, 0))[3] == 0


def test_html_auto_dual_export_dark_sibling_and_pdf_dark(tmp_path: Path):
    src = tmp_path / "src_dual"
    src.mkdir()
    (src / "auto_diag.drawio").write_text(_sample_drawio_xml(), encoding="utf-8")
    (src / "custom.drawio").write_text(_sample_drawio_xml(), encoding="utf-8")
    (src / "custom_dark.drawio").write_text(_sample_dark_sibling_xml(), encoding="utf-8")
    (src / "conf.py").write_text(
        """
extensions = ["doxtr_theme_core", "doxtr_html_layout_core", "sphinxcontrib.drawio"]
html_theme = "doxtr_core"
doxtr_color_scheme = "auto"
drawio_builder_export_format = {"html": "svg"}
drawio_no_sandbox = True
drawio_disable_gpu = True
""",
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Dual\n====\n\n.. drawio-image:: auto_diag.drawio\n\n.. drawio-image:: custom.drawio\n",
        encoding="utf-8",
    )
    out = tmp_path / "out_dual"
    app = Sphinx(str(src), str(src), str(out), str(tmp_path / "dt_dual"), "html")
    app.build(force_all=True)
    assert app.statuscode == 0

    html = (out / "index.html").read_text(encoding="utf-8")
    assert "data-doxtr-light-src" in html
    assert "data-doxtr-dark-src" in html
    assert "_images/auto_diag.svg" in html
    assert "_images/auto_diag_dark.svg" in html
    assert "_images/custom.svg" in html
    assert "_images/custom_dark.svg" in html

    auto_dark_svg = (out / "_images" / "auto_diag_dark.svg").read_text(encoding="utf-8")
    assert "color-scheme: dark" in auto_dark_svg or "transparent" in auto_dark_svg
    custom_dark_svg = (out / "_images" / "custom_dark.svg").read_text(encoding="utf-8")
    assert "Custom Dark Sibling" in custom_dark_svg

    # Single-mode LaTeX dark build uses _dark sibling & marks native handled
    src_pdf = tmp_path / "src_pdf"
    src_pdf.mkdir()
    (src_pdf / "custom.drawio").write_text(_sample_drawio_xml(), encoding="utf-8")
    (src_pdf / "custom_dark.drawio").write_text(_sample_dark_sibling_xml(), encoding="utf-8")
    (src_pdf / "conf.py").write_text(
        """
extensions = ["doxtr_theme_core", "sphinxcontrib.drawio"]
doxtr_color_scheme = "dark"
drawio_no_sandbox = True
drawio_disable_gpu = True
""",
        encoding="utf-8",
    )
    (src_pdf / "index.rst").write_text(
        "Pdf\n===\n\n.. drawio-image:: custom.drawio\n",
        encoding="utf-8",
    )
    pdf_out = tmp_path / "out_pdf"
    pdf_app = Sphinx(str(src_pdf), str(src_pdf), str(pdf_out), str(tmp_path / "dt_pdf"), "latex")
    pdf_app.build(force_all=True)
    assert pdf_app.statuscode == 0
    native = getattr(pdf_app.env, "_doxtr_native_image_files", set())
    assert "custom.pdf" in native
