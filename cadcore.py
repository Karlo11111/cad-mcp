"""cadcore: keeps DXF docs in memory, spatial grid index, fast windowed render.
Used by server.py (MCP) and usable directly from Python for tests."""
import io, os, sys, math, time, contextlib, traceback, subprocess, shutil, tempfile
from collections import defaultdict
import ezdxf
from ezdxf import bbox as ebbox
from ezdxf.math import BoundingBox2d
from ezdxf.addons.drawing import RenderContext, Frontend, layout
from ezdxf.addons.drawing.config import Configuration, BackgroundPolicy, ColorPolicy
from ezdxf.addons.drawing.pymupdf import PyMuPdfBackend

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))  # project root
INPUT = os.path.join(ROOT, "input")
CELL = 1000.0
CFG = Configuration(background_policy=BackgroundPolicy.WHITE,
                    color_policy=ColorPolicy.COLOR, lineweight_scaling=0.3)
ODA = "/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter"


def _abs(p):
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def _guard_write(path):
    a = os.path.realpath(_abs(path))
    if a.startswith(os.path.realpath(INPUT) + os.sep):
        raise PermissionError("refusing to write into input/ (read-only originals)")
    return a


class Doc:
    def __init__(self, path):
        self.path = _abs(path)
        t = time.time()
        self.doc = ezdxf.readfile(self.path)
        self.load_s = time.time() - t
        self.msp = self.doc.modelspace()
        self.build_index()

    # ---------- spatial index ----------
    def _ext(self, e):
        t = e.dxftype()
        try:
            if t == "LINE":
                s, d = e.dxf.start, e.dxf.end
                return min(s.x, d.x), min(s.y, d.y), max(s.x, d.x), max(s.y, d.y)
            if t == "LWPOLYLINE":
                p = e.get_points("xy")
                xs = [q[0] for q in p]; ys = [q[1] for q in p]
                return min(xs), min(ys), max(xs), max(ys)
            if t in ("CIRCLE", "ARC"):
                c, r = e.dxf.center, e.dxf.radius
                return c.x - r, c.y - r, c.x + r, c.y + r
            if t == "POINT":
                p = e.dxf.location
                return p.x, p.y, p.x, p.y
            if t in ("TEXT", "MTEXT"):
                p = e.dxf.insert
                h = e.dxf.get("height" if t == "TEXT" else "char_height", 0) or 0
                s = e.dxf.text
                w = max(len(l) for l in s.split("\\P")) * h * 0.8 if s else 0
                n = s.count("\\P") + 1
                return p.x - w, p.y - h * 1.5 * n, p.x + w, p.y + h * 1.5  # generous (alignment unknown)
            if t == "INSERT":
                b = self._blk_ext(e.dxf.name)
                if b is None:
                    p = e.dxf.insert
                    return p.x, p.y, p.x, p.y
                m = e.matrix44()
                pts = list(m.transform_vertices([(b[0], b[1], 0), (b[2], b[1], 0), (b[0], b[3], 0), (b[2], b[3], 0)]))
                xs = [q.x for q in pts]; ys = [q.y for q in pts]
                for a in e.attribs:
                    xs.append(a.dxf.insert.x); ys.append(a.dxf.insert.y)
                return min(xs), min(ys), max(xs), max(ys)
            b = ebbox.extents([e], fast=True, cache=self._bcache)
            if b.has_data:
                return b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y
        except Exception:
            pass
        return None

    def _blk_ext(self, name):
        if name not in self._bext:
            try:
                b = ebbox.extents(self.doc.blocks[name], fast=True, cache=self._bcache)
                self._bext[name] = (b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y) if b.has_data else None
            except Exception:
                self._bext[name] = None
        return self._bext[name]

    def build_index(self, blocks_changed=True):
        t = time.time()
        if blocks_changed or not hasattr(self, "_bext"):
            self._bcache = ebbox.Cache()
            self._bext = {}
        self.grid = defaultdict(list)
        self.ext = {}
        self.big = []  # huge entities, always candidates
        for e in self.msp:
            x = self._ext(e)
            if x is None:
                continue
            self.ext[e.dxf.handle] = x
            i0, j0 = int(x[0] // CELL), int(x[1] // CELL)
            i1, j1 = int(x[2] // CELL), int(x[3] // CELL)
            if (i1 - i0 + 1) * (j1 - j0 + 1) > 400:
                self.big.append(e)
                continue
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    self.grid[(i, j)].append(e)
        self.sheets = self._find_sheets()
        self.index_s = time.time() - t

    def in_window(self, x0, y0, x1, y1):
        seen, out = set(), []
        for i in range(int(x0 // CELL), int(x1 // CELL) + 1):
            for j in range(int(y0 // CELL), int(y1 // CELL) + 1):
                for e in self.grid.get((i, j), ()):
                    h = e.dxf.handle
                    if h in seen:
                        continue
                    seen.add(h)
                    a = self.ext[h]
                    if a[2] >= x0 and a[0] <= x1 and a[3] >= y0 and a[1] <= y1:
                        out.append(e)
        for e in self.big:
            a = self.ext[e.dxf.handle]
            if a[2] >= x0 and a[0] <= x1 and a[3] >= y0 and a[1] <= y1 and e.dxf.handle not in seen:
                out.append(e)
        return [e for e in out if e.is_alive]

    # ---------- project specific: sheet origins (same logic as scripts/rzoom.py) ----------
    def _find_sheets(self):
        S = {}
        for e in self.msp.query("INSERT"):
            n = e.dxf.name
            if n in ("0522-pr", "0522-k1", "0522-k2", "0522-krovna") and e.dxf.insert.x > 880000 and e.dxf.insert.y > 6000:
                S[("snaga" if e.dxf.insert.y > 9000 else "rasvjeta") + "-" + n[5:]] = (e.dxf.insert.x, e.dxf.insert.y)
        return S

    def to_world(self, sheet, x0, y0, x1, y1):
        if not sheet:
            return x0, y0, x1, y1
        ox, oy = self.sheets[sheet]
        return ox + x0, oy + y0, ox + x1, oy + y1

    # ---------- render ----------
    def render(self, out, x0, y0, x1, y1, sheet=None, px=1600, grid=50, title=None):
        """window in sheet-local cm if sheet given, else world. Writes PNG, returns (path, n_entities, seconds)."""
        t = time.time()
        wx0, wy0, wx1, wy1 = self.to_world(sheet, x0, y0, x1, y1)
        ents = self.in_window(wx0, wy0, wx1, wy1)
        W, H = wx1 - wx0, wy1 - wy0
        k = px / max(W, H)
        wpx, hpx = max(1, round(W * k)), max(1, round(H * k))
        be = PyMuPdfBackend()
        ctx = RenderContext(self.doc)
        ctx.set_current_layout(self.msp)
        fe = Frontend(ctx, be, config=CFG)
        fe.set_background("#ffffff")  # recorder defaults to black; WHITE policy also makes ACI 7 render black
        fe.draw_entities(ents)
        dpi = 96
        page = layout.Page(wpx / dpi * 25.4, hpx / dpi * 25.4, layout.Units.mm, layout.Margins.all(0))
        png = be.get_pixmap_bytes(page, fmt="png", dpi=dpi, alpha=True,
                                  render_box=BoundingBox2d([(wx0, wy0), (wx1, wy1)]),
                                  settings=layout.Settings(fit_page=True, max_stroke_width=0.002, min_stroke_width=0.05))
        from PIL import Image, ImageDraw
        im0 = Image.open(io.BytesIO(png)).convert("RGBA")
        im = Image.new("RGB", im0.size, (255, 255, 255))
        im.paste(im0, mask=im0.split()[3])
        sx, sy = im.width / W, im.height / H
        if grid:
            d = ImageDraw.Draw(im, "RGBA")
            lx0, ly0, lx1, ly1 = x0, y0, x1, y1
            ox = wx0 - lx0
            oy = wy0 - ly0
            g = int(grid)
            for gx in range(int(math.ceil(lx0 / g)) * g, int(lx1) + 1, g):
                X = (gx + ox - wx0) * sx
                major = gx % (2 * g) == 0
                d.line([(X, 0), (X, im.height)], fill=(255, 0, 0, 110 if major else 50), width=1)
                if major:
                    d.text((X + 2, im.height - 12), str(gx), fill=(255, 0, 0, 255))
            for gy in range(int(math.ceil(ly0 / g)) * g, int(ly1) + 1, g):
                Y = im.height - (gy + oy - wy0) * sy
                major = gy % (2 * g) == 0
                d.line([(0, Y), (im.width, Y)], fill=(0, 0, 255, 110 if major else 50), width=1)
                if major:
                    d.text((3, Y - 12), str(gy), fill=(0, 0, 255, 255))
        d = ImageDraw.Draw(im)
        d.text((5, 5), title or f"{sheet or 'world'} [{x0:g},{y0:g}]-[{x1:g},{y1:g}]", fill=(255, 0, 0))
        outp = _guard_write(out)
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        im.save(outp)
        return outp, len(ents), time.time() - t

    # ---------- query ----------
    def describe(self, e):
        t = e.dxftype()
        r = {"h": e.dxf.handle, "t": t, "layer": e.dxf.layer}
        x = self.ext.get(e.dxf.handle)
        if x:
            r["ext"] = [round(v, 1) for v in x]
        if t == "INSERT":
            r["block"] = e.dxf.name
            r["at"] = [round(e.dxf.insert.x, 1), round(e.dxf.insert.y, 1)]
            r["rot"] = round(e.dxf.rotation, 1)
            atts = {a.dxf.tag: a.dxf.text for a in e.attribs}
            if atts:
                r["att"] = atts
        elif t == "TEXT":
            r["text"] = e.dxf.text
        elif t == "MTEXT":
            r["text"] = e.plain_text()[:200]
        return r


class Session:
    def __init__(self):
        self.docs = {}
        self.last_ns = {}

    def get(self, alias):
        if alias not in self.docs:
            raise KeyError(f"no open doc '{alias}'. open: {list(self.docs)}")
        return self.docs[alias]

    def open(self, path, alias):
        self.docs[alias] = Doc(path)
        return self.docs[alias]

    def run(self, alias, code, reindex=True):
        """exec python with doc/msp/D (Doc)/S (session) in scope; reindex afterwards."""
        D = self.get(alias) if alias else None
        ns = {"ezdxf": ezdxf, "S": self, "D": D,
              "doc": D.doc if D else None, "msp": D.msp if D else None}
        buf = io.StringIO()
        t = time.time()
        sys.path.insert(0, os.path.join(ROOT, "work", "scripts"))
        old = os.getcwd()
        os.chdir(os.path.join(ROOT, "work"))
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                exec(compile(code, "<run>", "exec"), ns)
            ok = True
        except Exception:
            buf.write(traceback.format_exc())
            ok = False
        finally:
            os.chdir(old)
            sys.path.pop(0)
        self.last_ns = ns
        if D and reindex and ns.get("REINDEX", True):
            D.build_index(blocks_changed=ns.get("BLOCKS_CHANGED", False))
        return ok, buf.getvalue(), time.time() - t

    def save(self, alias, path, dwg=False, overwrite=False):
        D = self.get(alias)
        p = _guard_write(path)
        if not p.lower().endswith(".dxf"):
            raise ValueError("path must be .dxf")
        if os.path.exists(p) and not overwrite:
            raise FileExistsError(f"{p} exists; save a new version (_vNN) or pass overwrite=True")
        D.doc.saveas(p)
        res = {"dxf": p}
        if dwg:
            res["dwg"] = to_dwg(p)
        return res


def to_dwg(dxf_path, version="ACAD2018"):
    if not os.path.exists(ODA):
        raise FileNotFoundError("ODA File Converter not found in /Applications")
    src = tempfile.mkdtemp(prefix="oda_in_")
    dst = tempfile.mkdtemp(prefix="oda_out_")
    shutil.copy(dxf_path, src)
    subprocess.run([ODA, src, dst, version, "DWG", "0", "1", "*.DXF"], check=True, capture_output=True, timeout=600)
    name = os.path.splitext(os.path.basename(dxf_path))[0] + ".dwg"
    out = os.path.join(os.path.dirname(dxf_path), name)
    _guard_write(out)
    shutil.move(os.path.join(dst, name), out)
    shutil.rmtree(src, ignore_errors=True); shutil.rmtree(dst, ignore_errors=True)
    return out
