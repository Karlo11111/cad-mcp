# cad-mcp

MCP server for Claude Code that keeps DXF drawings loaded in memory (ezdxf) between calls.
It lets Claude open, query, edit, render and save CAD drawings without AutoCAD running.

## Tools
| Tool | What it does |
|---|---|
| `cad_open(path, alias)` | Load a DXF into memory |
| `cad_status()` | List loaded docs |
| `cad_query(...)` | List entities in a window / by filter |
| `cad_render(x0,y0,x1,y1, ...)` | Render a window to PNG (Claude can view it) |
| `cad_run(code, alias)` | Run Python against the loaded doc (`doc`, `msp`, ezdxf) |
| `cad_save(path, dwg=False)` | Save DXF; `dwg=True` also converts to DWG via ODA |
| `cad_reload` / `cad_close` | Reload from disk / unload |

## Requirements
- macOS (ODA path is hardcoded in `cadcore.py` → `ODA = ...`; change it for Windows/Linux)
- Python 3.10+
- [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) in `/Applications` (for DWG ↔ DXF)
- Claude Code

## Install
```bash
git clone https://github.com/Karlo11111/cad-mcp.git
cd cad-mcp
./setup.sh
```
Restart Claude Code, then run `/mcp` and check that `cad` is connected.

Manual alternative:
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
claude mcp add cad -s user -- "$PWD/.venv/bin/python" "$PWD/server.py"
```

## Notes
- Works on DXF only. To use a DWG, convert it with ODA first (or ask Claude to).
- `cadcore.Session._find_sheets` has project-specific sheet detection (block names `0522-*`).
  On other drawings it finds nothing, and you can pass world coordinates with `sheet=""`.
- `cad_run` executes arbitrary Python. Use it only with drawings and prompts you trust.
