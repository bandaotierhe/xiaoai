"""零依赖 .pptx 生成器（只用 zipfile + 手写 OOXML）。

不做"能打开就行"的白底黑字：内置一套「小艾」版式——深色封面、章节页、要点页、图文页、金句页、
结尾页，16:9，中文字体微软雅黑，配色与强调条统一由主题控制。
不装 python-pptx，是为了不往 Strata / ComfyUI 任何一个包里写进第三方代码。
"""
from __future__ import annotations

import zipfile
from datetime import datetime
from datetime import timezone as _tz
from pathlib import Path
from xml.sax.saxutils import escape

SLIDE_W, SLIDE_H = 12192000, 6858000        # 16:9 EMU；914400 EMU = 1 in
IN = 914400
NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')

THEMES = {
    "xiaoai": {"ink": "12333B", "ink_deep": "0B2127", "ink_soft": "33474F", "accent": "2FB39A",
                 "accent2": "F2994A", "paper": "FFFFFF", "muted": "8A9BA0", "band": "0E2A33"},
    "ink_blue": {"ink": "17324D", "ink_deep": "0C1D2E", "ink_soft": "3A4E63", "accent": "3E7BFA",
                 "accent2": "F2C94C", "paper": "FFFFFF", "muted": "8B9AAC", "band": "12283F"},
    "warm_clay": {"ink": "3A2A24", "ink_deep": "241813", "ink_soft": "5C4A42", "accent": "C8683C",
                  "accent2": "E8B44A", "paper": "FFFDFA", "muted": "A6968E", "band": "2A1C16"},
}
FONT = "Microsoft YaHei"


def _x(v) -> int:
    return int(round(v * IN))


def _run(text, *, sz=1800, b=0, color="33474F", i=0, spc=None) -> str:
    extra = f' spc="{int(spc)}"' if spc else ""
    return (f'<a:r><a:rPr lang="zh-CN" altLang="en-US" sz="{sz}" b="{b}" i="{i}" dirty="0"{extra}>'
            f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            f'<a:latin typeface="{FONT}"/><a:ea typeface="{FONT}"/><a:cs typeface="{FONT}"/></a:rPr>'
            f'<a:t>{escape(str(text))}</a:t></a:r>')


def _para(runs, *, align="l", mar_l=0, indent=0, bullet=None, line_pct=115, space_before=0) -> str:
    inner = f'<a:lnSpc><a:spcPct val="{int(line_pct * 1000)}"/></a:lnSpc>'
    if space_before:
        inner += f'<a:spcBef><a:spcPts val="{int(space_before * 100)}"/></a:spcBef>'
    if bullet:
        inner += (f'<a:buSzPct val="55000"/><a:buClr><a:srgbClr val="{bullet}"/></a:buClr>'
                  '<a:buFont typeface="Arial"/><a:buChar char="●"/>')
    else:
        inner += "<a:buNone/>"
    return (f'<a:p><a:pPr algn="{align}" marL="{mar_l}" indent="{indent}">{inner}</a:pPr>'
            f'{runs if isinstance(runs, str) else "".join(runs)}</a:p>')


def _geom(radius=None) -> str:
    if radius is None:
        return '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
    return f'<a:prstGeom prst="roundRect"><a:avLst><a:gd name="adj" fmla="val {radius}"/></a:avLst></a:prstGeom>'


def shape_text(sid, x, y, w, h, paras, *, fill=None, anchor="t") -> str:
    fillxml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else "<a:noFill/>"
    body = "".join(paras) if not isinstance(paras, str) else paras
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="t{sid}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{_x(x)}" y="{_x(y)}"/><a:ext cx="{_x(w)}" cy="{_x(h)}"/></a:xfrm>'
            f'{_geom()}{fillxml}<a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="{anchor}">'
            f'<a:normAutofit/></a:bodyPr><a:lstStyle/>{body}</p:txBody></p:sp>')


