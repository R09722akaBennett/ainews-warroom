"""Command line: serve, reindex and manage tokens."""

import argparse
import sys
from pathlib import Path

from . import auth
from .config import Settings
from .index import IndexBuildError, build_index


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="warroom-api", description="AI War Room 唯讀 API")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="啟動 API 服務（只綁本機）")
    serve.add_argument("--port", type=int, default=8016)

    reindex = sub.add_parser("reindex", help="從 src/data 重建索引")
    reindex.add_argument("--data-dir", type=Path, required=True)

    token = sub.add_parser("token", help="管理 token")
    tsub = token.add_subparsers(dest="action", required=True)
    create = tsub.add_parser("create", help="建立 token（只會顯示這一次）")
    create.add_argument("id")
    revoke = tsub.add_parser("revoke", help="停用 token")
    revoke.add_argument("id")
    tsub.add_parser("list", help="列出 token（不含內容）")

    args = parser.parse_args(argv)
    settings = Settings.from_env()

    if args.cmd == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, log_level="warning")
        return 0
    if args.cmd == "reindex":
        try:
            counts = build_index(args.data_dir, settings.index_path)
        except IndexBuildError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Indexed {sum(counts.values())} items: {counts}")
        return 0
    try:
        if args.action == "create":
            print(auth.create_token(settings.tokens_path, args.id))
        elif args.action == "revoke":
            auth.revoke_token(settings.tokens_path, args.id)
            print(f"Revoked token {args.id}")
        else:
            for t in auth.list_tokens(settings.tokens_path):
                print(f"{t['id']}\t{t['created_at']}\t{'revoked' if t['revoked'] else 'active'}")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
