# SPDX-License-Identifier: GPL-3.0-only
"""PoE2 build and Trade2 command line."""

import argparse
import json
import math
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from xml.etree.ElementTree import ParseError

import httpx

from .build import analyze, apply_edits, export_build, read_build, snapshot
from .engine import open_engine
from .runtime import bootstrap, config_dir
from .trade.client import RateLimitedError, SessionError, Trade2Client, TradeError
from .trade.limits import TradeGuard
from .trade.market import recommend
from .trade.pricing import CURRENCIES, estimate, parse_item, read_input
from .watch import watch

GEAR_SLOTS = {
    "Weapon 1",
    "Weapon 2",
    "Helmet",
    "Body Armour",
    "Gloves",
    "Boots",
    "Amulet",
    "Ring 1",
    "Ring 2",
    "Ring 3",
    "Belt",
}


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="python -m poe2", description="PoE2 Helper · 角色試算、裝備查價與市集監看"
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("trade-status", help="只讀本機市集額度、暫停及快取狀態")
    setup = sub.add_parser("setup", help="下載並驗證 PoB2 引擎")
    setup.add_argument("--archives", type=Path, help="從本機上游發行檔安裝")
    price = sub.add_parser("price", help="由物品截圖或文字估算市集掛價")
    price.add_argument("item", help="物品截圖、UTF-8 文字檔，或 - 從標準輸入讀取")
    price.add_argument("--league", required=True)
    price.add_argument("--currency", choices=("auto", *CURRENCIES), default="auto")
    price.add_argument("--ex-per-div", type=float, help="以指定匯率將 D 與 E 統一為 E")
    price.add_argument(
        "--chaos-per-div", type=float, help="搭配 --ex-per-div，合併 D、E、混沌石的掛價"
    )
    price.add_argument("--exclude-account", help="排除指定的完整市集帳號，含 #編號")
    price.add_argument(
        "--exclude-id",
        action="append",
        default=[],
        help="排除自己的刊登或物品 ID，可重複指定",
    )
    price.add_argument(
        "--limit", type=int, choices=range(1, 51), default=30, metavar="1..50"
    )
    price.add_argument("--dry-run", action="store_true", help="離線核對辨識及篩選區間")
    price.add_argument(
        "--offline", action="store_true", help="只用本機快取查價，缺資料時停止"
    )
    price.add_argument(
        "--check-sceptre-bases",
        action="store_true",
        help="額外即時複查 +3、+4 召喚藍色權杖，預設使用已儲存的底材資料",
    )
    w = sub.add_parser("watch", help="依已啟用的規則監看低價裝備")
    w.add_argument("--config", type=Path, default=Path("watchlist.toml"))
    w.add_argument("--once", action="store_true", help="只掃描一次")
    for name, help_text in (
        ("analyze", "計算數值、抗性缺口與警告"),
        ("simulate", "試算配置變更"),
        ("export", "匯出可重新匯入 PoB2 的配置"),
        ("upgrades", "市集候選裝備實穿排名"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("build", help="PoB2 XML、內含分享碼的文字檔或 pobb.in 連結")
        if name == "analyze":
            cmd.add_argument(
                "--config-options", action="store_true", help="列出可設定的 PoB2 選項"
            )
        if name in ("simulate", "export"):
            cmd.add_argument(
                "--level", type=int, choices=range(1, 101), metavar="1..100"
            )
            cmd.add_argument(
                "--config", action="append", default=[], metavar="KEY=VALUE"
            )
            cmd.add_argument(
                "--equip",
                nargs=2,
                action="append",
                default=[],
                metavar=("SLOT", "ITEM.txt"),
            )
            cmd.add_argument(
                "--gem-level",
                nargs=3,
                type=int,
                action="append",
                default=[],
                metavar=("GROUP", "INDEX", "LEVEL"),
            )
            cmd.add_argument(
                "--node", type=int, action="append", default=[], help="切換天賦節點 ID"
            )
            cmd.add_argument(
                "--out",
                type=Path,
                required=name == "export",
                help="寫出 .xml 或 .txt 分享碼",
            )
        if name == "upgrades":
            cmd.add_argument(
                "--offline", action="store_true", help="只用本機角色檔與市集快取"
            )
            cmd.add_argument(
                "--slot",
                action="append",
                help='例：Gloves 或 "Ring 1"，預設為已穿戴的主要部位',
            )
            cmd.add_argument("--league", required=True)
            cmd.add_argument("--budget", type=float, required=True)
            cmd.add_argument(
                "--currency", required=True, help="例如 exalted、divine 或 chaos"
            )
            cmd.add_argument("--stat", help="PoB2 評分指標，例如 TotalEHP")
            cmd.add_argument(
                "--limit", type=int, choices=range(1, 51), default=20, metavar="1..50"
            )
    return p.parse_args(argv)


def run(args):
    if args.command == "trade-status":
        guard = TradeGuard()
        try:
            return guard.status()
        finally:
            guard.close()
    if args.command == "setup":
        return {"engine": str(bootstrap(args.archives))}
    if args.command == "price":
        text, warnings = read_input(args.item)
        item = parse_item(text, warnings)
        account = args.exclude_account or os.getenv("POB2_TRADE_ACCOUNT")
        account_path = config_dir() / "trade-account"
        if not account and account_path.is_file():
            account = account_path.read_text(encoding="utf-8-sig").strip()
        with Trade2Client(offline=args.offline) as client:
            result = estimate(
                client,
                item,
                args.league,
                args.currency,
                args.limit,
                args.ex_per_div,
                args.dry_run,
                exclude_account=account,
                exclude_ids=args.exclude_id,
                chaos_per_div=args.chaos_per_div,
                check_sceptre_bases=args.check_sceptre_bases,
            )
            if not args.dry_run:
                result["tradeUsage"] = client.usage()
        if warnings:
            result["ocrText"] = text
        return result
    if args.command == "watch":
        return watch(args.config, args.once)
    if (
        args.command == "upgrades"
        and args.offline
        and args.build.startswith("https://")
    ):
        raise ValueError("離線模式請使用本機角色檔。")
    code = read_build(args.build)
    with open_engine() as rpc:
        rpc("import_code", code=code, mode="replace")
        if args.command == "analyze":
            result = analyze(rpc)
            if args.config_options:
                result["configOptions"] = rpc("list_config")["sections"]
            return result
        if args.command == "upgrades":
            if not math.isfinite(args.budget) or args.budget <= 0:
                raise ValueError("--budget must be positive and finite")
            slots = args.slot or [
                s["name"]
                for s in rpc("list_items")["slots"]
                if s.get("selItemId")
                and s["name"] in GEAR_SLOTS
                and not s.get("inactive")
            ]
            if not slots:
                raise ValueError("No equipped gear slot available to compare.")
            reports, errors = [], []
            with Trade2Client(offline=args.offline) as client:
                for slot in dict.fromkeys(slots):
                    try:
                        reports.append(
                            recommend(
                                rpc,
                                client,
                                slot,
                                args.league,
                                args.budget,
                                args.currency,
                                args.limit,
                                args.stat,
                            )
                        )
                    except (ValueError, TradeError) as exc:
                        errors.append(f"{slot}: {exc}")
                        if isinstance(exc, (RateLimitedError, SessionError)):
                            break
            return {"slots": reports, "errors": errors, "tradeUsage": client.usage()}
        if args.out and (
            not args.build.startswith("https://")
            and Path(args.build).resolve() == args.out.resolve()
        ):
            raise ValueError("Choose an output path different from the source build.")
        if args.command == "simulate" and not any(
            (args.level, args.config, args.equip, args.gem_level, args.node)
        ):
            raise ValueError("Provide at least one change to simulate.")
        before = snapshot(rpc)
        apply_edits(rpc, args)
        after = snapshot(rpc)
        delta = {
            k: v - before[k]
            for k, v in after.items()
            if type(v) in (float, int)
            and type(before.get(k)) in (float, int)
            and v != before[k]
        }
        result = {
            "before": before,
            "after": after,
            "delta": delta,
            "build": rpc("get_build_info"),
        }
        if args.out:
            export_build(rpc, args.out)
            result["export"] = str(args.out)
        return result


def main(argv=None):
    args = parse_args(argv)
    try:
        result = run(args)
    except (
        ValueError,
        RuntimeError,
        OSError,
        ParseError,
        sqlite3.Error,
        httpx.HTTPError,
        subprocess.SubprocessError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return int(bool(result.get("errors")))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
