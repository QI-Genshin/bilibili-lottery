"""
B站评论区抽奖 - GUI 桌面版 (Tkinter)
体积小，无外部 GUI 依赖
"""

import io
import sys
import base64
import time
import random
import threading
import tkinter as tk
from tkinter import ttk

import qrcode
import requests

from bilibili_api import (
    HEADERS,
    resolve_bvid,
    resolve_dynamic_id,
    fetch_comments,
    fetch_followers,
    _parse_cookie,
)
from lottery import deduplicate_users, draw_winners

# ---- 颜色 ----
BG = "#0f0f0f"
SURFACE = "#1a1a1a"
SURFACE2 = "#252525"
TEXT = "#e8e8e8"
TEXT2 = "#aaa"
ACCENT = "#fb7299"
ACCENT2 = "#00aeec"
BORDER = "#333"
SUCCESS = "#00c853"
ERROR = "#f44336"
GOLD = "#ffd700"


class DrawWorker(threading.Thread):
    """后台抽奖线程，通过回调推送进度"""

    def __init__(self, params: dict, callbacks: dict):
        super().__init__(daemon=True)
        self.params = params
        self.cb = callbacks
        self._running = True

    def stop(self):
        self._running = False

    def _emit(self, key: str, data: dict):
        if key in self.cb and self._running:
            self.cb[key](data)

    def run(self):
        try:
            p = self.params
            source_type = p["source_type"]
            target_id = p["target_id"]
            count = p["count"]
            max_pages = p["max_pages"]
            seed = p["seed"]
            delay = p["delay"]
            follow_filter = p.get("follow_filter", False)
            cookie_str = p.get("cookie", "").strip()
            cookies = _parse_cookie(cookie_str) if cookie_str else None

            # 第1步：解析目标
            self._emit("progress", {"step": "resolve", "state": "active", "detail": "正在解析目标信息..."})
            if source_type == "video":
                info = resolve_bvid(target_id)
            else:
                info = resolve_dynamic_id(target_id)

            up_mid = info.get("up_mid", 0)
            up_name = info.get("up_name", "")
            title = info.get("title") or info.get("description", "")

            detail_parts = []
            if source_type == "video":
                detail_parts.append(f"视频: {title}")
            else:
                detail_parts.append(f"动态: {title}")
            if up_name:
                detail_parts.append(f"UP主: {up_name}")

            self._emit("progress", {"step": "resolve_done", "state": "done",
                "detail": "\n".join(detail_parts),
                "up_name": up_name, "up_mid": up_mid})

            oid = info["oid"]
            comment_type = 1 if source_type == "video" else 17

            # 第2步：拉取评论
            self._emit("progress", {"step": "fetch", "state": "active", "detail": "正在获取评论..."})
            users = []
            for comment in fetch_comments(oid=oid, comment_type=comment_type, max_pages=max_pages, delay=delay):
                if not self._running:
                    return
                users.append(comment)
                if len(users) % 50 == 0:
                    self._emit("progress", {"step": "fetching", "state": "active",
                        "detail": f"已获取 {len(users)} 条评论..."})
            self._emit("progress", {"step": "fetch_done", "state": "done",
                "detail": f"共获取 {len(users)} 条评论（含子评论）"})
            if not users:
                self._emit("error", {"message": "没有获取到任何评论", "step": "fetch"})
                return

            # 第3步：去重
            self._emit("progress", {"step": "dedup", "state": "active", "detail": "正在去重..."})
            unique_users = deduplicate_users(users)
            self._emit("progress", {"step": "dedup_done", "state": "done",
                "detail": f"去重前 {len(users)} 条 -> 去重后 {len(unique_users)} 个独立用户"})
            if not unique_users:
                self._emit("error", {"message": "没有可参与抽奖的用户", "step": "dedup"})
                return

            # 第4步：关注筛选（可选）
            filtered_count = 0
            if follow_filter and up_mid:
                self._emit("progress", {"step": "follow", "state": "active",
                    "detail": f"正在获取 [{up_name}] 的粉丝列表..."})
                try:
                    follower_set = fetch_followers(up_mid, cookies=cookies, delay=delay)
                    self._emit("progress", {"step": "follow_progress", "state": "active",
                        "detail": f"已获取 {len(follower_set)} 名粉丝，正在匹配评论用户..."})
                    unique_users = [u for u in unique_users if u["mid"] in follower_set]
                    filtered_count = len(unique_users)
                    self._emit("progress", {"step": "follow_done", "state": "done",
                        "detail": f"筛选后 {filtered_count} 个关注者参与抽奖"})
                except RuntimeError as e:
                    self._emit("progress", {"step": "follow_error", "state": "error",
                        "detail": f"筛选失败: {e}"})

            if not unique_users:
                self._emit("error", {"message": "筛选后没有可参与抽奖的用户", "step": "follow"})
                return

            # 第5步：抽奖
            self._emit("progress", {"step": "draw_start", "state": "active",
                "detail": f"从 {len(unique_users)} 名用户中抽取 {count} 名...",
                "winner_count": count})
            winners = draw_winners(unique_users, count=count, seed=seed)
            all_names = [u["uname"] for u in unique_users]

            for i, winner in enumerate(winners):
                if not self._running:
                    return
                self._emit("roll", {"round": i + 1, "total": len(winners),
                    "all_names": all_names, "target_name": winner["uname"]})
                time.sleep(0.3)
                self._emit("reveal", {"winner": winner, "round": i + 1, "total": len(winners)})
                if i < len(winners) - 1:
                    time.sleep(0.6)

            self._emit("progress", {"step": "draw_done", "state": "done", "detail": "抽奖完成！"})
            self._emit("result", {
                "all_users": unique_users, "winners": winners,
                "total_comments": len(users), "unique_count": len(unique_users),
                "filtered_count": filtered_count, "winner_count": len(winners),
                "follow_filter_enabled": follow_filter, "up_name": up_name, "up_mid": up_mid,
            })
        except Exception as e:
            self._emit("error", {"message": str(e), "step": "resolve"})


