#!/usr/bin/env bash
# 把讀取 API 部署到 bennett-hub 的 ~/warroom-api，安裝 systemd user 服務並重建索引。
set -euo pipefail

usage() {
  cat <<'EOF2'
用法：api/deploy/deploy.sh [--apply]

把目前 HEAD 的 api/ 同步到 bennett-hub 的 ~/warroom-api、安裝相依套件、安裝並（重新）啟動
systemd user 服務 warroom-api、重建索引。預設只做唯讀檢查並列出將要做的事，加 --apply 才會寫入。
工作目錄有未 commit 的改動，或 HEAD 不等於 origin/main 時拒絕部署。
不建立 token、不碰 Cloudflare Tunnel；那兩件事見 api/README.md。

環境變數：
  WARROOM_API_DEPLOY_HOST  SSH 主機別名，預設 bennett-hub
EOF2
}

APPLY=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

HOST="${WARROOM_API_DEPLOY_HOST:-bennett-hub}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

dirty="$(git status --porcelain)"
if [ -n "$dirty" ]; then
  echo "Working tree has uncommitted changes; deploy from a clean checkout." >&2
  exit 1
fi
git fetch -q origin
head="$(git rev-parse HEAD)"
main="$(git rev-parse origin/main)"
if [ "$head" != "$main" ]; then
  echo "HEAD ${head:0:7} is not origin/main ${main:0:7}; deploy only what is on origin/main." >&2
  exit 1
fi
REV="$(git rev-parse --short HEAD)"
# The tree hash of api/ tells whether this deploy changes the service at all, so a site-only
# deploy does not restart it.
TREE="$(git rev-parse HEAD:api)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
git archive HEAD api | tar -x -C "$WORK"

echo "==> Checking ${HOST} (read-only)"
ssh -o BatchMode=yes "$HOST" bash -s <<'EOF2'
set -euo pipefail
[ "$(loginctl show-user "$USER" -p Linger --value)" = yes ] \
  || { echo "Linger is off; user services would stop at logout" >&2; exit 1; }
[ -x "$HOME/.local/bin/uv" ] || { echo "uv not found at ~/.local/bin/uv" >&2; exit 1; }
[ -d "$HOME/ainews-warroom/src/data" ] || { echo "~/ainews-warroom/src/data not found" >&2; exit 1; }
echo "ok"
EOF2

CURRENT="$(ssh -o BatchMode=yes "$HOST" 'cat ~/warroom-api/.deployed-tree 2>/dev/null || true')"
if [ "$CURRENT" = "$TREE" ]; then
  echo "api/ is unchanged since the last deploy (${TREE:0:7}); nothing to do."
  exit 0
fi

step() {
  if [ "$APPLY" = 1 ]; then echo "==> $1"; else echo "[dry-run] Will $1"; fi
}

step "sync api/ at ${REV} to ${HOST}:~/warroom-api"
step "run uv sync (production dependencies only)"
step "install and restart the systemd user unit warroom-api"
step "rebuild the index from ~/ainews-warroom/src/data"
if [ "$APPLY" != 1 ]; then
  echo "[dry-run] Re-run with --apply to deploy."
  exit 0
fi

ssh -o BatchMode=yes "$HOST" 'mkdir -p ~/warroom-api ~/.config/systemd/user'
# The venv and the deployed-tree marker live on the host; --delete must not touch them.
rsync -az --delete --exclude '.venv' --exclude '.deployed-tree' --exclude '.pytest_cache' \
  --exclude '__pycache__' "$WORK/api/" "${HOST}:warroom-api/"
ssh -o BatchMode=yes "$HOST" bash -s <<'EOF2'
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
cd ~/warroom-api
uv sync --no-dev --quiet
install -m 0644 deploy/warroom-api.service ~/.config/systemd/user/warroom-api.service
systemctl --user daemon-reload
./deploy/reindex.sh
systemctl --user enable warroom-api.service >/dev/null 2>&1
systemctl --user restart warroom-api.service
EOF2
ssh -o BatchMode=yes "$HOST" "echo ${TREE} > ~/warroom-api/.deployed-tree"
echo "==> Deployed ${REV}. Verify with:"
echo "    ssh ${HOST} 'systemctl --user is-active warroom-api; journalctl --user -u warroom-api -n 20 --no-pager'"
