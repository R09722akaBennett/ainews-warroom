#!/usr/bin/env bash
# 從網站資料 JSON 重建讀取 API 的索引。由 pipeline/site-data.sh 在各 exporter 跑完後呼叫，
# 也可以手動執行。索引是原子替換的，API 不用重啟。
#
# 用法：reindex.sh [<src/data 目錄>]   預設 ~/ainews-warroom/src/data
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
DATA_DIR="$(cd "${1:-$HOME/ainews-warroom/src/data}" && pwd)"
cd "$(cd "$(dirname "$0")/.." && pwd)"
exec uv run --no-sync python -m warroom_api reindex --data-dir "$DATA_DIR"
