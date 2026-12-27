#!/usr/bin/env bash
# 依頼書 tasks/<name>.md を Codex に渡して非対話で実行する。
#   tools/run_codex.sh <name> [effort]
# 出力：logs/<name>.log（全経過）、logs/<name>.last.md（最終メッセージ）
set -uo pipefail
cd "$(dirname "$0")/.."
name="$1"; effort="${2:-high}"
[ -f "tasks/$name.md" ] || { echo "no such task: tasks/$name.md" >&2; exit 2; }
start=$(date -u +%FT%TZ)
codex exec --sandbox workspace-write -c sandbox_workspace_write.network_access=true \
  --effort "$effort" --color never -C "$PWD" -o "logs/$name.last.md" - < "tasks/$name.md" > "logs/$name.log" 2>&1
rc=$?
echo "task=$name rc=$rc start=$start end=$(date -u +%FT%TZ) tokens=$(grep -A1 '^tokens used' "logs/$name.log" | tail -1)"
exit $rc
