"""
B站 API 封装：获取视频评论 / 动态评论 / 关注关系
"""

import time
import requests
from typing import Iterator

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}

BASE_URL = "https://api.bilibili.com"


def _get(url: str, params: dict | None = None, cookies: dict | None = None) -> dict:
    """发送 GET 请求，返回 JSON 数据。"""
    resp = requests.get(
        url, headers=HEADERS, params=params, cookies=cookies, timeout=15
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"API 错误 (code={data.get('code')}): {data.get('message')}")
    return data["data"]


def _parse_cookie(cookie_str: str) -> dict:
    """将 cookie 字符串解析为字典。"""
    cookies = {}
    for item in cookie_str.split(";"):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
            cookies[k.strip()] = v.strip()
    return cookies


def resolve_bvid(bvid: str) -> dict:
    """根据 BV 号获取视频信息（含 oid 和 UP 主 mid）。"""
    data = _get(f"{BASE_URL}/x/web-interface/view", params={"bvid": bvid})
    return {
        "aid": data["aid"],
        "bvid": data["bvid"],
        "title": data["title"],
        "up_mid": data["owner"]["mid"],
        "up_name": data["owner"]["name"],
        "oid": data["aid"],  # 视频评论区用 aid 作为 oid
    }


def resolve_dynamic_id(dynamic_id: str) -> dict:
    """根据动态 ID 获取动态详情（含发布者 mid）。"""
    data = _get(
        f"{BASE_URL}/x/polymer/web-dynamic/v1/detail",
        params={"id": dynamic_id},
    )
    item = data["item"]
    modules = item.get("modules", {})
    author_info = modules.get("module_author", {})
    return {
        "dynamic_id": dynamic_id,
        "type": item["type"],
        "description": (
            modules.get("module_dynamic", {}).get("desc", {}).get("text", "")
            or item.get("description", "")
        ),
        "up_mid": author_info.get("mid", 0),
        "up_name": author_info.get("name", ""),
        "oid": dynamic_id,  # 动态评论区用 dynamic_id 作为 oid
    }


def fetch_comments(
    oid: str | int,
    comment_type: int = 1,
    max_pages: int = 0,
    delay: float = 0.5,
) -> Iterator[dict]:
    """
    分页获取评论，返回每个评论的数据。

    参数:
        oid: 评论区 id（视频用 aid，动态用 dynamic_id）
        comment_type: 1=视频, 17=动态
        max_pages: 最大页数，0 表示不限制（拉完所有）
        delay: 请求间隔（秒），避免触发风控
    """
    page = 1
    total_pages = None

    while True:
        params = {
            "oid": oid,
            "type": comment_type,
            "pn": page,
            "ps": 20,
            "sort": 2,  # 按热度排序
        }
        data = _get(f"{BASE_URL}/x/v2/reply/main", params=params)

        page_info = data.get("page", {})
        if total_pages is None:
            total_pages = (page_info.get("count", 0) + 19) // 20

        replies = data.get("replies") or []
        for reply in replies:
            yield {
                "rpid": reply["rpid"],
                "mid": reply["mid"],
                "uname": reply["member"]["uname"],
                "content": reply["content"]["message"],
                "ctime": reply["ctime"],
            }

            # 子评论
            if "replies" in reply and reply["replies"]:
                for sub in reply["replies"]:
                    yield {
                        "rpid": sub["rpid"],
                        "mid": sub["mid"],
                        "uname": sub["member"]["uname"],
                        "content": sub["content"]["message"],
                        "ctime": sub["ctime"],
                    }

        page += 1
        if max_pages > 0 and page > max_pages:
            break
        if page > total_pages:
            break

        time.sleep(delay)


def fetch_followers(
    up_mid: int,
    cookies: dict | None = None,
    max_pages: int = 0,
    delay: float = 0.3,
) -> set[int]:
    """
    获取 UP 主的粉丝列表，返回粉丝 mid 集合。

    参数:
        up_mid: UP 主的 UID
        cookies: B站 cookie（可选，但建议提供以提高成功率）
        max_pages: 最大翻页，0=全部
        delay: 请求间隔
    """
    follower_set: set[int] = set()
    page = 1
    total_pages = None

    while True:
        params = {
            "vmid": up_mid,
            "pn": page,
            "ps": 50,
        }
        data = _get(
            f"{BASE_URL}/x/relation/followers",
            params=params,
            cookies=cookies,
        )

        if total_pages is None:
            total = data.get("total", 0)
            total_pages = (total + 49) // 50

        for item in data.get("list", []):
            follower_set.add(item["mid"])

        page += 1
        if max_pages > 0 and page > max_pages:
            break
        if page > total_pages:
            break

        time.sleep(delay)

    return follower_set


def filter_following_users(
    users: list[dict],
    up_mid: int,
    cookies: dict | None = None,
    delay: float = 0.3,
) -> list[dict]:
    """
    筛选出关注了 UP 主的用户。

    先获取 UP 主全部粉丝，再与用户列表做交集。
    """
    follower_set = fetch_followers(up_mid, cookies=cookies, delay=delay)
    return [u for u in users if u["mid"] in follower_set]