class QrLoginDialog(tk.Toplevel):
    """扫码登录弹窗"""

    def __init__(self, parent, on_success):
        super().__init__(parent)
        self.title("B站 扫码登录")
        self.configure(bg=BG)
        self.geometry("320x420")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.on_success = on_success
        self.qrcode_key = None
        self.polling = True

        tk.Label(self, text="B站 扫码登录", font=("", 16, "bold"),
                 fg=TEXT, bg=BG).pack(pady=(20, 4))
        tk.Label(self, text="请使用 B站 App 扫描二维码", font=("", 11),
                 fg=TEXT2, bg=BG).pack()

        self.qr_label = tk.Label(self, text="正在生成二维码...", bg="white", fg="#333",
                                 width=24, height=12, relief="flat")
        self.qr_label.pack(pady=12)

        self.status_label = tk.Label(self, text="正在生成二维码...", font=("", 12),
                                     fg=TEXT2, bg=BG)
        self.status_label.pack(pady=(0, 8))

        tk.Button(self, text="关闭", command=self._close,
                  bg=SURFACE2, fg=TEXT, relief="flat", width=10,
                  activebackground=SURFACE2, activeforeground=TEXT).pack(pady=8)

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._generate_qr)

    def _close(self):
        self.polling = False
        self.destroy()

    def _generate_qr(self):
        try:
            resp = requests.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                headers=HEADERS, timeout=10)
            data = resp.json()
            if data.get("code") != 0:
                self.status_label.config(text=f"生成失败: {data.get('message')}", fg=ERROR)
                return
            self.qrcode_key = data["data"]["qrcode_key"]
            qr_url = data["data"]["url"]

            img = qrcode.make(qr_url)
            buf = io.BytesIO()
            img.save(buf, format="PNG")

            from PIL import Image, ImageTk
            pil_img = Image.open(buf)
            pil_img = pil_img.resize((200, 200))
            tk_img = ImageTk.PhotoImage(pil_img)
            self.qr_label.config(image=tk_img, text="", width=200, height=200)
            self.qr_label.image = tk_img

            self.status_label.config(text="请使用 B站 App 扫码", fg=TEXT2)
            self.after(2000, self._poll)
        except Exception as e:
            self.status_label.config(text=f"生成失败: {e}", fg=ERROR)

    def _poll(self):
        if not self.polling or not self.qrcode_key:
            return
        try:
            resp = requests.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": self.qrcode_key}, headers=HEADERS, timeout=10)
            result = resp.json()
            if result.get("code") != 0:
                self.status_label.config(text="二维码已过期", fg=ERROR)
                return

            code = result["data"].get("code")
            if code == 0:
                session = requests.Session()
                session.headers.update(HEADERS)
                confirm_url = result["data"].get("url")
                if confirm_url:
                    session.get(confirm_url, allow_redirects=True, timeout=10)
                parts = []
                for name in ["SESSDATA", "bili_jct", "DedeUserID", "sid"]:
                    val = session.cookies.get(name, domain=".bilibili.com")
                    if val:
                        parts.append(f"{name}={val}")
                for c in session.cookies:
                    if c.name not in [p.split("=")[0] for p in parts]:
                        parts.append(f"{c.name}={c.value}")
                cookie_str = "; ".join(parts)
                self.status_label.config(text="[OK] 登录成功！", fg=SUCCESS)
                self.polling = False
                self.after(800, lambda: (self.on_success(cookie_str), self.destroy()))
            elif code == 86090:
                self.status_label.config(text="已扫码，请在手机上确认", fg=ACCENT2)
                self.after(2000, self._poll)
            elif code == 86101:
                self.after(2000, self._poll)
            else:
                self.status_label.config(text="二维码已过期", fg=ERROR)
        except Exception:
            self.after(2000, self._poll)