def shape_rect(sid, x, y, w, h, color, *, alpha=None, radius=None) -> str:
    a = f'<a:alpha val="{int(alpha * 1000)}"/>' if alpha else ""
    fill = f'<a:solidFill><a:srgbClr val="{color}">{a}</a:srgbClr></a:solidFill>'
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="r{sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{_x(x)}" y="{_x(y)}"/><a:ext cx="{_x(w)}" cy="{_x(h)}"/></a:xfrm>'
            f'{_geom(radius)}{fill}<a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>')


def shape_pic(pid, x, y, w, h, rid) -> str:
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{pid}" name="p{pid}"/>'
            f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
            f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr><a:xfrm><a:off x="{_x(x)}" y="{_x(y)}"/><a:ext cx="{_x(w)}" cy="{_x(h)}"/></a:xfrm>'
            f'{_geom()}</p:spPr></p:pic>')


def _fit(path: Path, x, y, w, h, gap=0.10):
    """等比缩放、在盒子里居中。"""
    px = py = 1024
    try:
        from PIL import Image                                        # Strata 自带 runtime 里有 PIL
        with Image.open(path) as im:
            px, py = im.size
    except Exception:                                                # noqa: BLE001
        pass
    scale = min((w - gap * 2) / px, (h - gap * 2) / py)
    dw, dh = px * scale, py * scale
    return x + (w - dw) / 2, y + (h - dh) / 2, dw, dh


def _sptree(shapes: str) -> str:
    return ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>' + shapes)

RNS = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
CTP = "application/vnd.openxmlformats-officedocument.presentationml."
XMLH = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def _rels(items) -> str:
    return (f'{XMLH}<Relationships xmlns="{RNS}">' + "".join(items) + "</Relationships>")


def _rel(rid, kind, target) -> str:
    return f'<Relationship Id="{rid}" Type="{REL}{kind}" Target="{target}"/>'


