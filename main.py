"""
B站 评论区抽奖工具
支持从视频评论或动态评论区筛选用户进行抽奖。
"""

import argparse
import sys
from typing import Literal

from bilibili_api import (
    resolve_bvid,
    resolve_dynamic_id,
    fetch_comments,
    filter_following_users,
    _parse_cookie,
)
from lottery import deduplicate_users, draw_winners


def _add_common_args(parser):
    parser.add_argument(
        "-n", "--count", type=int, default=1, help="中奖人数，默认 1"
    )
    parser.add_argument(
        "-p", "--max-pages", type=int, default=0,
        help="最大抓取页数，0=全部（默认 0）",
    )
    parser.add_argument(
        "--seed", type=int, default=None, help="随机种子（可选，用于复现结果）"
    )
    parser.add_argument(
        "--delay", type=float, default=0.5, help="请求间隔秒数（默认 0.5）"
    )
    parser.add_argument(
        "--follow", action="store_true", help="仅限关注了 UP 主的用户参与"
    )
    parser.add_argument(
        "--cookie", type=str, default=None, help="B站 Cookie 字符串（查询粉丝列表时需要）"
    )


def main():
    parser = argparse.ArgumentParser(
        description="B站评论区抽奖工具 - 从视频或动态评论区筛选用户抽奖",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    video_parser = sub.add_parser("video", help="从视频评论区抽奖")
    video_parser.add_argument("bvid", help="视频 BV 号，如 BV1xx411c7mD")
    _add_common_args(video_parser)

    dynamic_parser = sub.add_parser("dynamic", help="从动态评论区抽奖")
    dynamic_parser.add_argument("dynamic_id", help="动态 ID，如 https://t.bilibili.com/123456 中的数字")
    _add_common_args(dynamic_parser)

    args = parser.parse_args()

    # ---- 解析目标 ----
    if args.command == "video":
        print(f"正在获取视频信息: {args.bvid} ...")
        info = resolve_bvid(args.bvid)
        print(f"  视频标题: {info['title']}")
        print(f"  UP 主: {info.get('up_name', '')} (UID: {info.get('up_mid', '')})")
        oid = info["oid"]
        comment_type = 1
    else:
        print(f"正在获取动态信息: {args.dynamic_id} ...")
        info = resolve_dynamic_id(args.dynamic_id)
        content = info.get("description", "")
        print(f"  动态内容: {content[:60]}{'...' if len(content) > 60 else ''}")
        print(f"  发布者: {info.get('up_name', '')} (UID: {info.get('up_mid', '')})")
        oid = info["oid"]
        comment_type = 17

    up_mid = info.get("up_mid", 0)
    up_name = info.get("up_name", "")

    # ---- 收集评论 ----
    print(f"  正在获取评论区用户...")
    users = []
    try:
        for comment in fetch_comments(
            oid=oid,
            comment_type=comment_type,
            max_pages=args.max_pages,
            delay=args.delay,
        ):
            users.append(comment)
            if len(users) % 100 == 0:
                print(f"  已获取 {len(users)} 条评论...")
    except RuntimeError as e:
        print(f"  获取评论出错: {e}", file=sys.stderr)
        if not users:
            sys.exit(1)

    print(f"\n共获取 {len(users)} 条评论（含子评论）")

    # ---- 去重 ----
    unique_users = deduplicate_users(users)
    print(f"去重后用户数: {len(unique_users)}")

    if len(unique_users) == 0:
        print("没有可参与抽奖的用户。")
        sys.exit(0)

    # ---- 关注筛选 ----
    if args.follow and up_mid:
        print(f"\n正在获取「{up_name}」的粉丝列表，筛选关注者...")
        cookies = _parse_cookie(args.cookie) if args.cookie else None
        try:
            unique_users = filter_following_users(unique_users, up_mid, cookies=cookies, delay=args.delay)
            print(f"关注筛选后用户数: {len(unique_users)}")
        except RuntimeError as e:
            print(f"  关注筛选失败（可能需要提供 --cookie）: {e}", file=sys.stderr)
            # 不中断，继续用全部用户

    if len(unique_users) == 0:
        print("筛选后没有可参与抽奖的用户。")
        sys.exit(0)

    # ---- 显示所有参与用户 ----
    print(f"\n{'='*50}")
    print("参与抽奖的用户列表:")
    print(f"{'='*50}")
    for i, u in enumerate(unique_users, 1):
        print(f"  {i:>4}. {u['uname']} (UID: {u['mid']})")
        print(f"        {u['content'][:80]}")

    # ---- 抽奖 ----
    print(f"\n{'='*50}")
    print("抽奖中...")
    winners = draw_winners(unique_users, count=args.count, seed=args.seed)

    print(f"\n{'='*50}")
    print(f"中奖结果（共 {len(winners)} 人）:")
    print(f"{'='*50}")
    for i, w in enumerate(winners, 1):
        print(f"  {i}. {w['uname']} (UID: {w['mid']})")
        print(f"     评论: {w['content'][:80]}")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()