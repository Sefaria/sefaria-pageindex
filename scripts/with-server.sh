#!/usr/bin/env bash
# scripts/with-server.sh <port> <cmd>: start the search service in its own process group, wait up to 120 s for
# /health, run the command (with bash), then stop that process group and nothing else.
set -u
[ $# -ge 2 ] || { echo "usage: $0 <port> <cmd>" >&2; exit 2; }
port=$1
shift
repo=$(cd "$(dirname "$0")/.." && pwd)
health="http://localhost:$port/health"
if curl -s -o /dev/null --max-time 2 "$health"; then
    echo "with-server: something already answers on port $port" >&2
    exit 1
fi
cd "$repo" || exit 1
server=""
stop() {
    [ -n "$server" ] || return 0
    kill -TERM -- "-$server" 2>/dev/null
    for _ in $(seq 50); do
        kill -0 -- "-$server" 2>/dev/null || break
        sleep 0.1
    done
    kill -KILL -- "-$server" 2>/dev/null
    wait "$server" 2>/dev/null
    server=""
}
trap stop EXIT
trap 'exit 130' INT TERM
# in a script, a background job is not a group leader, so setsid keeps its pid and makes it the group's id
setsid uv run python -m spi.cli serve --port "$port" >&2 &
server=$!
deadline=$((SECONDS + 120))
until curl -sf -o /dev/null --max-time 2 "$health"; do
    kill -0 "$server" 2>/dev/null || { echo "with-server: the service stopped while starting" >&2; exit 1; }
    [ "$SECONDS" -lt "$deadline" ] || { echo "with-server: no /health after 120 s" >&2; exit 1; }
    sleep 0.3
done
bash -c "$*"
