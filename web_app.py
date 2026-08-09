"""
B站 评论区抽奖 Web 应用
"""

import io
import os
import sys
import json
import queue
import threading
import uuid
import base64

import qrcode
import requests
from flask import Flask, request, Response, render_template, stream_with_context

from bilibili_api import (
    HEADERS,
    BASE_URL as BILI_API,
    resolve_bvid,
    resolve_dynamic_id,
    fetch_comments,
    fetch_followers,
    _parse_cookie,
)
from lottery import deduplicate_users, draw_winners

# ---- 兼容 PyInstaller 打包 ----
def _resource_path(relative_path: str) -> str:
    """获取资源文件的绝对路径，兼容开发环境和 PyInstaller 打包环境。"""
    if getattr(sys, "frozen", False):
        # PyInstaller 打包后，资源在 _MEIPASS 临时目录中
        base = sys._MEIPASS  # type: ignore
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, relative_path)

# 指定 templates 目录
_template_dir = _resource_path("templates")
app = Flask(__name__, template_folder=_template_dir)

# 存储任务进度队列: {task_id: queue.Queue}
_tasks: dict[str, queue.Queue] = {}

# 扫码登录状态: {qrcode_key: {"status": "pending"|"scanned"|"confirmed"|"expired", "cookie": str}}
_login_states: dict[str, dict] = {}


def _send_event(q: queue.Queue, event: str, data: dict):
    q.put(json.dumps({"event": event, "data": data}))


