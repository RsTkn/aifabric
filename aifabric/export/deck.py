"""Topology export: every network diagram to a multi-page PDF or a PowerPoint deck.

PDF  : one A3-landscape page per diagram, vector (CairoSVG draws each SVG into one shared cairo PDF surface).
PPTX : 16:9 slides, a title slide with the cluster summary, then one slide per diagram. Each picture carries the
       SVG itself (vector in PowerPoint 2016 / 365) with a high-resolution PNG fallback for other viewers.

Needs CairoSVG (and the system cairo library) and python-pptx; both are imported only when an export runs.
"""
from __future__ import annotations

import datetime
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from .svg import all_svgs

TITLES = {
    "backend": "Back-end scale-out fabric",
    "frontend": "Front-end / converged storage fabric",
    "storage": "Dedicated storage fabric",
    "oob": "Out-of-band management",
    "inband": "In-band management",
    "floorplan": "Hall floor plan",
}
ORDER = ["backend", "frontend", "storage", "oob", "inband", "floorplan"]
FONT = "Inter, Segoe UI, Helvetica, Arial, sans-serif"
INK, MUTED, LINE, ACCENT = "#1f2937", "#6b7280", "#e5e7eb", "#2563eb"


class ExportUnavailable(RuntimeError):
    """A library the export needs is not installed."""


def diagrams(d: Dict[str, Any], nets: Optional[List[str]] = None) -> List[Tuple[str, str, str]]:
    """[(key, title, svg)] in a fixed order, optionally limited to `nets`."""
    svgs = all_svgs(d)
    keys = [k for k in ORDER if k in svgs] + [k for k in svgs if k not in ORDER]
    if nets:
        keys = [k for k in keys if k in nets]
    return [(k, TITLES.get(k, k), svgs[k]) for k in keys]


def _esc(s: Any) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _size(svg: str) -> Tuple[float, float]:
    m = re.search(r'viewBox="\s*[-\d.]+[ ,]+[-\d.]+[ ,]+([\d.]+)[ ,]+([\d.]+)', svg)
    return (float(m.group(1)), float(m.group(2))) if m else (1400.0, 800.0)


def _summary_lines(d: Dict[str, Any]) -> List[str]:
    s, be = d["summary"], d["networks"]["backend"]
    out = ["%s · %s GPUs · %s %ss · %s compute racks" % (
        s["platform"], format(s["gpus"], ","), format(s["nodes"], ","),
        (d.get("platform") or {}).get("node_term") or "node", format(s["compute_racks"], ","))]
    if be.get("enabled"):
        out.append("Back-end: %d plane(s), %d-tier, %.1f Tb/s%s" % (
            s["backend_planes"], s["backend_tiers"], s["backend_bandwidth_tbps"],
            (" · " + be["nic_desc"]) if be.get("nic_desc") else ""))
    out.append("%s switches (%s) · %s optics · %s cables · %s network racks" % (
        format(s["switch_count"], ","), ", ".join("%s x%d" % kv for kv in s["switches_by_model"].items()),
        format(s["optics_total"], ","), format(s["cables_total"], ","), format(s["network_racks"], ",")))
    if d.get("view"):
        out.append("Phase view: %s (%s)" % (d["view"]["label"], "only what this phase adds"
                                            if d["view"].get("mode") == "only" else "installed through this phase"))
    return out


def _meta(d: Dict[str, Any]) -> Tuple[str, str]:
    p = d["config"]["project"]
    name = p.get("name") or "AI fabric design"
    sub = " · ".join(x for x in (p.get("customer"), p.get("author"), datetime.date.today().isoformat()) if x)
    return name, sub


# ------------------------------------------------------------------------------------------------ PDF
PAGE_W, PAGE_H = 1587.0, 1123.0      # A3 landscape at 96 px/in (CairoSVG: 1 px = 0.75 pt)


