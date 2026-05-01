#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
from pathlib import Path

from db import DB


def get_db() -> DB:
    db_path = Path(os.getenv("API_MANAGER_DB_PATH", "./data/apimanager.sqlite3"))
    return DB(db_path)


def cmd_create_user(args: argparse.Namespace) -> None:
    db = get_db()
    user_id = db.create_user(args.name)
    print(f"created user id={user_id} name={args.name}")


def cmd_create_key(args: argparse.Namespace) -> None:
    db = get_db()
    raw_key, row = db.create_proxy_key(args.user, label=args.label or "")
    print(f"user={row['user_name']} key_id={row['id']} key={raw_key}")


def cmd_disable_key(args: argparse.Namespace) -> None:
    db = get_db()
    count = db.disable_proxy_key_by_prefix(args.key_prefix)
    print(f"disabled keys={count} prefix={args.key_prefix}")


def cmd_add_upstream_key(args: argparse.Namespace) -> None:
    db = get_db()
    key_id = db.add_upstream_key(args.provider, args.key, args.label or "")
    print(f"added upstream key id={key_id} provider={args.provider}")


def cmd_disable_upstream_key(args: argparse.Namespace) -> None:
    db = get_db()
    count = db.set_upstream_key_disabled(args.id, True)
    print(f"disabled upstream keys={count} id={args.id}")


def cmd_set_price(args: argparse.Namespace) -> None:
    db = get_db()
    db.set_model_price(args.model, args.input_usd_per_1m, args.output_usd_per_1m)
    print(
        f"set model price model={args.model} input_usd_per_1m={args.input_usd_per_1m} "
        f"output_usd_per_1m={args.output_usd_per_1m}"
    )


def cmd_ban_ip(args: argparse.Namespace) -> None:
    db = get_db()
    db.ban_ip(args.ip, args.reason or "")
    print(f"banned ip={args.ip}")


def cmd_unban_ip(args: argparse.Namespace) -> None:
    db = get_db()
    count = db.unban_ip(args.ip)
    print(f"unbanned rows={count} ip={args.ip}")


def cmd_list_users(args: argparse.Namespace) -> None:
    db = get_db()
    for row in db.list_users():
        print(f"id={row['id']} name={row['name']} disabled={row['disabled']} created_at={row['created_at']}")


def cmd_list_upstream_keys(args: argparse.Namespace) -> None:
    db = get_db()
    for row in db.list_upstream_keys():
        display = db.key_safe_display(row["api_key"][:6] if row["api_key"] else "", row["api_key"][-4:] if row["api_key"] else "")
        print(
            f"id={row['id']} provider={row['provider_name']} key={display} label={row['label']} "
            f"disabled={row['disabled']} total_tokens={row['total_input_tokens'] + row['total_output_tokens']} "
            f"total_cost_usd={row['total_cost_usd']}"
        )


def cmd_list_banned_ips(args: argparse.Namespace) -> None:
    db = get_db()
    for row in db.list_banned_ips():
        print(f"id={row['id']} ip={row['ip']} reason={row['reason']} created_at={row['created_at']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="api2anthropic API manager CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-user")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_create_user)

    p = sub.add_parser("create-key")
    p.add_argument("--user", required=True)
    p.add_argument("--label", default="")
    p.set_defaults(func=cmd_create_key)

    p = sub.add_parser("disable-key")
    p.add_argument("--key-prefix", required=True)
    p.set_defaults(func=cmd_disable_key)

    p = sub.add_parser("add-upstream-key")
    p.add_argument("--provider", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--label", default="")
    p.set_defaults(func=cmd_add_upstream_key)

    p = sub.add_parser("disable-upstream-key")
    p.add_argument("--id", type=int, required=True)
    p.set_defaults(func=cmd_disable_upstream_key)

    p = sub.add_parser("set-price")
    p.add_argument("--model", required=True)
    p.add_argument("--input-usd-per-1m", type=float, required=True)
    p.add_argument("--output-usd-per-1m", type=float, required=True)
    p.set_defaults(func=cmd_set_price)

    p = sub.add_parser("ban-ip")
    p.add_argument("--ip", required=True)
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_ban_ip)

    p = sub.add_parser("unban-ip")
    p.add_argument("--ip", required=True)
    p.set_defaults(func=cmd_unban_ip)

    p = sub.add_parser("list-users")
    p.set_defaults(func=cmd_list_users)

    p = sub.add_parser("list-upstream-keys")
    p.set_defaults(func=cmd_list_upstream_keys)

    p = sub.add_parser("list-banned-ips")
    p.set_defaults(func=cmd_list_banned_ips)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