def _run_draw(task_id: str, q: queue.Queue, params: dict):
    """在后台线程执行抽奖流程，通过队列推送进度。"""
    try:
        source_type = params["source_type"]
        target_id = params["target_id"]
        count = params["count"]
        max_pages = params["max_pages"]
        seed = params["seed"]
        delay = params["delay"]
        follow_filter = params.get("follow_filter", False)
        cookie_str = params.get("cookie", "").strip()
        cookies = _parse_cookie(cookie_str) if cookie_str else None

        # 第1步：解析目标
        _send_event(q, "progress", {"step": "resolve", "message": "正在解析目标信息..."})
        if source_type == "video":
            info = resolve_bvid(target_id)
        else:
            info = resolve_dynamic_id(target_id)

        up_mid = info.get("up_mid", 0)
        up_name = info.get("up_name", "")

        _send_event(q, "progress", {
            "step": "resolve_done",
            "message": f"{'视频' if source_type == 'video' else '动态'}: {info.get('title') or info.get('description', '')}",
            "title": info.get("title", ""),
            "up_name": up_name,
            "up_mid": up_mid,
        })

        oid = info["oid"]
        comment_type = 1 if source_type == "video" else 17

        # 第2步：拉取评论
        _send_event(q, "progress", {"step": "fetch", "message": "正在获取评论..."})
        users = []
        for comment in fetch_comments(
            oid=oid,
            comment_type=comment_type,
            max_pages=max_pages,
            delay=delay,
        ):
            users.append(comment)
            if len(users) % 50 == 0:
                _send_event(q, "progress", {
                    "step": "fetching",
                    "message": f"已获取 {len(users)} 条评论...",
                    "fetched": len(users),
                })

        _send_event(q, "progress", {
            "step": "fetch_done",
            "message": f"评论获取完成，共 {len(users)} 条",
            "total": len(users),
        })

        if not users:
            _send_event(q, "error", {"message": "没有获取到任何评论"})
            _send_event(q, "done", {})
            return

        # 第3步：去重
        _send_event(q, "progress", {"step": "dedup", "message": "正在去重..."})
        unique_users = deduplicate_users(users)
        _send_event(q, "progress", {
            "step": "dedup_done",
            "message": f"去重后用户数: {len(unique_users)}",
            "unique_count": len(unique_users),
        })

        if len(unique_users) == 0:
            _send_event(q, "error", {"message": "没有可参与抽奖的用户"})
            _send_event(q, "done", {})
            return

        # 第4步：关注筛选（可选）
        filtered_count = 0
        if follow_filter and up_mid:
            _send_event(q, "progress", {
                "step": "follow_filter",
                "message": f"正在获取「{up_name}」的粉丝列表，筛选关注者...",
            })
            try:
                follower_set = fetch_followers(up_mid, cookies=cookies, delay=delay)
                _send_event(q, "progress", {
                    "step": "follow_filter_progress",
                    "message": f"已获取 {len(follower_set)} 名粉丝，正在匹配评论用户...",
                    "follower_count": len(follower_set),
                })
                unique_users = [u for u in unique_users if u["mid"] in follower_set]
                filtered_count = len(unique_users)
                _send_event(q, "progress", {
                    "step": "follow_filter_done",
                    "message": f"关注筛选后用户数: {filtered_count}",
                    "filtered_count": filtered_count,
                })
            except RuntimeError as e:
                _send_event(q, "progress", {
                    "step": "follow_filter_error",
                    "message": f"关注筛选失败（可能需要提供 Cookie）: {e}",
                })
                # 不中断流程，继续使用全部用户

        if len(unique_users) == 0:
            _send_event(q, "error", {"message": "筛选后没有可参与抽奖的用户"})
            _send_event(q, "done", {})
            return

        # 第5步：抽奖
        _send_event(q, "progress", {
            "step": "draw_start",
            "message": f"从 {len(unique_users)} 名用户中随机抽取 {count} 名...",
            "pool_size": len(unique_users),
            "winner_count": count,
        })
        winners = draw_winners(unique_users, count=count, seed=seed)

        # 逐个揭晓中奖者，制造滚动抽取动画效果
        all_names = [u["uname"] for u in unique_users]
        import time as _time
        for i, winner in enumerate(winners):
            # 发送滚动动画事件（前端做名字滚动效果）
            _send_event(q, "roll", {
                "step": "draw_rolling",
                "round": i + 1,
                "total": len(winners),
                "all_names": all_names,
                "target_name": winner["uname"],
            })
            _time.sleep(0.3)  # 短暂停顿让前端完成动画
            # 揭晓当前中奖者
            _send_event(q, "winner_reveal", {
                "step": "draw_reveal",
                "winner": winner,
                "round": i + 1,
                "total": len(winners),
            })
            # 每揭晓一个中奖者稍作停顿
            if i < len(winners) - 1:
                _time.sleep(0.6)

        _send_event(q, "progress", {"step": "draw_done", "message": "抽奖完成！"})

        # 第6步：返回结果
        _send_event(q, "result", {
            "all_users": unique_users,
            "winners": winners,
            "total_comments": len(users),
            "unique_count": len(unique_users),
            "filtered_count": filtered_count,
            "winner_count": len(winners),
            "follow_filter_enabled": follow_filter,
            "up_name": up_name,
            "up_mid": up_mid,
        })
        _send_event(q, "done", {})

    except Exception as e:
        _send_event(q, "error", {"message": str(e)})
        _send_event(q, "done", {})


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/draw", methods=["POST"])
def api_draw():
    data = request.get_json()
    source_type = data.get("source_type", "video")
    target_id = data.get("target_id", "").strip()
    count = int(data.get("count", 1))
    max_pages = int(data.get("max_pages", 0))
    seed = data.get("seed")
    delay = float(data.get("delay", 0.5))
    follow_filter = data.get("follow_filter", False)
    cookie = data.get("cookie", "")

    if seed is not None and seed != "":
        seed = int(seed)
    else:
        seed = None

    if not target_id:
        return {"error": "请输入 BV 号或动态 ID"}, 400

    task_id = str(uuid.uuid4())[:8]
    q = queue.Queue()
    _tasks[task_id] = q

    params = {
        "source_type": source_type,
        "target_id": target_id,
        "count": count,
        "max_pages": max_pages,
        "seed": seed,
        "delay": delay,
        "follow_filter": follow_filter,
        "cookie": cookie,
    }

    thread = threading.Thread(target=_run_draw, args=(task_id, q, params), daemon=True)
    thread.start()

    return {"task_id": task_id}


@app.route("/api/stream/<task_id>")
def api_stream(task_id: str):
    q = _tasks.get(task_id)
    if q is None:
        return Response(
            'data: {"event":"error","data":{"message":"任务不存在"}}\n\n',
            mimetype="text/event-stream",
        )

    def generate():
        while True:
            try:
                msg = q.get(timeout=120)
                yield f"data: {msg}\n\n"
                data = json.loads(msg)
                if data["event"] in ("done",):
                    break
            except queue.Empty:
                yield f'data: {{"event":"error","data":{{"message":"任务超时"}}}}\n\n'
                break
        _tasks.pop(task_id, None)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/qrcode/generate", methods=["POST"])