class StepItem(tk.Frame):
    """步骤时间线中的单个步骤"""

    def __init__(self, parent, step_id: str, title: str, index: int):
        super().__init__(parent, bg=BG)
        self.step_id = step_id
        self.index = index

        # 圆形指示器
        self.dot = tk.Label(self, text=str(index), font=("", 11, "bold"),
                            width=3, height=1, fg=TEXT2, bg=SURFACE2,
                            relief="flat",
                            highlightthickness=2, highlightbackground=BORDER,
                            highlightcolor=BORDER)
        self.dot.pack(side="left", padx=(0, 12), pady=2)

        # 标题 + 详情
        right = tk.Frame(self, bg=BG)
        right.pack(side="left", fill="x", expand=True)

        self.title_label = tk.Label(right, text=title, font=("", 12, "bold"),
                                    fg=TEXT2, bg=BG, anchor="w")
        self.title_label.pack(anchor="w")

        self.detail_label = tk.Label(right, text="等待中...", font=("", 10),
                                     fg=TEXT2, bg=BG, anchor="w", justify="left", wraplength=480)
        self.detail_label.pack(anchor="w")

    def set_state(self, state: str, detail: str = ""):
        if detail:
            self.detail_label.config(text=detail)

        if state == "pending":
            self.dot.config(text=str(self.index), fg=TEXT2, bg=SURFACE2,
                            highlightbackground=BORDER)
            self.title_label.config(fg=TEXT2)
            self.detail_label.config(fg=TEXT2)
        elif state == "active":
            self.dot.config(text="...", fg=ACCENT2, bg="#0a2a3a",
                            highlightbackground=ACCENT2)
            self.title_label.config(fg=TEXT)
            self.detail_label.config(fg=ACCENT2)
        elif state == "done":
            self.dot.config(text="OK", fg=SUCCESS, bg="#0a2a18",
                            highlightbackground=SUCCESS)
            self.title_label.config(fg=TEXT)
            self.detail_label.config(fg=TEXT2)
        elif state == "error":
            self.dot.config(text="X", fg=ERROR, bg="#2a0a0a",
                            highlightbackground=ERROR)
            self.title_label.config(fg=ERROR)
            self.detail_label.config(fg=ERROR)


