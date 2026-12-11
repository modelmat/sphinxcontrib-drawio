import os
import os.path
import platform
import shutil
import subprocess
from hashlib import sha1
from pathlib import Path
from subprocess import Popen, PIPE
from tempfile import TemporaryFile
from time import sleep
from typing import Dict, Any, List, Optional, Tuple
from xml.etree import ElementTree as ET

from xml.sax.saxutils import escape as xml_escape

from docutils import nodes
from docutils.nodes import Node, image as docutils_image
from docutils.parsers.rst import directives
from docutils.parsers.rst.directives.images import Image
from sphinx.application import Sphinx
from sphinx.builders import Builder
from sphinx.config import Config, ENUM
from sphinx.directives.patches import Figure
from sphinx.errors import SphinxError
from sphinx.transforms.post_transforms import SphinxPostTransform
from sphinx.transforms.post_transforms.images import ImageConverter, get_filename_for
from sphinx.util import logging
from sphinx.util.docutils import SphinxDirective
from sphinx.util.fileutil import copy_asset

__version__ = "0.3.0"

logger = logging.getLogger(__name__)

_THEME_FLAG_CACHE: Dict[Tuple[str, bool, bool, bool], bool] = {}


def _drawio_supports_theme_flag(binary_path: str, config: Any = None) -> bool:
    """Return True if the configured draw.io CLI supports ``--theme``."""
    no_sandbox = bool(
        getattr(config, "drawio_no_sandbox", False)
        or (config is None and getattr(os, "geteuid", lambda: 1)() == 0)
    )
    disable_gpu = bool(
        getattr(config, "drawio_disable_gpu", False) or config is None
    )
    disable_dev_shm = bool(
        getattr(config, "drawio_disable_dev_shm_usage", False)
    )
    cache_key = (binary_path, no_sandbox, disable_gpu, disable_dev_shm)
    cached = _THEME_FLAG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    args = [binary_path, "--help"]
    if disable_dev_shm:
        args.append("--disable-dev-shm-usage")
    if disable_gpu:
        args.extend([
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--disable-features=DefaultPassthroughCommandDecoder",
        ])
    if no_sandbox:
        args.append("--no-sandbox")
    new_env = os.environ.copy()
    disp = getattr(config, "_display", None)
    if disp:
        new_env["DISPLAY"] = f":{disp}"
    new_env.pop("ELECTRON_RUN_AS_NODE", None)
    try:
        res = subprocess.run(
            args,
            stderr=PIPE,
            stdout=PIPE,
            timeout=30,
            check=False,
            env=new_env,
        )
    except subprocess.TimeoutExpired:
        return False
    except Exception:
        return False
    out = (res.stdout or b"") + (res.stderr or b"")
    supported = b"--theme" in out
    if supported or res.returncode == 0:
        _THEME_FLAG_CACHE[cache_key] = supported
    return supported

VALID_OUTPUT_FORMATS = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "svg": "image/svg+xml",
    "pdf": "application/pdf",
}


def is_headless(config: Config):
    if config.drawio_headless == "auto":
        if platform.system() != "Linux":
            # Xvfb can only run on Linux
            return False
        # DISPLAY will exist if an X-server is running
        return False if os.getenv("DISPLAY") else True
    elif isinstance(config.drawio_headless, bool):
        return config.drawio_headless
    # We should never reach this point as Sphinx ensures the config options


class DrawIOError(SphinxError):
    category = "DrawIO Error"


def format_spec(argument: Any) -> str:
    return directives.choice(argument, list(VALID_OUTPUT_FORMATS.keys()))


def is_valid_format(format: str, builder: Builder) -> str:
    mimetype = VALID_OUTPUT_FORMATS.get(format, None)

    if format is None:
        return None
    elif mimetype is None:
        raise DrawIOError(f"export format '{format}' is unsupported by draw.io")
    elif mimetype not in builder.supported_image_types:
        raise DrawIOError(
            f"invalid export format '{format}' specified for builder '{builder.name}'"
        )
    else:
        return format


def boolean_spec(argument: Any) -> bool:
    if argument == "true":
        return True
    elif argument == "false":
        return False
    else:
        raise ValueError("unexpected value. true or false expected")


def traverse(nodes):
    for node in nodes:
        yield node
        yield from traverse(node.children)


