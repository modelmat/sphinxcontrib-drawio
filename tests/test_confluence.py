"""Tests for doxtr-drawio Confluence source macro and SVG/PNG handling."""

from __future__ import annotations

from pathlib import Path

import pytest
from sphinx.application import Sphinx


_MINIMAL_DRAWIO = """<mxfile host="app.diagrams.net">
  <diagram id="p1" name="Overview">
    <mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>
  </diagram>
</mxfile>
"""


def test_drawio_confluence_macro_attaches_raw_source(tmp_path: Path) -> None:
    pytest.importorskip("sphinxcontrib.confluencebuilder")

    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    (src / "diagram.drawio").write_text(_MINIMAL_DRAWIO, encoding="utf-8")
    (src / "conf.py").write_text(
        "\n".join(
            [
                "project = 'DrawioConfTest'",
                "extensions = ['sphinxcontrib.confluencebuilder', 'sphinxcontrib.drawio']",
                "confluence_page_generation_notice = False",
                "confluence_adv_restricted = ['ext-sphinxcontrib.mermaid']",
                "drawio_confluence_mode = 'macro'",
                "drawio_headless = False",
            ]
        ),
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Drawio Macro\n============\n\n.. drawio-figure:: diagram.drawio\n   :page-name: Overview\n\n   System flow.\n",
        encoding="utf-8",
    )

    app = Sphinx(
        srcdir=str(src),
        confdir=str(src),
        outdir=str(out),
        doctreedir=str(tmp_path / "dt"),
        buildername="confluence",
    )
    app.build()

    conf_xml = (out / "index.conf").read_text(encoding="utf-8")
    assert 'ac:name="drawio"' in conf_xml
    assert "diagram.drawio" in conf_xml
    assert "Overview" in conf_xml
    assert "System flow." in conf_xml

    assets = app.builder.assets.finalize_assets()
    assert any(Path(entry[1]).name == "diagram.drawio" for entry in assets)
