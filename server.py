"""cad MCP server: DXF docs stay loaded in memory between calls.
Run: work/.venv/bin/python work/cadmcp/server.py   (stdio)"""
import os, sys, contextlib, time, json
sys.path.insert(0, os.path.dirname(__file__))
from mcp.server.mcpserver import MCPServer, Image
import cadcore, functools, traceback
from mcp.server.mcpserver.exceptions import ToolError

_server = MCPServer("cad")


class _M:
    """tool() wrapper: turn exceptions into readable ToolErrors."""
    def tool(self):
        def deco(f):
            @functools.wraps(f)
            def w(*a, **k):
                try:
                    return f(*a, **k)
                except Exception as e:
                    raise ToolError(f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
            return _server.tool()(w)
        return deco

    def run(self):
        _server.run()


mcp = _M()
S = cadcore.Session()


@contextlib.contextmanager
def _quiet():
    # stdout is the MCP channel: ezdxf warnings must not leak into it
    with contextlib.redirect_stdout(sys.stderr):
        yield


@mcp.tool()
def cad_open(path: str, alias: str = "main") -> str:
    """Load a DXF into memory (once, ~6-10 s for big files) and build the spatial index.
    path: relative to project root (e.g. work/v03_layout.dxf) or absolute."""
    with _quiet():
        D = S.open(path, alias)
    return json.dumps({"alias": alias, "path": D.path, "entities": len(D.msp), "load_s": round(D.load_s, 1),
                       "index_s": round(D.index_s, 1), "sheets": list(D.sheets)})


@mcp.tool()
def cad_status() -> str:
    """List open docs and their sheet keys (sheet origins usable in render/query)."""
    return json.dumps({a: {"path": D.path, "entities": len(D.msp),
                           "sheets": {k: [round(v[0], 1), round(v[1], 1)] for k, v in D.sheets.items()}}
                       for a, D in S.docs.items()})


@mcp.tool()
def cad_query(alias: str = "main", sheet: str = "", x0: float = None, y0: float = None, x1: float = None,
              y1: float = None, types: str = "", layer: str = "", block: str = "", text: str = "",
              limit: int = 200) -> str:
    """Find modelspace entities. Window (x0..y1) is sheet-local cm if `sheet` given, else world coords;
    omit window to search the whole modelspace. types: space-separated DXF types (e.g. "INSERT TEXT").
    layer/block/text: case-insensitive substring filters. Results include sheet-local coords if sheet given."""
    D = S.get(alias)
    with _quiet():
        if x0 is not None:
            ents = D.in_window(*D.to_world(sheet, x0, y0, x1, y1))
        else:
            ents = list(D.msp)
        T = set(types.upper().split())
        out = []
        for e in ents:
            if T and e.dxftype() not in T:
                continue
            if layer and layer.lower() not in e.dxf.layer.lower():
                continue
            if block and not (e.dxftype() == "INSERT" and block.lower() in e.dxf.name.lower()):
                continue
            if text:
                if e.dxftype() not in ("TEXT", "MTEXT") or text.lower() not in e.dxf.text.lower():
                    continue
            r = D.describe(e)
            if sheet and "at" in r:
                ox, oy = D.sheets[sheet]
                r["local"] = [round(r["at"][0] - ox, 1), round(r["at"][1] - oy, 1)]
            out.append(r)
    return json.dumps({"count": len(out), "items": out[:limit]}, ensure_ascii=False, default=float)


@mcp.tool()
def cad_render(x0: float, y0: float, x1: float, y1: float, sheet: str = "", alias: str = "main",
               px: int = 1600, grid: int = 50, out: str = "", title: str = "", show: bool = True):
    """Render a window to PNG (true AutoCAD colours, white background) with a labelled grid in the
    window's coords (sheet-local cm if `sheet`). grid=0 disables. Saved to `out` (default work/prev/_mcp.png).
    Returns the image when show=True."""
    D = S.get(alias)
    out = out or "work/prev/_mcp.png"
    with _quiet():
        p, n, s = D.render(out, x0, y0, x1, y1, sheet=sheet or None, px=px, grid=grid, title=title or None)
    info = f"{p} | {n} entities | {s:.2f}s"
    if show:
        return [info, Image(path=p)]
    return info


@mcp.tool()
def cad_run(code: str, alias: str = "main") -> str:
    """Execute Python against the in-memory doc. Names in scope: doc, msp, D (index/helpers: D.sheets,
    D.in_window, D.to_world, D.describe), S (session), ezdxf. cwd=work/, work/scripts importable.
    print() output is returned. Index is refreshed afterwards; set BLOCKS_CHANGED=True if you edited block
    definitions, REINDEX=False to skip. Changes stay in memory until cad_save."""
    D = S.docs.get(alias)
    nblk = len(D.doc.blocks) if D else 0
    ok, txt, secs = S.run(alias if D else None, code, reindex=False)
    if D:
        D.build_index(blocks_changed=S.last_ns.get("BLOCKS_CHANGED", False) or len(D.doc.blocks) != nblk) \
            if S.last_ns.get("REINDEX", True) else None
    return ("OK" if ok else "ERROR") + f" ({secs:.2f}s)\n" + txt[-20000:]


@mcp.tool()
def cad_save(path: str, alias: str = "main", dwg: bool = False, overwrite: bool = False) -> str:
    """Save the in-memory doc as DXF (never into input/, no overwrite unless overwrite=True).
    dwg=True also converts to DWG (ACAD2018) via ODA next to the DXF."""
    with _quiet():
        r = S.save(alias, path, dwg=dwg, overwrite=overwrite)
    return json.dumps(r)


@mcp.tool()
def cad_reload(alias: str = "main") -> str:
    """Discard in-memory changes: reload the doc from its file."""
    D = S.get(alias)
    with _quiet():
        D = S.open(D.path, alias)
    return f"reloaded {D.path} ({D.load_s + D.index_s:.1f}s)"


@mcp.tool()
def cad_close(alias: str = "main") -> str:
    """Free memory for a doc."""
    S.docs.pop(alias, None)
    return "closed"


if __name__ == "__main__":
    mcp.run()