class DrawIOBase(SphinxDirective):
    option_spec = {
        "format": format_spec,
        "page-index": directives.nonnegative_int,
        "page-name": directives.unchanged,
        "transparency": boolean_spec,
        "export-scale": directives.positive_int,
        "export-width": directives.positive_int,
        "export-height": directives.positive_int,
        "layer-selection": directives.unchanged,
    }

    def run(self) -> List[Node]:
        nodes = super().run()
        for node in traverse(nodes):
            if isinstance(node, docutils_image):
                image = node
                break
        image["classes"].append("drawio")
        return nodes


class DrawIOImage(DrawIOBase, Image):
    option_spec = Image.option_spec.copy()
    option_spec.update(DrawIOBase.option_spec)


class DrawIOFigure(DrawIOBase, Figure):
    option_spec = Figure.option_spec.copy()
    option_spec.update(DrawIOBase.option_spec)


def _detect_drawio_confluence_caps(app: Sphinx) -> tuple[str | None, bool]:
    try:
        from doxtr_theme_core.confluence import detect_confluence_capabilities

        caps = detect_confluence_capabilities(app)
        return caps.drawio_macro, caps.supports_svg
    except ImportError:
        cfg = app.config
        plugins = getattr(cfg, "doxtr_confluence_plugins", None) or {}
        val = plugins.get("drawio") if isinstance(plugins, dict) else None
        macro = (
            "drawio"
            if val is True
            else (str(val).strip() if isinstance(val, str) and val.strip() else None)
        )
        raw_svg = getattr(cfg, "doxtr_confluence_svg", "auto")
        if isinstance(raw_svg, bool):
            supports_svg = raw_svg
        elif isinstance(raw_svg, str) and raw_svg.strip().lower() in {"true", "1", "yes", "svg"}:
            supports_svg = True
        elif isinstance(raw_svg, str) and raw_svg.strip().lower() in {"false", "0", "no", "png", "none"}:
            supports_svg = False
        else:
            editor = str(getattr(cfg, "confluence_editor", "") or "").lower()
            is_cloud = bool(getattr(cfg, "confluence_cloud", False))
            supports_svg = editor != "v2" and not is_cloud
        return macro, supports_svg


def _build_drawio_macro(
    diagram_name: str,
    *,
    display_name: str,
    macro_name: str = "drawio",
    page_index: Any = None,
    page_name: Any = None,
) -> str:
    try:
        from doxtr_theme_core.confluence import build_drawio_confluence_macro

        return build_drawio_confluence_macro(
            diagram_name,
            display_name=display_name,
            macro_name=macro_name,
            page_index=page_index,
            page_name=page_name,
        )
    except ImportError:
        safe_macro = xml_escape(macro_name or "drawio", {'"': "&quot;"})
        params = [
            f'<ac:parameter ac:name="diagramName">{xml_escape(diagram_name)}</ac:parameter>',
            f'<ac:parameter ac:name="diagramDisplayName">{xml_escape(display_name)}</ac:parameter>',
            '<ac:parameter ac:name="simple">0</ac:parameter>',
            '<ac:parameter ac:name="lbox">1</ac:parameter>',
        ]
        if page_name:
            params.append(f'<ac:parameter ac:name="pageName">{xml_escape(str(page_name))}</ac:parameter>')
        elif page_index is not None:
            params.append(f'<ac:parameter ac:name="pageIndex">{int(page_index)}</ac:parameter>')
        return (
            f'<ac:structured-macro ac:name="{safe_macro}" ac:schema-version="1">'
            f"{''.join(params)}"
            "</ac:structured-macro>"
        )


class DrawIOConfluencePostTransform(SphinxPostTransform):
    """Export ``.drawio`` source attachments/macros or SVG to Confluence before rasterization."""

    default_priority = 150
    builders = ("confluence", "singleconfluence")

    def run(self, **kwargs: Any) -> None:
        mode = str(getattr(self.config, "drawio_confluence_mode", "auto") or "auto").strip().lower()
        macro_cfg = str(getattr(self.config, "drawio_confluence_macro", "drawio") or "drawio")
        detected_macro, supports_svg = _detect_drawio_confluence_caps(self.app)
        builder = getattr(self.app, "builder", None)
        explicit_builder_fmt = (
            getattr(self.config, "drawio_builder_export_format", {}) or {}
        ).get(getattr(builder, "name", "confluence"))

        for node in list(self.document.findall(docutils_image)):
            if "drawio" not in node.get("classes", []):
                continue

            use_macro = mode == "macro" or (mode == "auto" and detected_macro is not None)
            if use_macro:
                candidates = node.get("candidates") or {}
                src_uri = (
                    candidates.get("application/x-drawio")
                    or candidates.get("*")
                    or node.get("uri")
                )
                if not src_uri:
                    continue
                src_path = Path(self.app.srcdir) / str(src_uri)
                if not src_path.is_file():
                    continue
                assets = getattr(builder, "assets", None)
                if assets is None or not callable(getattr(assets, "add", None)):
                    continue
                attachment_key, _ = assets.add(str(src_path), self.env.docname)
                macro_xml = _build_drawio_macro(
                    str(attachment_key),
                    display_name=src_path.name,
                    macro_name=detected_macro or macro_cfg,
                    page_index=node.get("page-index"),
                    page_name=node.get("page-name"),
                )
                node.replace_self(nodes.raw("", macro_xml, format="confluence_storage"))
                continue

            if mode == "svg" or (
                mode == "auto"
                and supports_svg
                and not node.get("format")
                and not explicit_builder_fmt
            ):
                node["format"] = "svg"
            elif mode == "png" and not node.get("format"):
                node["format"] = "png"