def _nest(svg: str, x: float, y: float, w: float, h: float) -> str:
    """Place a diagram SVG inside the page at (x, y, w, h), keeping its aspect ratio."""
    svg = re.sub(r"^\s*<\?xml[^>]*\?>", "", svg)
    head = re.match(r"\s*<svg\b[^>]*>", svg)
    tag = re.sub(r'\s(?:x|y|width|height|preserveAspectRatio)="[^"]*"', "", head.group(0))
    tag = tag[:-1] + ' x="%g" y="%g" width="%g" height="%g" preserveAspectRatio="xMidYMid meet">' % (x, y, w, h)
    return tag + svg[head.end():]


def _pdf_page(d: Dict[str, Any], title: str, body: str, page: int, pages: int) -> str:
    name, sub = _meta(d)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %g %g" width="%g" height="%g" font-family="%s">'
        '<rect width="100%%" height="100%%" fill="#fff"/>'
        '<rect x="0" y="0" width="%g" height="6" fill="%s"/>'
        '<text x="48" y="56" font-size="22" font-weight="700" fill="%s">%s</text>'
        '<text x="%g" y="56" font-size="14" fill="%s" text-anchor="end">%s</text>'
        '<line x1="48" y1="74" x2="%g" y2="74" stroke="%s"/>'
        '%s'
        '<line x1="48" y1="%g" x2="%g" y2="%g" stroke="%s"/>'
        '<text x="48" y="%g" font-size="12" fill="%s">AI Fabric Designer · %s</text>'
        '<text x="%g" y="%g" font-size="12" fill="%s" text-anchor="end">%d / %d</text></svg>' % (
            PAGE_W, PAGE_H, PAGE_W, PAGE_H, FONT, PAGE_W, ACCENT, INK, _esc(title), PAGE_W - 48, MUTED,
            _esc(name), PAGE_W - 48, LINE, body, PAGE_H - 50, PAGE_W - 48, PAGE_H - 50, LINE, PAGE_H - 28, MUTED,
            _esc(sub), PAGE_W - 48, PAGE_H - 28, MUTED, page, pages))


def _cover_body(d: Dict[str, Any], items: List[Tuple[str, str, str]]) -> str:
    name, _ = _meta(d)
    out = ['<text x="48" y="300" font-size="44" font-weight="700" fill="%s">%s</text>' % (INK, _esc(name)),
           '<text x="48" y="344" font-size="20" fill="%s">Network topology</text>' % MUTED]
    y = 420
    for line in _summary_lines(d):
        out.append('<text x="48" y="%d" font-size="18" fill="%s">%s</text>' % (y, INK, _esc(line)))
        y += 34
    y += 30
    out.append('<text x="48" y="%d" font-size="16" font-weight="700" fill="%s">Contents</text>' % (y, INK))
    for i, (_, t, _) in enumerate(items):
        y += 28
        out.append('<text x="48" y="%d" font-size="16" fill="%s">%d.  %s</text>' % (y, MUTED, i + 2, _esc(t)))
    return "".join(out)


def topology_pdf(d: Dict[str, Any], nets: Optional[List[str]] = None) -> bytes:
    try:
        import cairocffi
        from cairosvg.parser import Tree
        from cairosvg.surface import PDFSurface
    except (ImportError, OSError) as e:
        raise ExportUnavailable("PDF export needs CairoSVG and the cairo library (pip install CairoSVG): %s" % e)

    items = diagrams(d, nets)
    pages = [_pdf_page(d, "Network topology", _cover_body(d, items), 1, len(items) + 1)]
    for i, (_, title, svg) in enumerate(items):
        pages.append(_pdf_page(d, title, _nest(svg, 48, 96, PAGE_W - 96, PAGE_H - 170), i + 2, len(items) + 1))

    buf = io.BytesIO()
    shared = cairocffi.PDFSurface(buf, PAGE_W * 0.75, PAGE_H * 0.75)

    class _Page(PDFSurface):            # draw every page into the one shared multi-page surface
        def _create_surface(self, width, height):
            shared.set_size(width, height)
            return shared, width, height

    for page in pages:
        s = _Page(Tree(bytestring=page.encode()), None, 96)
        s.context.show_page()
    shared.finish()
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ PPTX
SVG_EXT = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
SVG_NS = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"


