"""
抽奖核心逻辑：用户去重 + 随机抽取
"""

import random
from collections import OrderedDict


def deduplicate_users(users: list[dict]) -> list[dict]:
    """
    按 mid 去重，保留第一次出现的用户信息。
    返回去重后的用户列表。
    """
    seen: OrderedDict[int, dict] = OrderedDict()
    for u in users:
        if u["mid"] not in seen:
            seen[u["mid"]] = u
    return list(seen.values())


def draw_winners(
    users: list[dict],
    count: int = 1,
    seed: int | None = None,
) -> list[dict]:
    """
    从用户列表中随机抽取指定数量的中奖者。

    参数:
        users: 去重后的用户列表
        count: 中奖人数
        seed: 随机种子（可选，用于复现结果）

    返回:
        中奖用户列表
    """
    if seed is not None:
        random.seed(seed)

    if count >= len(users):
        return users.copy()

    return random.sample(users, count)