OPTIONAL_UNIQUES = {
    "export-height": "height",
    "export-width": "width",
}


class DrawIOConverter(ImageConverter):
    conversion_rules = [
        # automatic conversion based on the builder's supported image types
        ("application/x-drawio", "image/png"),
        ("application/x-drawio", "image/jpeg"),
        ("application/x-drawio", "image/svg+xml"),
        ("application/x-drawio", "application/pdf"),
        # when the export format is explicitly defined
        ("application/x-drawio-png", "image/png"),
        ("application/x-drawio-jpg", "image/jpeg"),
        ("application/x-drawio-svg", "image/svg+xml"),
        ("application/x-drawio-pdf", "application/pdf"),
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        format = self.config.drawio_builder_export_format.get(self.app.builder.name)

        self._default_export_format = is_valid_format(format, self.app.builder)

    @property
    def imagedir(self) -> str:
        return os.path.join(self.app.doctreedir, "drawio")

    def is_available(self) -> bool:
        """Confirms the converter is available or not."""
        return True

    def guess_mimetypes(self, node: nodes.image) -> List[str]:
        if "drawio" in node["classes"]:
            node_format = is_valid_format(node.get("format"), self.app.builder)
            format = node_format or self._default_export_format
            extra = f"-{format}" if format else ""
            return ["application/x-drawio" + extra]
        else:
            return []

    def handle(self, node: nodes.image) -> None:
        """Render drawio file into an output image file (light, dark, or dual)."""
        _from, _to = self.get_conversion_rule(node)

        if _from in node["candidates"]:
            srcpath = node["candidates"][_from]
        else:
            srcpath = node["candidates"]["*"]

        abs_srcpath = Path(self.app.srcdir) / srcpath
        if not os.path.exists(abs_srcpath):
            return

        options = node.attributes
        out_filename = get_filename_for(srcpath, _to)

        try:
            from doxtr_theme_core import (
                find_dark_source_sibling,
                is_dark_mode_active,
                mark_image_dark_ready,
                mark_image_native_handled,
                register_native_image_pair,
                should_emit_dual_theme_images,
            )
        except ImportError:
            find_dark_source_sibling = None  # type: ignore[assignment]
            is_dark_mode_active = None  # type: ignore[assignment]
            mark_image_dark_ready = None  # type: ignore[assignment]
            mark_image_native_handled = None  # type: ignore[assignment]
            register_native_image_pair = None  # type: ignore[assignment]
            should_emit_dual_theme_images = None  # type: ignore[assignment]

        dark_sibling = (
            find_dark_source_sibling(abs_srcpath)
            if find_dark_source_sibling is not None
            else None
        )

        config = self.app.config
        builder = self.app.builder
        dual_mode = bool(
            should_emit_dual_theme_images is not None
            and should_emit_dual_theme_images(
                builder, config, classes=node.get("classes", ())
            )
        )
        single_dark = bool(
            not dual_mode
            and is_dark_mode_active is not None
            and is_dark_mode_active(config)
        )

        if dual_mode:
            light_dest = str(
                self._drawio_export(abs_srcpath, options, out_filename, theme="light")
            )
            out_p = Path(out_filename)
            dark_out_filename = str(out_p.with_name(f"{out_p.stem}_dark{out_p.suffix}"))
            if dark_sibling is not None and dark_sibling.is_file():
                dark_dest = str(
                    self._drawio_export(dark_sibling, options, dark_out_filename, theme=None)
                )
                try:
                    dark_rel = str(dark_sibling.relative_to(Path(self.app.srcdir)))
                except ValueError:
                    dark_rel = str(srcpath)
            else:
                dark_dest = str(
                    self._drawio_export(abs_srcpath, options, dark_out_filename, theme="dark")
                )
                dark_rel = srcpath

            if "*" in node["candidates"]:
                node["candidates"]["*"] = light_dest
            else:
                node["candidates"][_to] = light_dest
            node["uri"] = light_dest
            self.env.original_image_uri[light_dest] = srcpath
            self.env.images.add_file(self.env.docname, light_dest)

            self.env.original_image_uri[dark_dest] = dark_rel
            self.env.images.add_file(self.env.docname, dark_dest)
            if hasattr(builder, "images") and isinstance(builder.images, dict):
                builder.images[dark_dest] = Path(dark_dest).name

            if register_native_image_pair is not None:
                register_native_image_pair(
                    self.app, Path(light_dest).name, Path(dark_dest).name
                )
            return

        if single_dark:
            if dark_sibling is not None and dark_sibling.is_file():
                destpath = str(
                    self._drawio_export(dark_sibling, options, out_filename, theme=None)
                )
            else:
                destpath = str(
                    self._drawio_export(abs_srcpath, options, out_filename, theme="dark")
                )
            if "*" in node["candidates"]:
                node["candidates"]["*"] = destpath
            else:
                node["candidates"][_to] = destpath
            node["uri"] = destpath
            self.env.original_image_uri[destpath] = srcpath
            self.env.images.add_file(self.env.docname, destpath)
            if mark_image_dark_ready is not None:
                mark_image_dark_ready(self.app, Path(destpath).name)
            if mark_image_native_handled is not None:
                mark_image_native_handled(self.app, Path(destpath).name)
            return

        destpath = str(
            self._drawio_export(abs_srcpath, options, out_filename, theme="light")
        )
        if "*" in node["candidates"]:
            node["candidates"]["*"] = destpath
        else:
            node["candidates"][_to] = destpath
        node["uri"] = destpath

        self.env.original_image_uri[destpath] = srcpath
        self.env.images.add_file(self.env.docname, destpath)
        if mark_image_native_handled is not None:
            mark_image_native_handled(self.app, Path(destpath).name)

    @staticmethod
    def page_name_to_index(input_abspath: str, name: str):
        if name is None:
            return None

        for index, diagram in enumerate(ET.parse(input_abspath).getroot()):
            if diagram.tag != "diagram":
                continue
            if diagram.attrib["name"] == name:
                return index

        raise DrawIOError(f"draw.io file {input_abspath} has no diagram named: {name}")

    @staticmethod
    def num_pages_in_file(input_abspath: Path) -> int:
        # Each diagram/page is a direct child of the root element
        return len(ET.parse(input_abspath).getroot())

    def _drawio_export(
        self,
        input_abspath,
        options,
        out_filename,
        *,
        theme: Optional[str] = None,
    ):
        builder = self.app.builder
        try:
            input_relpath = input_abspath.relative_to(builder.srcdir)
        except ValueError:
            input_relpath = Path(input_abspath.name)
        input_stem = input_abspath.stem

        page_name = options.get("page-name", None)
        page_index = options.get("page-index", None)
        if page_name is not None and page_index is not None:
            raise DrawIOError("page-name & page-index cannot coexist")

        if page_name:
            page_index = self.page_name_to_index(input_abspath, page_name)
        elif page_index:
            max_index = self.num_pages_in_file(input_abspath) - 1
            if page_index > max_index:
                logger.warning(
                    f"selected page {page_index} is out of range [0,{max_index}]"
                )
        elif page_index is None:
            page_index = 0

        # draw.io v27.0.2+ uses 1-based page indexing (was 0-based before)
        page_index = str(page_index + 1)

        scale = str(
            options.get("export-scale", builder.config.drawio_default_export_scale)
            / 100
        )
        if "transparency" in options:
            transparent = options["transparency"]
        else:
            raw_cfg = getattr(builder.config, "_raw_config", None) or {}
            overrides = getattr(builder.config, "_overrides", None) or {}
            global_trans = getattr(builder.config, "doxtr_image_transparent", None)
            if (
                global_trans is False
                and "drawio_default_transparency" not in raw_cfg
                and "drawio_default_transparency" not in overrides
            ):
                transparent = False
            else:
                transparent = builder.config.drawio_default_transparency
        layer_selection = options.get("layer-selection", None)
        disable_verbose_electron = builder.config.drawio_disable_verbose_electron
        disable_dev_shm_usage = builder.config.drawio_disable_dev_shm_usage
        disable_gpu = builder.config.drawio_disable_gpu
        no_sandbox = builder.config.drawio_no_sandbox

        # Any directive options which would change the output file would go here
        unique_values = (
            # This ensures that the same file hash is generated no matter the build directory
            # Mainly useful for pytest, as it creates a new build directory every time
            str(input_relpath),
            page_index,
            str(layer_selection) if layer_selection else "",
            scale,
            "true" if transparent else "false",
            str(theme or ""),
            *[str(options.get(option)) for option in OPTIONAL_UNIQUES],
        )
        hash_key = "\n".join(unique_values)
        sha_key = sha1(hash_key.encode()).hexdigest()
        export_abspath = Path(self.imagedir) / sha_key / out_filename
        export_abspath.parent.mkdir(parents=True, exist_ok=True)
        export_relpath = export_abspath.relative_to(builder.doctreedir)
        output_format = export_abspath.suffix[1:]

        if (
            export_abspath.exists()
            and export_abspath.stat().st_mtime > input_abspath.stat().st_mtime
        ):
            return export_abspath

        drawio_in_path = shutil.which("drawio")
        draw_dot_io_in_path = shutil.which("draw.io")
        WINDOWS_PATH = r"C:\Program Files\draw.io\draw.io.exe"
        MACOS_PATH = "/Applications/draw.io.app/Contents/MacOS/draw.io"
        LINUX_PATH = "/opt/drawio/drawio"
        LINUX_OLD_PATH = "/opt/draw.io/drawio"

        if builder.config.drawio_binary_path:
            binary_path = builder.config.drawio_binary_path
        elif drawio_in_path:
            binary_path = drawio_in_path
        elif draw_dot_io_in_path:
            binary_path = draw_dot_io_in_path
        elif platform.system() == "Windows" and os.path.isfile(WINDOWS_PATH):
            binary_path = WINDOWS_PATH
        elif platform.system() == "Darwin" and os.path.isfile(MACOS_PATH):
            binary_path = MACOS_PATH
        elif platform.system() == "Linux" and os.path.isfile(LINUX_PATH):
            binary_path = LINUX_PATH
        elif platform.system() == "Linux" and os.path.isfile(LINUX_OLD_PATH):
            binary_path = LINUX_OLD_PATH
        else:
            raise DrawIOError("No drawio executable found")

        scale_args = ["--scale", scale]
        if output_format == "pdf" and float(scale) == 1.0:
            # https://github.com/jgraph/drawio-desktop/issues/344 workaround
            # This is fixed now, but is left in for backwards compat.
            scale_args.clear()

        extra_args = []
        for option, drawio_arg in OPTIONAL_UNIQUES.items():
            if option in options:
                value = options[option]
                extra_args.append(f"--{drawio_arg}")
                extra_args.append(str(value))

        if transparent:
            extra_args.append("--transparent")

        if theme in {"light", "dark"} and _drawio_supports_theme_flag(
            binary_path, builder.config
        ):
            extra_args.extend(["--theme", theme])

        if layer_selection:
            extra_args.append("--layers")
            extra_args.append(layer_selection)

        drawio_args = [
            binary_path,
            "--export",
            "--crop",
            "--page-index",
            page_index,
            *scale_args,
            *extra_args,
            "--format",
            output_format,
            "--output",
            str(export_abspath),
            str(input_abspath),
        ]

        if not disable_verbose_electron:
            drawio_args.append("--enable-logging")

        if disable_dev_shm_usage:
            drawio_args.append("--disable-dev-shm-usage")

        if disable_gpu:
            drawio_args.append("--disable-gpu")
            drawio_args.append("--disable-software-rasterizer")
            drawio_args.append("--disable-features=DefaultPassthroughCommandDecoder")

        if no_sandbox:
            # This may be needed for docker support, and it has to be the last argument to work.
            drawio_args.append("--no-sandbox")

        new_env = os.environ.copy()
        if builder.config._display:
            new_env["DISPLAY"] = f":{builder.config._display}"

        # This environment variable prevents the drawio application from starting.
        # This is automatically set within certain Visual Studio Code contexts,
        # such as for the reStructuredText (sphinx) preview.
        new_env.pop("ELECTRON_RUN_AS_NODE", None)

        logger.info(f"(drawio) '{input_relpath}' -> '{export_relpath}'")
        try:
            ret = subprocess.run(
                drawio_args, stderr=PIPE, stdout=PIPE, check=True, env=new_env
            )
        except OSError as exc:
            raise DrawIOError(
                "draw.io ({args}) exited with error:\n{exc}".format(
                    args=" ".join(drawio_args), exc=exc
                )
            )
        except subprocess.CalledProcessError as exc:
            raise DrawIOError(
                "draw.io ({args}) exited with error:\n[stderr]\n{stderr}"
                "\n[stdout]\n{stdout}\n[returncode]\n{returncode}".format(
                    args=" ".join(drawio_args),
                    stderr=exc.stderr,
                    stdout=exc.stdout,
                    returncode=exc.returncode,
                )
            )
        if not export_abspath.exists():
            raise DrawIOError(
                "draw.io ({args}) did not produce an output file:"
                "\n[stderr]\n{stderr}\n[stdout]\n{stdout}".format(
                    args=" ".join(drawio_args), stderr=ret.stderr, stdout=ret.stdout
                )
            )
        return export_abspath


def on_config_inited(app: Sphinx, config: Config) -> None:
    if is_headless(config):
        logger.info("running in headless mode, starting Xvfb")
        with TemporaryFile() as fp:
            fd = fp.fileno()
            xvfb = Popen(
                ["Xvfb", "-displayfd", str(fd), "-screen", "0", "1280x768x16"],
                pass_fds=(fd,),
                stdout=PIPE,
                stderr=PIPE,
            )
            if xvfb.poll() is not None:
                raise OSError(
                    f"Failed to start Xvfb process"
                    "\n[stdout]\n{}\n[stderr]{*xvfb.communicate()}"
                )
            while fp.tell() == 0:
                sleep(0.01)  # wait for Xvfb to start up
            fp.seek(0)
            config._xvfb = xvfb
            config._display = fp.read().decode("ascii").strip()
        logger.info(f"Xvfb is running on display :{config._display}")
    else:
        logger.info("running in non-headless mode, not starting Xvfb")
        config._xvfb = None
        config._display = None


def on_build_finished(app: Sphinx, exc: Exception) -> None:
    if app.builder.format == 'html' and exc is None:
        this_file_path = os.path.dirname(os.path.realpath(__file__))
        src = os.path.join(this_file_path, "drawio.css")
        dst = os.path.join(app.outdir, "_static")
        copy_asset(src, dst)

    if app.config._xvfb:
        app.config._xvfb.terminate()
        stdout, stderr = app.config._xvfb.communicate()
        if app.config._xvfb.poll() != 0:
            raise OSError(
                f"Encountered an issue while terminating Xvfb"
                "\n[stdout]\n{stdout}\n[stderr]{stderr}"
            )


def setup(app: Sphinx) -> Dict[str, Any]:
    app.add_post_transform(DrawIOConverter)
    app.add_directive("drawio-image", DrawIOImage)
    app.add_directive("drawio-figure", DrawIOFigure)
    app.add_config_value("drawio_builder_export_format", {}, "html", dict)
    app.add_config_value("drawio_default_export_scale", 100, "html")
    # noinspection PyTypeChecker
    app.add_config_value(
        "drawio_default_transparency", True, "html", ENUM(True, False)
    )
    app.add_config_value("drawio_binary_path", None, "html")
    # noinspection PyTypeChecker
    app.add_config_value("drawio_headless", "auto", "html", ENUM("auto", True, False))
    # noinspection PyTypeChecker
    app.add_config_value(
        "drawio_disable_verbose_electron", False, "html", ENUM(True, False)
    )
    app.add_config_value(
        "drawio_disable_dev_shm_usage", False, "html", ENUM(True, False)
    )
    app.add_config_value("drawio_disable_gpu", False, "html", ENUM(True, False))
    app.add_config_value("drawio_no_sandbox", False, "html", ENUM(True, False))
    app.add_config_value(
        "drawio_confluence_mode",
        "auto",
        "env",
        ENUM("auto", "macro", "svg", "png"),
    )
    app.add_config_value("drawio_confluence_macro", "drawio", "env")
    app.add_post_transform(DrawIOConfluencePostTransform)

    # Add CSS file to the HTML static path for add_css_file
    app.connect("build-finished", on_build_finished)
    app.connect("config-inited", on_config_inited)
    app.add_css_file("drawio.css")

    return {"version": __version__, "parallel_read_safe": True}
