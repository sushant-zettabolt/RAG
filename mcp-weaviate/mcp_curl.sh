#!/usr/bin/env bash
# Per-group MCP mounts: each group + public is its own single-tool server.
#   mcp_call "<mount>" "<tool>" "<X-Auth-Groups>" "<query>"
# e.g.  mcp_call UG1 UG1 UG1 "quarterly report"   # member -> results
#       mcp_call UG1 UG1 UG2 "quarterly report"   # wrong group -> [] (403 in cloud)
#       mcp_call public public "" "pricing"        # anonymous, no token
ROOT=http://localhost:8090/mcp
ACCEPT='Accept: application/json, text/event-stream'

mcp_call() {
  local mount="$1" tool="$2" groups="$3" query="$4"
  local base="$ROOT/$mount/" hdr=()
  [ -n "$groups" ] && hdr=(-H "X-Auth-Groups: $groups")
  # 1) initialize — grab the session id from the response headers
  local sid
  sid=$(curl -s -D - -o /dev/null "$base" -H "$ACCEPT" -H 'Content-Type: application/json' "${hdr[@]}" \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
    | tr -d '\r' | awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}')
  # 2) confirm initialized
  curl -s -o /dev/null "$base" -H "$ACCEPT" -H 'Content-Type: application/json' -H "Mcp-Session-Id: $sid" "${hdr[@]}" \
    -d '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}'
  # 3) call the tool (SSE reply -> pull the data: line)
  curl -s "$base" -H "$ACCEPT" -H 'Content-Type: application/json' -H "Mcp-Session-Id: $sid" "${hdr[@]}" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"$tool\",\"arguments\":{\"query\":\"$query\",\"k\":5}}}" \
    | grep '^data:' | sed 's/^data: //' | python3 -m json.tool
}