def api_qrcode_generate():
    """生成 B站 扫码登录二维码"""
    try:
        resp = requests.get(
            f"https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
            headers=HEADERS,
            timeout=10,
        )
        data = resp.json()
        if data.get("code") != 0:
            return {"error": f"生成二维码失败: {data.get('message')}"}, 500

        qrcode_key = data["data"]["qrcode_key"]
        qrcode_url = data["data"]["url"]

        # 生成二维码图片 (base64)
        img = qrcode.make(qrcode_url)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        _login_states[qrcode_key] = {"status": "pending", "cookie": ""}

        return {
            "qrcode_key": qrcode_key,
            "qrcode_image": f"data:image/png;base64,{img_b64}",
        }
    except Exception as e:
        return {"error": str(e)}, 500


@app.route("/api/qrcode/poll", methods=["POST"])
def api_qrcode_poll():
    """轮询扫码状态，成功时返回 Cookie"""
    data = request.get_json()
    qrcode_key = data.get("qrcode_key", "")

    if not qrcode_key or qrcode_key not in _login_states:
        return {"error": "无效的二维码"}, 400

    state = _login_states[qrcode_key]

    # 已确认，直接返回 cookie
    if state["status"] == "confirmed":
        return {"status": "confirmed", "cookie": state["cookie"]}

    # 轮询 B站
    try:
        resp = requests.get(
            f"https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
            params={"qrcode_key": qrcode_key},
            headers=HEADERS,
            timeout=10,
        )
        result = resp.json()
        if result.get("code") != 0:
            return {"status": "expired", "message": "二维码已过期"}

        poll_code = result["data"].get("code")

        if poll_code == 0:
            # 扫码确认成功，提取 cookie
            session = requests.Session()
            session.headers.update(HEADERS)

            # 通过扫描登录的 URL 获取 cookie
            confirm_url = result["data"].get("url")
            if confirm_url:
                session.get(confirm_url, allow_redirects=True, timeout=10)

            # 收集 cookie
            cookie_parts = []
            for name in ["SESSDATA", "bili_jct", "DedeUserID", "bili_jct", "sid"]:
                val = session.cookies.get(name, domain=".bilibili.com")
                if val:
                    cookie_parts.append(f"{name}={val}")
            # 也收集所有 cookie
            for c in session.cookies:
                if c.name not in [p.split("=")[0] for p in cookie_parts]:
                    cookie_parts.append(f"{c.name}={c.value}")

            cookie_str = "; ".join(cookie_parts)
            state["status"] = "confirmed"
            state["cookie"] = cookie_str

            return {"status": "confirmed", "cookie": cookie_str}

        elif poll_code == 86090:
            state["status"] = "scanned"
            return {"status": "scanned", "message": "已扫码，请在手机上确认"}
        elif poll_code == 86101:
            return {"status": "pending", "message": "等待扫码"}
        else:
            state["status"] = "expired"
            return {"status": "expired", "message": result["data"].get("message", "二维码已过期")}

    except Exception as e:
        return {"status": "error", "message": str(e)}


if __name__ == "__main__":
    import webbrowser
    import time as _time
    import socket

    # 获取所有可用 IP 地址
    def _get_local_ips():
        ips = []
        # 优先获取非 127.0.0.1 的真实 IP
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            ips.append(ip)
            s.close()
        except Exception:
            pass
        try:
            hostname = socket.gethostname()
            for info in socket.getaddrinfo(hostname, None):
                ip = info[4][0]
                if ip not in ips and ":" not in ip:
                    ips.append(ip)
        except Exception:
            pass
        # 127.0.0.1 放最后
        ips.append("127.0.0.1")
        return ips

    local_ips = _get_local_ips()
    # 默认使用第一个非 127.0.0.1 的 IP
    default_ip = next((ip for ip in local_ips if ip != "127.0.0.1"), "127.0.0.1")

    # 打包环境下自动打开浏览器
    if getattr(sys, "frozen", False):
        def _open_browser():
            _time.sleep(1.5)
            webbrowser.open(f"http://{default_ip}:5000")
        threading.Thread(target=_open_browser, daemon=True).start()

    print("=" * 50)
    print("  B站评论区抽奖工具 已启动")
    print("  访问地址:")
    for ip in local_ips:
        tag = " (推荐)" if ip == default_ip else ""
        print(f"    http://{ip}:5000{tag}")
    print("  按 Ctrl+C 退出")
    print("=" * 50)

    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)