def _attach_svg(slide, pic, svg: str, n: int) -> None:
    """Add the vector SVG to a picture as an Office 2016 svgBlip; the PNG stays as the fallback."""
    from lxml import etree
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI

    pkg = slide.part.package
    part = Part(PackURI("/ppt/media/topology%d.svg" % n), "image/svg+xml", pkg, svg.encode())
    rid = slide.part.relate_to(part, RT.IMAGE)
    blip = pic._element.blipFill.find("{http://schemas.openxmlformats.org/drawingml/2006/main}blip")
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ext_lst = etree.SubElement(blip, "{%s}extLst" % a)
    ext = etree.SubElement(ext_lst, "{%s}ext" % a, uri=SVG_EXT)
    el = etree.SubElement(ext, "{%s}svgBlip" % SVG_NS, nsmap={"asvg": SVG_NS})
    el.set("{%s}embed" % r, rid)


def topology_pptx(d: Dict[str, Any], nets: Optional[List[str]] = None) -> bytes:
    try:
        import cairosvg
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.util import Emu, Inches, Pt
    except (ImportError, OSError) as e:
        raise ExportUnavailable("PowerPoint export needs python-pptx and CairoSVG (pip install python-pptx CairoSVG): %s"
                                % e)

    def rgb(h):
        return RGBColor.from_string(h.lstrip("#"))

    def text(slide, x, y, w, h, s, size, color=INK, bold=False):
        tb = slide.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = s
        p.font.size, p.font.bold, p.font.color.rgb = Pt(size), bold, rgb(color)
        return tf

    def bar(slide):
        s = slide.shapes.add_shape(1, 0, 0, prs.slide_width, Inches(0.08))
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(ACCENT)
        s.line.fill.background()

    name, sub = _meta(d)
    items = diagrams(d, nets)
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    blank = prs.slide_layouts[6]
    W, H = prs.slide_width, prs.slide_height

    cover = prs.slides.add_slide(blank)
    bar(cover)
    text(cover, Inches(0.7), Inches(2.0), W - Inches(1.4), Inches(1.0), name, 36, bold=True)
    text(cover, Inches(0.7), Inches(2.9), W - Inches(1.4), Inches(0.5), "Network topology", 20, MUTED)
    tf = text(cover, Inches(0.7), Inches(3.8), W - Inches(1.4), Inches(2.0), "", 14)
    for i, line in enumerate(_summary_lines(d)):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.font.size, p.font.color.rgb = Pt(14), rgb(INK)
        p.space_after = Pt(6)
    text(cover, Inches(0.7), H - Inches(0.8), W - Inches(1.4), Inches(0.4), "AI Fabric Designer · " + sub, 11,
         MUTED)

    for n, (_, title, svg) in enumerate(items):
        slide = prs.slides.add_slide(blank)
        bar(slide)
        text(slide, Inches(0.5), Inches(0.25), Inches(9), Inches(0.6), title, 24, bold=True)
        text(slide, Inches(9.3), Inches(0.35), Inches(3.53), Inches(0.4), name, 11, MUTED).paragraphs[0].alignment = 3
        sw, sh = _size(svg)
        box_x, box_y, box_w, box_h = Inches(0.4), Inches(1.0), W - Inches(0.8), H - Inches(1.35)
        k = min(box_w / sw, box_h / sh)
        pw, ph = int(sw * k), int(sh * k)
        png = cairosvg.svg2png(bytestring=svg.encode(), output_width=int(min(3200, sw * 2.5)))
        pic = slide.shapes.add_picture(io.BytesIO(png), Emu(box_x + (box_w - pw) // 2), Emu(box_y + (box_h - ph) // 2),
                                       Emu(pw), Emu(ph))
        _attach_svg(slide, pic, svg, n + 1)

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()