class App:
    """主应用"""

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("B站评论区抽奖")
        self.root.configure(bg=BG)
        self.root.geometry("620x780")
        self.root.minsize(560, 680)

        self.worker = None
        self.roll_after_id = None
        self.roll_iterations = 0
        self.ROLL_MAX = 25
        self.step_widgets = {}
        self.current_step = "resolve"

        self._build_ui()

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT, font=("", 12))
        style.configure("TEntry", fieldbackground=SURFACE2, foreground=TEXT,
                        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
        style.configure("TSpinbox", fieldbackground=SURFACE2, foreground=TEXT,
                        arrowcolor=TEXT, bordercolor=BORDER)
        style.configure("TCheckbutton", background=BG, foreground=TEXT2, font=("", 12))

        # 主滚动容器
        canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self.root, orient="vertical", command=canvas.yview)
        self.main_frame = tk.Frame(canvas, bg=BG)
        self.main_frame.bind("<Configure>",
                             lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=self.main_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_wheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        canvas.bind_all("<MouseWheel>", _on_wheel)

        self.content = tk.Frame(self.main_frame, bg=BG)
        self.content.pack(fill="both", expand=True, padx=24, pady=24)

        # ---- 标题 ----
        tk.Label(self.content, text="B站评论区抽奖", font=("", 22, "bold"),
                 fg=ACCENT, bg=BG).pack()
        tk.Label(self.content, text="从视频或动态的评论区中随机抽取幸运用户",
                 font=("", 11), fg=TEXT2, bg=BG).pack(pady=(4, 16))

        # ---- 抽奖设置卡片 ----
        self.settings_card = self._make_card(self.content, "[ 抽奖设置 ]")
        self.settings_card.master.pack(fill="x", pady=(0, 12))
        self._build_settings(self.settings_card)

        # ---- 进度卡片 ----
        self.progress_card = self._make_card(self.content, "[ 抽奖进度 ]")
        self._build_progress(self.progress_card)

        # ---- 错误标签 ----
        self.error_label = tk.Label(self.content, text="", font=("", 12), fg=ERROR, bg=BG,
                                    wraplength=540, justify="left")

        # ---- 结果卡片 ----
        self.result_card = self._make_card(self.content, "[ 抽奖结果 ]")
        self._build_result(self.result_card)

        # 初始隐藏进度、错误、结果
        self._hide_progress()
        self._hide_error()
        self._hide_result()

    def _make_card(self, parent, title: str) -> tk.Frame:
        """创建卡片容器（不自动 pack，由调用者控制）"""
        card = tk.Frame(parent, bg=SURFACE, relief="solid", bd=1,
                        highlightbackground=BORDER, highlightthickness=1)
        tk.Label(card, text=title, font=("", 14, "bold"), fg=TEXT, bg=SURFACE,
                 anchor="w").pack(fill="x", padx=16, pady=(14, 10))
        inner = tk.Frame(card, bg=SURFACE)
        inner.pack(fill="x", padx=16, pady=(0, 16))
        return inner

    def _build_settings(self, card):
        """构建设置区域"""
        # 来源类型
        src_frame = tk.Frame(card, bg=SURFACE)
        src_frame.pack(fill="x", pady=(0, 10))
        self.src_var = tk.StringVar(value="video")
        tk.Radiobutton(src_frame, text="视频评论区", variable=self.src_var,
                       value="video", bg=SURFACE, fg=TEXT2, selectcolor=SURFACE2,
                       activebackground=SURFACE, activeforeground=TEXT,
                       command=self._on_src_change).pack(side="left", padx=(0, 16))
        tk.Radiobutton(src_frame, text="动态评论区", variable=self.src_var,
                       value="dynamic", bg=SURFACE, fg=TEXT2, selectcolor=SURFACE2,
                       activebackground=SURFACE, activeforeground=TEXT,
                       command=self._on_src_change).pack(side="left")

        # 目标 ID
        id_frame = tk.Frame(card, bg=SURFACE)
        id_frame.pack(fill="x", pady=(0, 8))
        self.target_label = tk.Label(id_frame, text="视频 BV 号:", bg=SURFACE, fg=TEXT2, font=("", 12))
        self.target_label.pack(side="left", padx=(0, 8))
        self.entry_target = tk.Entry(id_frame, bg=SURFACE2, fg=TEXT, insertbackground=TEXT,
                                     relief="flat", font=("", 12), width=30)
        self.entry_target.pack(side="left", fill="x", expand=True, ipady=4)

        # 参数行 1
        p1 = tk.Frame(card, bg=SURFACE)
        p1.pack(fill="x", pady=(0, 8))
        tk.Label(p1, text="中奖人数:", bg=SURFACE, fg=TEXT2, font=("", 12)).pack(side="left")
        self.spin_count = tk.Spinbox(p1, from_=1, to=100, width=5, bg=SURFACE2, fg=TEXT,
                                     relief="flat", font=("", 12), justify="center")
        self.spin_count.pack(side="left", padx=(4, 16))
        tk.Label(p1, text="最大翻页(0=全部):", bg=SURFACE, fg=TEXT2, font=("", 12)).pack(side="left")
        self.spin_pages = tk.Spinbox(p1, from_=0, to=500, width=5, bg=SURFACE2, fg=TEXT,
                                     relief="flat", font=("", 12), justify="center")
        self.spin_pages.pack(side="left", padx=(4, 0))

        # 参数行 2
        p2 = tk.Frame(card, bg=SURFACE)
        p2.pack(fill="x", pady=(0, 8))
        tk.Label(p2, text="随机种子(-1=随机):", bg=SURFACE, fg=TEXT2, font=("", 12)).pack(side="left")
        self.spin_seed = tk.Spinbox(p2, from_=-1, to=999999, width=8, bg=SURFACE2, fg=TEXT,
                                    relief="flat", font=("", 12), justify="center")
        self.spin_seed.pack(side="left", padx=(4, 16))
        tk.Label(p2, text="请求间隔(秒):", bg=SURFACE, fg=TEXT2, font=("", 12)).pack(side="left")
        self.spin_delay = tk.Spinbox(p2, from_=0.1, to=5.0, increment=0.1, width=5,
                                     bg=SURFACE2, fg=TEXT, relief="flat", font=("", 12), justify="center")
        self.spin_delay.pack(side="left", padx=(4, 0))
        self.spin_delay.delete(0, "end")
        self.spin_delay.insert(0, "0.5")

        # 分隔线
        sep = tk.Frame(card, bg=BORDER, height=1)
        sep.pack(fill="x", pady=10)

        # 关注筛选
        self.follow_var = tk.BooleanVar(value=False)
        self.chk_follow = tk.Checkbutton(card, text="仅限关注了 UP 主的用户参与",
                                         variable=self.follow_var, bg=SURFACE, fg=TEXT2,
                                         selectcolor=SURFACE2, activebackground=SURFACE,
                                         activeforeground=TEXT, font=("", 12),
                                         command=self._toggle_cookie)
        self.chk_follow.pack(anchor="w", pady=(0, 6))

        # Cookie 区域
        self.cookie_frame = tk.Frame(card, bg=SURFACE)
        tk.Label(self.cookie_frame, text="B站 Cookie（用于查询粉丝列表）:",
                 bg=SURFACE, fg=TEXT2, font=("", 11)).pack(anchor="w")
        self.txt_cookie = tk.Text(self.cookie_frame, height=3, bg=SURFACE2, fg=TEXT,
                                  insertbackground=TEXT, relief="flat", font=("", 11), wrap="word")
        self.txt_cookie.pack(fill="x", pady=(2, 6))

        btn_row = tk.Frame(self.cookie_frame, bg=SURFACE)
        btn_row.pack(fill="x")
        self.btn_qr = tk.Button(btn_row, text="扫码登录获取 Cookie",
                                command=self._show_qr_login, bg=SURFACE2, fg=ACCENT2,
                                relief="flat", font=("", 11), padx=10, pady=4,
                                activebackground=SURFACE2, activeforeground=ACCENT2)
        self.btn_qr.pack(side="left")
        tk.Label(btn_row, text="点击扫码登录使用 B站 App 自动获取",
                 bg=SURFACE, fg="#ff9800", font=("", 9)).pack(side="left", padx=10)
        # cookie_frame 默认隐藏

        # 开始按钮
        self.btn_start = tk.Button(card, text="开始抽奖", command=self._start_draw,
                                   bg=ACCENT, fg="white", relief="flat", font=("", 14, "bold"),
                                   pady=10, activebackground="#e0557d", activeforeground="white")
        self.btn_start.pack(fill="x")

    def _build_progress(self, card):
        """构建进度区域"""
        self.steps_frame = tk.Frame(card, bg=SURFACE)
        self.steps_frame.pack(fill="x", pady=(0, 10))

        # 抽取动画区
        self.draw_frame = tk.Frame(card, bg=SURFACE2)
        self.draw_label = tk.Label(self.draw_frame, text="正在抽取...",
                                   font=("", 13, "bold"), fg=ACCENT2, bg=SURFACE2)
        self.draw_label.pack(pady=(10, 6))
        self.rolling_label = tk.Label(self.draw_frame, text="---", font=("", 20, "bold"),
                                      fg=ACCENT, bg=BG, width=30, height=2, relief="solid",
                                      bd=1, highlightbackground=ACCENT2, highlightthickness=1)
        self.rolling_label.pack(pady=(0, 10))
        self.revealed_frame = tk.Frame(self.draw_frame, bg=SURFACE2)
        self.revealed_frame.pack(fill="x", padx=10, pady=(0, 10))

    def _build_result(self, card):
        """构建结果区域"""
        stats = tk.Frame(card, bg=SURFACE)
        stats.pack(fill="x", pady=(0, 12))
        self.stat_comments = self._make_stat(stats, "0", "评论总数")
        self.stat_users = self._make_stat(stats, "0", "去重用户")
        self.stat_winners = self._make_stat(stats, "0", "中奖人数")

        self.winners_frame = tk.Frame(card, bg=SURFACE)
        self.winners_frame.pack(fill="x")

    def _make_stat(self, parent, value: str, label: str) -> tk.Frame:
        card = tk.Frame(parent, bg=SURFACE2, relief="flat")
        card.pack(side="left", fill="x", expand=True, padx=4)
        val = tk.Label(card, text=value, font=("", 22, "bold"), fg=ACCENT, bg=SURFACE2)
        val.pack(pady=(10, 0))
        lbl = tk.Label(card, text=label, font=("", 10), fg=TEXT2, bg=SURFACE2)
        lbl.pack(pady=(0, 10))
        card.val_label = val
        card.lbl_label = lbl
        return card

    # ---- 显示/隐藏区域 ----
    def _show_progress(self):
        self.progress_card.master.pack(fill="x", pady=(0, 12), after=self.settings_card.master)

    def _hide_progress(self):
        self.progress_card.master.pack_forget()

    def _show_error(self):
        # 错误标签放在进度卡片之后（如果可见），否则放在设置卡片之后
        anchor = (self.progress_card.master if self.progress_card.master.winfo_ismapped()
                  else self.settings_card.master)
        self.error_label.pack(fill="x", pady=(0, 12), after=anchor)

    def _hide_error(self):
        self.error_label.pack_forget()

    def _show_result(self):
        # 结果卡片放在错误标签之后（如果可见），否则放在进度卡片之后
        if self.error_label.winfo_ismapped():
            anchor = self.error_label
        elif self.progress_card.master.winfo_ismapped():
            anchor = self.progress_card.master
        else:
            anchor = self.settings_card.master
        self.result_card.master.pack(fill="x", pady=(0, 12), after=anchor)

    def _hide_result(self):
        self.result_card.master.pack_forget()

    def _show_draw_frame(self):
        self.draw_frame.pack(fill="x", pady=(8, 0), after=self.steps_frame)

    def _hide_draw_frame(self):
        self.draw_frame.pack_forget()

    # ---- 事件处理 ----
    def _on_src_change(self):
        if self.src_var.get() == "video":
            self.target_label.config(text="视频 BV 号:")
        else:
            self.target_label.config(text="动态 ID:")
        self.entry_target.delete(0, "end")

    def _toggle_cookie(self):
        if self.follow_var.get():
            self.cookie_frame.pack(fill="x", pady=(0, 10), before=self.btn_start)
        else:
            self.cookie_frame.pack_forget()

    def _show_qr_login(self):
        QrLoginDialog(self.root, lambda cookie: self.txt_cookie.insert("1.0", cookie))

    def _build_steps(self, follow_enabled: bool):
        for w in self.step_widgets.values():
            w.destroy()
        self.step_widgets.clear()

        steps = [("resolve", "解析目标", 1), ("fetch", "拉取评论", 2), ("dedup", "用户去重", 3)]
        if follow_enabled:
            steps.append(("follow", "关注筛选", 4))
            steps.append(("draw", "随机抽奖", 5))
        else:
            steps.append(("draw", "随机抽奖", 4))

        for sid, title, idx in steps:
            item = StepItem(self.steps_frame, sid, title, idx)
            item.pack(fill="x", pady=4, anchor="w")
            self.step_widgets[sid] = item

    def _set_step(self, step_id: str, state: str, detail: str = ""):
        w = self.step_widgets.get(step_id)
        if w:
            w.set_state(state, detail)

    def _start_draw(self):
        target_id = self.entry_target.get().strip()
        if not target_id:
            self.error_label.config(text="[!] 请输入 BV 号或动态 ID")
            self._show_error()
            return

        source_type = self.src_var.get()
        count = int(self.spin_count.get())
        max_pages = int(self.spin_pages.get())
        seed_val = int(self.spin_seed.get())
        seed = None if seed_val == -1 else seed_val
        delay = float(self.spin_delay.get())
        follow_filter = self.follow_var.get()
        cookie = self.txt_cookie.get("1.0", "end").strip()

        # 重置 UI
        self._hide_error()
        self._hide_result()
        self._hide_draw_frame()
        self._show_progress()
        self.btn_start.config(state="disabled")
        self.current_step = "resolve"

        # 清除旧中奖者
        for child in self.revealed_frame.winfo_children():
            child.destroy()

        self._build_steps(follow_filter)

        # 启动线程
        self.worker = DrawWorker({
            "source_type": source_type, "target_id": target_id,
            "count": count, "max_pages": max_pages, "seed": seed, "delay": delay,
            "follow_filter": follow_filter, "cookie": cookie,
        }, {
            "progress": lambda data: self.root.after(0, lambda: self._on_progress(data)),
            "roll": lambda data: self.root.after(0, lambda: self._on_roll(data)),
            "reveal": lambda data: self.root.after(0, lambda: self._on_reveal(data)),
            "result": lambda data: self.root.after(0, lambda: self._on_result(data)),
            "error": lambda data: self.root.after(0, lambda: self._on_error(data)),
        })
        self.worker.start()

    def _on_progress(self, data: dict):
        step = data["step"]
        state = data.get("state", "")
        detail = data.get("detail", "")

        if step == "resolve":
            self.current_step = "resolve"
            self._set_step("resolve", "active", "正在解析目标信息...")
        elif step == "resolve_done":
            self._set_step("resolve", "done", detail)
            self.current_step = "fetch"
            self._set_step("fetch", "active", "正在获取评论...")
        elif step in ("fetch", "fetching"):
            self.current_step = "fetch"
            self._set_step("fetch", "active", detail or "正在获取评论...")
        elif step == "fetch_done":
            self._set_step("fetch", "done", detail)
            self.current_step = "dedup"
            self._set_step("dedup", "active", "正在去重...")
        elif step == "dedup":
            self.current_step = "dedup"
            self._set_step("dedup", "active", "正在去重...")
        elif step == "dedup_done":
            self._set_step("dedup", "done", detail)
            if "follow" in self.step_widgets:
                self.current_step = "follow"
                self._set_step("follow", "active", "正在获取粉丝列表...")
            else:
                self.current_step = "draw"
                self._set_step("draw", "active", "正在随机抽取...")
        elif step in ("follow", "follow_progress"):
            self.current_step = "follow"
            self._set_step("follow", "active", detail)
        elif step == "follow_done":
            self._set_step("follow", "done", detail)
            self.current_step = "draw"
            self._set_step("draw", "active", "正在随机抽取...")
        elif step == "follow_error":
            self._set_step("follow", "error", detail)
            self.current_step = "draw"
            self._set_step("draw", "active", "正在随机抽取...")
        elif step == "draw_start":
            self.current_step = "draw"
            self._set_step("draw", "active", detail)
            self._show_draw_frame()
            self.rolling_label.config(text="---", fg=ACCENT, highlightbackground=ACCENT2)
            self.draw_label.config(text=f"第 1 / {data.get('winner_count', '?')} 位中奖者")
        elif step == "draw_done":
            self._set_step("draw", "done", "抽奖完成！")

    def _on_roll(self, data: dict):
        round_num = data["round"]
        total = data["total"]
        all_names = data["all_names"]
        target_name = data["target_name"]

        self.draw_label.config(text=f"第 {round_num} / {total} 位中奖者")
        self.rolling_label.config(fg=ACCENT, highlightbackground=ACCENT2)

        if self.roll_after_id:
            self.root.after_cancel(self.roll_after_id)

        self.roll_iterations = 0

        def tick():
            self.roll_iterations += 1
            if self.roll_iterations >= self.ROLL_MAX:
                self.rolling_label.config(text=target_name, fg=GOLD, highlightbackground=GOLD)
                return
            self.rolling_label.config(text=all_names[random.randint(0, len(all_names) - 1)])
            interval = int(40 + 80 * (self.roll_iterations / self.ROLL_MAX))
            self.roll_after_id = self.root.after(interval, tick)

        self.roll_after_id = self.root.after(40, tick)

    def _on_reveal(self, data: dict):
        winner = data["winner"]
        round_num = data["round"]
        rank_label = f"#{round_num}"

        card = tk.Frame(self.revealed_frame, bg="#2a2410", relief="solid", bd=1,
                        highlightbackground=GOLD, highlightthickness=1)
        card.pack(fill="x", pady=3, padx=4)

        tk.Label(card, text=f"{rank_label}  {winner['uname']}", font=("", 14, "bold"),
                 fg=GOLD, bg="#2a2410", anchor="w").pack(anchor="w", padx=10, pady=(6, 0))
        tk.Label(card, text=f"UID: {winner['mid']}", font=("", 10),
                 fg=TEXT2, bg="#2a2410", anchor="w").pack(anchor="w", padx=10)
        comment = (winner.get("content") or "")[:40]
        if comment:
            tk.Label(card, text=comment, font=("", 10), fg=TEXT2, bg="#2a2410",
                     anchor="w", wraplength=480, justify="left").pack(anchor="w", padx=10, pady=(0, 6))

    def _on_result(self, data: dict):
        for sid, w in self.step_widgets.items():
            w.set_state("done")

        self._hide_draw_frame()

        # 更新统计
        self.stat_comments.val_label.config(text=str(data["total_comments"]))
        label = "关注者数" if data["follow_filter_enabled"] else "去重用户"
        self.stat_users.lbl_label.config(text=label)
        self.stat_users.val_label.config(text=str(data["unique_count"]))
        self.stat_winners.val_label.config(text=str(data["winner_count"]))

        # 中奖者列表
        for child in self.winners_frame.winfo_children():
            child.destroy()

        for i, w in enumerate(data["winners"]):
            rank_label = f"#{i+1}"
            border_color = GOLD if i == 0 else ("#c0c0c0" if i == 1 else ("#cd7f32" if i == 2 else BORDER))
            card = tk.Frame(self.winners_frame, bg=SURFACE2, relief="solid", bd=1,
                            highlightbackground=border_color, highlightthickness=1)
            card.pack(fill="x", pady=4)

            row = tk.Frame(card, bg=SURFACE2)
            row.pack(fill="x", padx=12, pady=10)
            tk.Label(row, text=rank_label, font=("", 14, "bold"), fg=TEXT, bg=SURFACE2,
                     width=4).pack(side="left", padx=(0, 8))

            info = tk.Frame(row, bg=SURFACE2)
            info.pack(side="left", fill="x", expand=True)
            tk.Label(info, text=w["uname"], font=("", 14, "bold"), fg=TEXT,
                     bg=SURFACE2, anchor="w").pack(anchor="w")
            tk.Label(info, text=f"UID: {w['mid']}", font=("", 10), fg=TEXT2,
                     bg=SURFACE2, anchor="w").pack(anchor="w")
            comment = (w.get("content") or "")[:50]
            if comment:
                tk.Label(info, text=comment, font=("", 11), fg=TEXT2, bg=SURFACE2,
                         anchor="w", wraplength=460, justify="left").pack(anchor="w")

        self._show_result()
        self.btn_start.config(state="normal")

    def _on_error(self, data: dict):
        msg = data.get("message", "未知错误")
        step = data.get("step", self.current_step)

        # 标记当前步骤为错误
        if step in self.step_widgets:
            self._set_step(step, "error", msg)

        self.error_label.config(text=f"[!] {msg}")
        self._show_error()
        self.btn_start.config(state="normal")
        self._hide_draw_frame()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