class Deck:
    """结构化大纲 → 有设计的 pptx。调用方只填内容，版式与配色在这里。"""

    def __init__(self, title, subtitle="", company="", footer="", theme="xiaoai"):
        self.title, self.subtitle = title, subtitle
        self.company, self.footer_text = company, footer
        self.t = THEMES.get(theme, THEMES["xiaoai"])
        self.slides, self._sid = [], 1

    def _next(self):
        self._sid += 1
        return self._sid

    def _new(self):
        self.slides.append({"shapes": [], "media": []})
        return self.slides[-1]

    def _add(self, xml):
        self.slides[-1]["shapes"].append(xml)

    def _foot(self):
        t, n = self.t, len(self.slides)
        left = "  ·  ".join(x for x in [self.company, self.footer_text] if x)
        self._add(shape_text(self._next(), 1.0, 7.0, 9.6, 0.3,
                             [_para(_run(left, sz=900, color=t["muted"]))]))
        self._add(shape_text(self._next(), 11.1, 7.0, 1.2, 0.3,
                             [_para(_run(f"{n:02d}", sz=900, color=t["muted"]), align="r")]))

    def cover(self, subtitle="", meta=""):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["band"]))
        self._add(shape_rect(self._next(), 0, 4.95, 13.333, 2.55, t["ink_deep"], alpha=45000))
        self._add(shape_rect(self._next(), 1.0, 2.12, 1.5, 0.055, t["accent"]))
        self._add(shape_text(self._next(), 1.0, 2.5, 11.0, 1.9,
                             [_para(_run(self.title, sz=4600, b=1, color="FFFFFF"), line_pct=112)]))
        sub = subtitle or self.subtitle
        if sub:
            self._add(shape_text(self._next(), 1.0, 4.3, 10.6, 1.1,
                                 [_para(_run(sub, sz=1700, color="D7E3E4"), line_pct=132)]))
        foot = "  ·  ".join(x for x in [self.company, meta, datetime.now().strftime("%Y-%m")] if x)
        self._add(shape_text(self._next(), 1.0, 6.5, 11.0, 0.4,
                             [_para(_run(foot, sz=1100, color=t["muted"]))]))

    def toc(self, items):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["paper"]))
        self._add(shape_text(self._next(), 1.0, 0.8, 6.0, 0.8,
                             [_para(_run("目录", sz=3200, b=1, color=t["ink"]))]))
        self._add(shape_rect(self._next(), 1.02, 1.58, 0.9, 0.05, t["accent"]))
        half = max(1, (len(items) + 1) // 2)
        for i, item in enumerate(items):
            col, row = divmod(i, half)
            x, y = 1.0 + col * 6.0, 2.2 + row * 0.76
            self._add(shape_text(self._next(), x, y, 0.7, 0.5,
                                 [_para(_run(f"{i + 1:02d}", sz=1800, b=1, color=t["accent"]))]))
            self._add(shape_text(self._next(), x + 0.62, y + 0.05, 5.05, 0.62,
                                 [_para(_run(item, sz=1650, color=t["ink_soft"]), line_pct=118)]))

    def section(self, index, title, note=""):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["band"]))
        self._add(shape_rect(self._next(), 0, 0, 0.2, 7.5, t["accent"]))
        self._add(shape_text(self._next(), 1.15, 2.15, 3.2, 1.75,
                             [_para(_run(f"{int(index):02d}", sz=7000, b=1, color=t["accent"]))]))
        self._add(shape_text(self._next(), 1.2, 3.98, 10.8, 1.0,
                             [_para(_run(title, sz=3200, b=1, color="FFFFFF"))]))
        if note:
            self._add(shape_text(self._next(), 1.2, 4.9, 10.4, 1.0,
                                 [_para(_run(note, sz=1400, color="BFD2D3"), line_pct=130)]))

    def content(self, title, bullets, kicker=""):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["paper"]))
        self._add(shape_rect(self._next(), 0, 0, 13.333, 0.14, t["accent"]))
        if kicker:
            self._add(shape_text(self._next(), 1.0, 0.58, 10.0, 0.35,
                                 [_para(_run(kicker, sz=1100, b=1, color=t["accent"], spc=200))]))
        self._add(shape_text(self._next(), 1.0, 0.94, 11.4, 1.0,
                             [_para(_run(title, sz=3000, b=1, color=t["ink"]), line_pct=112)]))
        self._add(shape_rect(self._next(), 1.02, 1.98, 0.9, 0.05, t["accent"]))
        self._add(shape_text(self._next(), 1.05, 2.36, 11.25, 4.4, self._bullets(bullets)))
        self._foot()

    def content_image(self, title, bullets, image, kicker="", caption=""):
        t, sl = self.t, self._new()
        box = (7.25, 1.05, 5.0, 5.05)
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["paper"]))
        self._add(shape_rect(self._next(), 0, 0, 13.333, 0.14, t["accent"]))
        if kicker:
            self._add(shape_text(self._next(), 1.0, 0.58, 6.0, 0.35,
                                 [_para(_run(kicker, sz=1100, b=1, color=t["accent"], spc=200))]))
        self._add(shape_text(self._next(), 1.0, 0.94, 6.1, 1.0,
                             [_para(_run(title, sz=2700, b=1, color=t["ink"]), line_pct=112)]))
        self._add(shape_rect(self._next(), 1.02, 1.92, 0.9, 0.05, t["accent"]))
        self._add(shape_text(self._next(), 1.05, 2.28, 6.0, 4.5, self._bullets(bullets, 6)))
        self._add(shape_rect(self._next(), box[0] - 0.09, box[1] - 0.09, box[2] + 0.18, box[3] + 0.18,
                             "F2F6F6", radius=800))
        rid = f"rId{len(sl['media']) + 2}"
        sl["media"].append({"rid": rid, "path": Path(image), "box": box, "slot": f"@@{rid}@@"})
        self._add(f"@@{rid}@@")
        self._add(shape_text(self._next(), box[0], box[1] + box[3] + 0.2, box[2], 0.36,
                             [_para(_run(caption or Path(image).name, sz=1000, color=t["muted"]), align="ctr")]))
        self._foot()

    def quote(self, text, source=""):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, "F6F9F9"))
        self._add(shape_rect(self._next(), 1.0, 2.25, 0.12, 2.3, t["accent"]))
        self._add(shape_text(self._next(), 1.45, 2.3, 10.4, 2.35,
                             [_para(_run(text, sz=2500, b=1, color=t["ink"]), line_pct=134)]))
        if source:
            self._add(shape_text(self._next(), 1.45, 4.85, 10.4, 0.5,
                                 [_para(_run(source, sz=1200, color=t["muted"]))]))

    def closing(self, title="谢谢观看", note=""):
        t = self.t
        self._new()
        self._add(shape_rect(self._next(), 0, 0, 13.333, 7.5, t["band"]))
        self._add(shape_rect(self._next(), 5.92, 3.05, 1.5, 0.055, t["accent"]))
        self._add(shape_text(self._next(), 1.0, 3.3, 11.333, 1.2,
                             [_para(_run(title, sz=4400, b=1, color="FFFFFF"), align="ctr")]))
        if note:
            self._add(shape_text(self._next(), 1.0, 4.5, 11.333, 0.9,
                                 [_para(_run(note, sz=1400, color="BFD2D3"), align="ctr", line_pct=130)]))

    def _bullets(self, bullets, max_items=8):
        t, out = self.t, []
        for b in (bullets or [])[:max_items]:
            if isinstance(b, dict):
                head = str(b.get("title") or b.get("t") or "")
                out.append(_para(_run(head, sz=1900, b=1, color=t["ink"]), bullet=t["accent"],
                                 mar_l=274320, indent=-274320, space_before=7, line_pct=124))
                for s in (b.get("sub") or b.get("children") or [])[:3]:
                    out.append(_para(_run(s, sz=1450, color=t["ink_soft"]), mar_l=700000,
                                     indent=-228600, bullet=t["muted"], line_pct=126))
            else:
                out.append(_para(_run(b, sz=1850, color=t["ink_soft"]), bullet=t["accent"],
                                 mar_l=274320, indent=-274320, line_pct=130, space_before=7))
        return out

    def save(self, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        t, media, exts = self.t, [], set()
        for n, sl in enumerate(self.slides, 1):
            for m in sl["media"]:
                ext = (m["path"].suffix or ".png").lower().lstrip(".").replace("jpg", "jpeg")
                exts.add(ext)
                m["arc"] = f"ppt/media/s{n}_{m['rid']}.{ext}"
                media.append(m)
            shapes = "".join(sl["shapes"])
            for m in sl["media"]:
                x, y, w, h = _fit(m["path"], *m["box"])
                shapes = shapes.replace(m["slot"], shape_pic(self._next(), x, y, w, h, m["rid"]))
            sl["xml"] = shapes.replace("@@", "")
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", self._content_types(exts))
            z.writestr("_rels/.rels", _rels([_rel("rId1", "officeDocument", "ppt/presentation.xml"),
                                             _rel("rId2", "metadata/core-properties", "docProps/core.xml"),
                                             _rel("rId3", "extended-properties", "docProps/app.xml")]))
            z.writestr("docProps/core.xml",
                       f'{XMLH}<cp:coreProperties xmlns:cp="{RNS}/metadata/core-properties" '
                       'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                       'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                       f"<dc:title>{escape(self.title)}</dc:title><dc:creator>小艾</dc:creator>"
                       f"<cp:lastModifiedBy>小艾</cp:lastModifiedBy>"
                       f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
                       f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')
            z.writestr("docProps/app.xml",
                       f'{XMLH}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
                       'extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/'
                       f'docPropsVTypes"><Slides>{len(self.slides)}</Slides><Application>小艾</Application>'
                       f"<Company>{escape(self.company or '小艾')}</Company></Properties>")
            ids = "".join(f'<p:sldId id="{256 + i}" r:id="rId{10 + i}"/>' for i in range(len(self.slides)))
            z.writestr("ppt/presentation.xml",
                       f'{XMLH}<p:presentation {NS} saveSubsetFonts="1"><p:sldMasterIdLst>'
                       f'<p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                       f'<p:sldIdLst>{ids}</p:sldIdLst><p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}"/>'
                       '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
            pr = [_rel("rId1", "slideMaster", "slideMasters/slideMaster1.xml")]
            pr += [_rel(f"rId{10 + i}", "slide", f"slides/slide{i + 1}.xml") for i in range(len(self.slides))]
            z.writestr("ppt/_rels/presentation.xml.rels", _rels(pr))
            z.writestr("ppt/theme/theme1.xml", self._theme())
            z.writestr("ppt/slideMasters/slideMaster1.xml",
                       f'{XMLH}<p:sldMaster {NS}><p:cSld><p:bg><p:bgPr><a:solidFill>'
                       f'<a:srgbClr val="{t["paper"]}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
                       f'<p:spTree>{_sptree("")}</p:spTree></p:cSld>'
                       '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
                       'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" '
                       'folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/>'
                       "</p:sldLayoutIdLst><p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>"
                       "</p:sldMaster>")
            z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels",
                       _rels([_rel("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"),
                              _rel("rId2", "theme", "../theme/theme1.xml")]))
            z.writestr("ppt/slideLayouts/slideLayout1.xml",
                       f'{XMLH}<p:sldLayout {NS} type="blank" preserve="1"><p:cSld name="Blank">'
                       f'<p:spTree>{_sptree("")}</p:spTree></p:cSld>'
                       "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>")
            z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                       _rels([_rel("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
            for i, sl in enumerate(self.slides, 1):
                r = [_rel("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]
                r += [_rel(m["rid"], "image", f"../media/{Path(m['arc']).name}") for m in sl["media"]]
                z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", _rels(r))
                z.writestr(f"ppt/slides/slide{i}.xml",
                           f'{XMLH}<p:sld {NS}><p:cSld><p:spTree>{_sptree(sl["xml"])}</p:spTree></p:cSld>'
                           "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>")
            for m in media:
                if m["path"].is_file():
                    z.write(m["path"], m["arc"])
        return dest

    def _content_types(self, exts):
        d = "".join(f'<Default Extension="{e}" ContentType="image/{e}"/>' for e in sorted(exts | {"png", "jpeg"}))
        o = [f'<Override PartName="/ppt/presentation.xml" ContentType="{CTP}presentation.main+xml"/>',
             f'<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="{CTP}slideMaster+xml"/>',
             f'<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="{CTP}slideLayout+xml"/>',
             '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-'
             'officedocument.theme+xml"/>',
             '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.'
             'core-properties+xml"/>',
             '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.'
             'extended-properties+xml"/>']
        o += [f'<Override PartName="/ppt/slides/slide{i + 1}.xml" ContentType="{CTP}slide+xml"/>'
              for i in range(len(self.slides))]
        return (f'{XMLH}<Types xmlns="{RNS}/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                + d + "".join(o) + "</Types>")

    def _theme(self):
        t = self.t
        acc = [t["accent"], t["accent2"], "6C8EA8", "9B7EC8", "C8683C", "4A9B7F"]
        scheme = "".join(f'<a:accent{i + 1}><a:srgbClr val="{c}"/></a:accent{i + 1}>' for i, c in enumerate(acc))
        fonts = (f'<a:fontScheme name="X"><a:majorFont><a:latin typeface="{FONT}"/><a:ea typeface="{FONT}"/>'
                 f'<a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="{FONT}"/>'
                 f'<a:ea typeface="{FONT}"/><a:cs typeface=""/></a:minorFont></a:fontScheme>')
        fills = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>' * 3
        lines = ('<a:ln w="6350" cap="flat"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
                 '<a:prstDash val="solid"/></a:ln>') * 3
        effs = "<a:effectStyle><a:effectLst/></a:effectStyle>" * 3
        return (f'{XMLH}<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="X">'
                "<a:themeElements><a:clrScheme name=\"X\">"
                '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
                '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>' + scheme +
                '<a:hlink><a:srgbClr val="0563C1"/></a:hlink>'
                '<a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>' + fonts +
                f'<a:fmtScheme name="X"><a:fillStyleLst>{fills}</a:fillStyleLst>'
                f'<a:lnStyleLst>{lines}</a:lnStyleLst><a:effectStyleLst>{effs}</a:effectStyleLst>'
                f'<a:bgFillStyleLst>{fills}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')
