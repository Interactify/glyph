#!/bin/bash
# A scratch Glyph for one condition of the coordinator bench — its own port, database and GLYPH_HOME,
# so nothing of the person's own Glyph is read or written. Configure its model servers in its
# Settings once (the same for both conditions).
#   [PY=<python>] server.sh <checkout> <port> <data dir>
#   old:          a checkout of the commit this branch forked from (it still has the project lead
#                 and already has the honest run-end fixes), e.g.
#                 git -C <glyph-repo> worktree add --detach <dir> <commit>
#   coordinator:  this branch's checkout
set -e
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
[ -d /opt/homebrew/bin ] && export PATH=/opt/homebrew/bin:$PATH
CHECKOUT=$(cd "$1" && pwd); PORT=$2; DATA=$(mkdir -p "$3" && cd "$3" && pwd)
export GLYPH_PORT=$PORT GLYPH_DB=$DATA/glyph.db GLYPH_HOME=$DATA GLYPH_WORKSPACE=$DATA/ws
export GLYPH_SEARXNG_AUTOSTART=0 GLYPH_SEARCH_BROWSER_AUTOSTART=0 GLYPH_AGENT_BROWSER_AUTOSTART=0 GLYPH_AGENT_BROWSER=local
export PYTHONPATH=$CHECKOUT/backend
cd "$CHECKOUT/backend"
exec "${PY:-$REPO_ROOT/backend/.venv/bin/python}" -m glyph.server
