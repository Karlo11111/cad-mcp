#!/usr/bin/env bash
# Creates .venv, installs deps, registers the "cad" MCP server in Claude Code (user scope).
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
[ -x /Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter ] \
  || echo "WARNING: ODA File Converter not in /Applications (needed for DWG<->DXF). Get it from opendesign.com."
if command -v claude >/dev/null; then
  claude mcp remove cad -s user >/dev/null 2>&1 || true
  claude mcp add cad -s user -- "$DIR/.venv/bin/python" "$DIR/server.py"
  echo "Done. Restart Claude Code and check /mcp."
else
  echo "Claude Code CLI not found. Register manually:"
  echo "  claude mcp add cad -s user -- \"$DIR/.venv/bin/python\" \"$DIR/server.py\""
fi
