"""
B站评论区抽奖 - GUI 桌面版
基于 PySide6
"""

import sys
import io
import base64
import time
import random

import qrcode
import requests
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QSize
from PySide6.QtGui import QPixmap, QImage, QFont, QColor, QPalette, QMovie
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QLineEdit, QSpinBox, QDoubleSpinBox, QCheckBox, QPushButton,
    QTabWidget, QTextEdit, QScrollArea, QFrame, QDialog, QGroupBox,
    QSizePolicy, QGridLayout,
)

from bilibili_api import (
    HEADERS,
    resolve_bvid,
    resolve_dynamic_id,
    fetch_comments,
    fetch_followers,
    _parse_cookie,
)
from lottery import deduplicate_users, draw_winners

# ---- 全局样式 ----
STYLE_SHEET = """
QMainWindow, QDialog { background: #0f0f0f; }

QLabel { color: #e8e8e8; }
QLabel#title {
    font-size: 22px; font-weight: bold;
    color: transparent;
}
QLabel#subtitle { color: #aaa; font-size: 12px; }

QTabWidget::pane { border: 1px solid #333; border-radius: 8px; background: #1a1a1a; }
QTabBar::tab {
    background: #252525; color: #aaa; border: 1px solid #333;
    border-radius: 6px; padding: 8px 20px; margin-right: 4px;
    font-size: 13px;
}
QTabBar::tab:selected {
    background: rgba(251,114,153,0.15); border-color: #fb7299; color: #fb7299;
}

QLineEdit, QSpinBox, QDoubleSpinBox {
    background: #252525; border: 1px solid #333; border-radius: 6px;
    padding: 8px 12px; color: #e8e8e8; font-size: 13px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #00aeec; }

QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #fb7299, stop:1 #e0557d);
    color: white; border: none; border-radius: 8px; padding: 10px 20px;
    font-size: 14px; font-weight: bold;
}
QPushButton:hover { opacity: 0.9; }
QPushButton:disabled { background: #444; color: #888; }
QPushButton#secondary {
    background: transparent; border: 1px solid #00aeec; color: #00aeec;
    font-size: 12px; padding: 6px 14px; border-radius: 6px;
}
QPushButton#secondary:hover { background: rgba(0,174,236,0.1); }

QCheckBox { color: #aaa; font-size: 13px; }
QCheckBox::indicator {
    width: 18px; height: 18px; border-radius: 4px;
    border: 1px solid #333; background: #252525;
}
QCheckBox::indicator:checked {
    background: #00aeec; border-color: #00aeec;
}

QGroupBox {
    background: #1a1a1a; border: 1px solid #333; border-radius: 10px;
    margin-top: 16px; padding-top: 20px; font-size: 14px; font-weight: bold;
}
QGroupBox::title {
    color: #e8e8e8; subcontrol-origin: margin; left: 16px; padding: 0 8px;
}

QScrollArea { border: none; background: transparent; }

QTextEdit { background: #252525; border: 1px solid #333; border-radius: 6px; color: #e8e8e8; }
"""

# ---- 颜色常量 ----
C_TEXT = "#e8e8e8"
C_TEXT2 = "#aaa"
C_ACCENT = "#fb7299"
C_ACCENT2 = "#00aeec"
C_SUCCESS = "#00c853"
C_ERROR = "#f44336"
C_GOLD = "#ffd700"
C_BORDER = "#333"
C_SURFACE = "#1a1a1a"
C_SURFACE2 = "#252525"


class StepWidget(QFrame):
    """单个步骤项"""

    def __init__(self, step_id: str, title: str, index: int):
        super().__init__()
        self.step_id = step_id
        self.setObjectName("stepWidget")
        self.setStyleSheet(f"""
            QFrame#stepWidget {{ border: none; background: transparent; }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(12)

        # 圆形指示器
        self.dot = QLabel(str(index))
        self.dot.setFixedSize(32, 32)
        self.dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dot.setStyleSheet(f"""
            QLabel {{
                border: 2px solid {C_BORDER}; border-radius: 16px;
                background: {C_SURFACE2}; color: {C_TEXT2};
                font-size: 13px; font-weight: bold;
            }}
        """)
        layout.addWidget(self.dot)

        # 标题 + 详情
        right = QVBoxLayout()
        right.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 13px; font-weight: 600;")
        self.detail_label = QLabel("等待中...")
        self.detail_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
        self.detail_label.setWordWrap(True)
        right.addWidget(self.title_label)
        right.addWidget(self.detail_label)
        layout.addLayout(right, 1)

    def set_state(self, state: str, detail: str = ""):
        """state: pending | active | done | error"""
        if detail:
            self.detail_label.setText(detail)

        if state == "pending":
            self.dot.setText(self.dot.property("orig_num") or self.dot.text())
            self.dot.setStyleSheet(f"""
                QLabel {{
                    border: 2px solid {C_BORDER}; border-radius: 16px;
                    background: {C_SURFACE2}; color: {C_TEXT2};
                    font-size: 13px; font-weight: bold;
                }}
            """)
            self.title_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 13px; font-weight: 600;")
            self.detail_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")

        elif state == "active":
            self.title_label.setStyleSheet(f"color: {C_TEXT}; font-size: 13px; font-weight: 600;")
            self.detail_label.setStyleSheet(f"color: {C_ACCENT2}; font-size: 12px;")
            self.dot.setText("⟳")
            self.dot.setStyleSheet(f"""
                QLabel {{
                    border: 2px solid {C_ACCENT2}; border-radius: 16px;
                    background: rgba(0,174,236,0.15); color: {C_ACCENT2};
                    font-size: 14px; font-weight: bold;
                }}
            """)

        elif state == "done":
            self.title_label.setStyleSheet(f"color: {C_TEXT}; font-size: 13px; font-weight: 600;")
            self.detail_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
            self.dot.setText("✓")
            self.dot.setStyleSheet(f"""
                QLabel {{
                    border: 2px solid {C_SUCCESS}; border-radius: 16px;
                    background: rgba(0,200,83,0.15); color: {C_SUCCESS};
                    font-size: 14px; font-weight: bold;
                }}
            """)

        elif state == "error":
            self.title_label.setStyleSheet(f"color: {C_ERROR}; font-size: 13px; font-weight: 600;")
            self.detail_label.setStyleSheet(f"color: {C_ERROR}; font-size: 12px;")
            self.dot.setText("✕")
            self.dot.setStyleSheet(f"""
                QLabel {{
                    border: 2px solid {C_ERROR}; border-radius: 16px;
                    background: rgba(244,67,54,0.15); color: {C_ERROR};
                    font-size: 14px; font-weight: bold;
                }}
            """)


class DrawWorker(QThread):
    """后台抽奖线程"""
    progress = Signal(str, dict)   # step, data
    roll = Signal(dict)            # 滚动动画数据
    winner_reveal = Signal(dict)   # 揭晓中奖者
    finished_result = Signal(dict) # 最终结果
    error = Signal(str)

    def __init__(self, params: dict):
        super().__init__()
        self.params = params
        self._running = True

    def stop(self):
        self._running = False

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
            self.progress.emit("resolve", {"state": "active", "detail": "正在解析目标信息..."})
            if source_type == "video":
                info = resolve_bvid(target_id)
            else:
                info = resolve_dynamic_id(target_id)

            up_mid = info.get("up_mid", 0)
            up_name = info.get("up_name", "")
            title = info.get("title") or info.get("description", "")

            self.progress.emit("resolve_done", {
                "state": "done",
                "detail": f"{'视频' if source_type == 'video' else '动态'}: {title}" + (f"\nUP主: {up_name}" if up_name else ""),
                "title": title,
                "up_name": up_name,
                "up_mid": up_mid,
            })

            oid = info["oid"]
            comment_type = 1 if source_type == "video" else 17

            # 第2步：拉取评论
            self.progress.emit("fetch", {"state": "active", "detail": "正在获取评论..."})
            users = []
            for comment in fetch_comments(oid=oid, comment_type=comment_type, max_pages=max_pages, delay=delay):
                if not self._running:
                    return
                users.append(comment)
                if len(users) % 50 == 0:
                    self.progress.emit("fetching", {
                        "state": "active",
                        "detail": f"已获取 {len(users)} 条评论...",
                        "fetched": len(users),
                    })

            self.progress.emit("fetch_done", {
                "state": "done",
                "detail": f"共获取 {len(users)} 条评论（含子评论）",
                "total": len(users),
            })

            if not users:
                self.error.emit("没有获取到任何评论")
                return

            # 第3步：去重
            self.progress.emit("dedup", {"state": "active", "detail": "正在去重..."})
            unique_users = deduplicate_users(users)
            self.progress.emit("dedup_done", {
                "state": "done",
                "detail": f"去重后 {len(unique_users)} 个独立用户",
                "unique_count": len(unique_users),
            })

            if len(unique_users) == 0:
                self.error.emit("没有可参与抽奖的用户")
                return

            # 第4步：关注筛选（可选）
            filtered_count = 0
            if follow_filter and up_mid:
                self.progress.emit("follow", {
                    "state": "active",
                    "detail": f"正在获取「{up_name}」的粉丝列表...",
                })
                try:
                    follower_set = fetch_followers(up_mid, cookies=cookies, delay=delay)
                    self.progress.emit("follow_progress", {
                        "state": "active",
                        "detail": f"已获取 {len(follower_set)} 名粉丝，正在匹配...",
                        "follower_count": len(follower_set),
                    })
                    unique_users = [u for u in unique_users if u["mid"] in follower_set]
                    filtered_count = len(unique_users)
                    self.progress.emit("follow_done", {
                        "state": "done",
                        "detail": f"筛选后 {filtered_count} 个关注者",
                        "filtered_count": filtered_count,
                    })
                except RuntimeError as e:
                    self.progress.emit("follow_error", {
                        "state": "error",
                        "detail": f"筛选失败: {e}",
                    })

            if len(unique_users) == 0:
                self.error.emit("筛选后没有可参与抽奖的用户")
                return

            # 第5步：抽奖（带动画）
            self.progress.emit("draw_start", {
                "state": "active",
                "detail": f"从 {len(unique_users)} 名用户中抽取 {count} 名...",
                "pool_size": len(unique_users),
                "winner_count": count,
            })

            winners = draw_winners(unique_users, count=count, seed=seed)
            all_names = [u["uname"] for u in unique_users]

            for i, winner in enumerate(winners):
                if not self._running:
                    return
                self.roll.emit({
                    "round": i + 1,
                    "total": len(winners),
                    "all_names": all_names,
                    "target_name": winner["uname"],
                })
                time.sleep(0.3)
                self.winner_reveal.emit({
                    "winner": winner,
                    "round": i + 1,
                    "total": len(winners),
                })
                if i < len(winners) - 1:
                    time.sleep(0.6)

            self.progress.emit("draw_done", {"state": "done", "detail": "抽奖完成！"})

            self.finished_result.emit({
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

        except Exception as e:
            self.error.emit(str(e))


class QrLoginDialog(QDialog):
    """扫码登录弹窗"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("B站 扫码登录")
        self.setFixedSize(320, 420)
        self.setStyleSheet(f"background: {C_SURFACE};")
        self.qrcode_key = None
        self.cookie_result = ""

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("B站 扫码登录")
        title.setStyleSheet(f"color: {C_TEXT}; font-size: 18px; font-weight: bold;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        hint = QLabel("请使用 B站 App 扫描二维码")
        hint.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)

        self.qr_label = QLabel("正在生成二维码...")
        self.qr_label.setFixedSize(220, 220)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet(f"background: white; border-radius: 8px; color: #333;")
        layout.addWidget(self.qr_label, alignment=Qt.AlignmentFlag.AlignCenter)

        self.status_label = QLabel("正在生成二维码...")
        self.status_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 13px;")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.status_label)

        btn_close = QPushButton("关闭")
        btn_close.setStyleSheet(f"""
            QPushButton {{
                background: {C_SURFACE2}; border: 1px solid {C_BORDER};
                color: {C_TEXT}; border-radius: 6px; padding: 8px 24px;
                font-size: 13px;
            }}
            QPushButton:hover {{ border-color: {C_TEXT2}; }}
        """)
        btn_close.clicked.connect(self.reject)
        layout.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignCenter)

        # 轮询定时器
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_status)

        # 生成二维码
        self._generate_qr()

    def _generate_qr(self):
        try:
            resp = requests.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                headers=HEADERS, timeout=10,
            )
            data = resp.json()
            if data.get("code") != 0:
                self.status_label.setText(f"生成失败: {data.get('message')}")
                self.status_label.setStyleSheet(f"color: {C_ERROR}; font-size: 13px;")
                return

            self.qrcode_key = data["data"]["qrcode_key"]
            qr_url = data["data"]["url"]

            img = qrcode.make(qr_url)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            img_b64 = base64.b64encode(buf.getvalue()).decode()

            image = QImage.fromData(base64.b64decode(img_b64), "PNG")
            pixmap = QPixmap.fromImage(image).scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.qr_label.setPixmap(pixmap)
            self.status_label.setText("请使用 B站 App 扫码")
            self.poll_timer.start(2000)

        except Exception as e:
            self.status_label.setText(f"生成失败: {e}")
            self.status_label.setStyleSheet(f"color: {C_ERROR}; font-size: 13px;")

    def _poll_status(self):
        if not self.qrcode_key:
            return
        try:
            resp = requests.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": self.qrcode_key},
                headers=HEADERS, timeout=10,
            )
            result = resp.json()
            if result.get("code") != 0:
                self.poll_timer.stop()
                self.status_label.setText("二维码已过期")
                self.status_label.setStyleSheet(f"color: {C_ERROR}; font-size: 13px;")
                return

            poll_code = result["data"].get("code")

            if poll_code == 0:
                session = requests.Session()
                session.headers.update(HEADERS)
                confirm_url = result["data"].get("url")
                if confirm_url:
                    session.get(confirm_url, allow_redirects=True, timeout=10)

                cookie_parts = []
                for name in ["SESSDATA", "bili_jct", "DedeUserID", "sid"]:
                    val = session.cookies.get(name, domain=".bilibili.com")
                    if val:
                        cookie_parts.append(f"{name}={val}")
                for c in session.cookies:
                    if c.name not in [p.split("=")[0] for p in cookie_parts]:
                        cookie_parts.append(f"{c.name}={c.value}")

                self.cookie_result = "; ".join(cookie_parts)
                self.poll_timer.stop()
                self.status_label.setText("✅ 登录成功！")
                self.status_label.setStyleSheet(f"color: {C_SUCCESS}; font-size: 13px;")
                QTimer.singleShot(1000, self.accept)

            elif poll_code == 86090:
                self.status_label.setText("已扫码，请在手机上确认")
            elif poll_code == 86101:
                pass  # 等待扫码
            else:
                self.poll_timer.stop()
                self.status_label.setText("二维码已过期")
                self.status_label.setStyleSheet(f"color: {C_ERROR}; font-size: 13px;")

        except Exception:
            pass


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("B站评论区抽奖")
        self.setMinimumSize(640, 700)
        self.setStyleSheet(STYLE_SHEET)

        self.worker = None
        self.roll_timer = None
        self.roll_iterations = 0
        self.ROLL_MAX = 25

        self._build_ui()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(16)
        main_layout.setContentsMargins(24, 24, 24, 24)

        # 标题
        title = QLabel("B站评论区抽奖")
        title.setStyleSheet(f"""
            font-size: 24px; font-weight: bold;
            color: {C_ACCENT};
        """)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(title)

        subtitle = QLabel("从视频或动态的评论区中随机抽取幸运用户")
        subtitle.setStyleSheet(f"color: {C_TEXT2}; font-size: 13px;")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(subtitle)

        # ---- 抽奖设置 ----
        settings_group = QGroupBox("🎯 抽奖设置")
        settings_layout = QVBoxLayout(settings_group)

        # 来源类型
        self.tab_source = QTabWidget()
        tab_video = QWidget()
        tab_dynamic = QWidget()
        self.tab_source.addTab(tab_video, "📺 视频评论区")
        self.tab_source.addTab(tab_dynamic, "📢 动态评论区")
        settings_layout.addWidget(self.tab_source)

        # 目标 ID
        form1 = QFormLayout()
        self.input_target = QLineEdit()
        self.input_target.setPlaceholderText("例如: BV1xx411c7mD")
        form1.addRow(QLabel("视频 BV 号:"), self.input_target)
        settings_layout.addLayout(form1)

        # 参数行
        param_row1 = QHBoxLayout()
        self.spin_count = QSpinBox()
        self.spin_count.setRange(1, 100)
        self.spin_count.setValue(3)
        param_row1.addWidget(QLabel("中奖人数:"))
        param_row1.addWidget(self.spin_count)

        self.spin_pages = QSpinBox()
        self.spin_pages.setRange(0, 500)
        self.spin_pages.setValue(0)
        param_row1.addWidget(QLabel("最大翻页(0=全部):"))
        param_row1.addWidget(self.spin_pages)
        settings_layout.addLayout(param_row1)

        param_row2 = QHBoxLayout()
        self.spin_seed = QSpinBox()
        self.spin_seed.setRange(-1, 999999)
        self.spin_seed.setValue(-1)
        self.spin_seed.setSpecialValueText("随机")
        param_row2.addWidget(QLabel("随机种子:"))
        param_row2.addWidget(self.spin_seed)

        self.spin_delay = QDoubleSpinBox()
        self.spin_delay.setRange(0.1, 5.0)
        self.spin_delay.setValue(0.5)
        self.spin_delay.setSingleStep(0.1)
        param_row2.addWidget(QLabel("请求间隔(秒):"))
        param_row2.addWidget(self.spin_delay)
        settings_layout.addLayout(param_row2)

        # 关注筛选
        self.chk_follow = QCheckBox("仅限关注了 UP 主的用户参与")
        self.chk_follow.toggled.connect(self._toggle_cookie_area)
        settings_layout.addWidget(self.chk_follow)

        # Cookie 区域
        self.cookie_widget = QWidget()
        cookie_layout = QVBoxLayout(self.cookie_widget)
        cookie_layout.setContentsMargins(0, 0, 0, 0)
        cookie_layout.addWidget(QLabel("B站 Cookie（用于查询粉丝列表）:"))
        self.txt_cookie = QTextEdit()
        self.txt_cookie.setMaximumHeight(60)
        self.txt_cookie.setPlaceholderText("扫码登录后自动填充，或手动粘贴 Cookie")
        cookie_layout.addWidget(self.txt_cookie)

        btn_row = QHBoxLayout()
        self.btn_qr_login = QPushButton("扫码登录获取 Cookie")
        self.btn_qr_login.setObjectName("secondary")
        self.btn_qr_login.clicked.connect(self._show_qr_login)
        btn_row.addWidget(self.btn_qr_login)
        btn_row.addStretch()
        cookie_layout.addLayout(btn_row)

        hint = QLabel("提示：点击「扫码登录」使用 B站 App 扫码自动获取 Cookie")
        hint.setStyleSheet(f"color: #ff9800; font-size: 11px;")
        cookie_layout.addWidget(hint)

        self.cookie_widget.setVisible(False)
        settings_layout.addWidget(self.cookie_widget)

        # 开始按钮
        self.btn_start = QPushButton("开始抽奖")
        self.btn_start.clicked.connect(self._start_draw)
        settings_layout.addWidget(self.btn_start)

        main_layout.addWidget(settings_group)

        # ---- 进度区 ----
        self.progress_group = QGroupBox("⚙️ 抽奖进度")
        progress_layout = QVBoxLayout(self.progress_group)

        self.steps_container = QVBoxLayout()
        self.steps_container.setSpacing(0)
        progress_layout.addLayout(self.steps_container)

        self.step_widgets = {}

        # 抽取动画区
        self.draw_stage = QWidget()
        draw_layout = QVBoxLayout(self.draw_stage)
        draw_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.draw_stage.setVisible(False)

        self.draw_label = QLabel("🎰 正在抽取...")
        self.draw_label.setStyleSheet(f"color: {C_ACCENT2}; font-size: 14px; font-weight: bold;")
        self.draw_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        draw_layout.addWidget(self.draw_label)

        self.rolling_label = QLabel("---")
        self.rolling_label.setFixedSize(300, 50)
        self.rolling_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rolling_label.setStyleSheet(f"""
            background: #0f0f0f; border: 1px solid {C_ACCENT2}; border-radius: 8px;
            color: {C_ACCENT}; font-size: 20px; font-weight: bold;
        """)
        draw_layout.addWidget(self.rolling_label, alignment=Qt.AlignmentFlag.AlignCenter)

        self.revealed_container = QVBoxLayout()
        self.revealed_container.setSpacing(6)
        draw_layout.addLayout(self.revealed_container)

        progress_layout.addWidget(self.draw_stage)
        self.progress_group.setVisible(False)
        main_layout.addWidget(self.progress_group)

        # ---- 错误信息 ----
        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"""
            background: rgba(244,67,54,0.1); border: 1px solid {C_ERROR};
            color: {C_ERROR}; padding: 12px; border-radius: 8px; font-size: 14px;
        """)
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        main_layout.addWidget(self.error_label)

        # ---- 结果区 ----
        self.result_group = QGroupBox("🎉 抽奖结果")
        result_layout = QVBoxLayout(self.result_group)

        # 统计
        stats_row = QHBoxLayout()
        self.stat_comments = self._make_stat_card("0", "评论总数")
        self.stat_users = self._make_stat_card("0", "去重用户")
        self.stat_winners = self._make_stat_card("0", "中奖人数")
        stats_row.addWidget(self.stat_comments)
        stats_row.addWidget(self.stat_users)
        stats_row.addWidget(self.stat_winners)
        result_layout.addLayout(stats_row)

        # 中奖者列表
        self.winners_scroll = QScrollArea()
        self.winners_scroll.setWidgetResizable(True)
        winners_inner = QWidget()
        self.winners_layout = QVBoxLayout(winners_inner)
        self.winners_layout.setSpacing(8)
        self.winners_scroll.setWidget(winners_inner)
        result_layout.addWidget(self.winners_scroll)

        self.result_group.setVisible(False)
        main_layout.addWidget(self.result_group)

        main_layout.addStretch()

    def _make_stat_card(self, value: str, label: str) -> QWidget:
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background: {C_SURFACE2}; border-radius: 8px; padding: 14px;
            }}
        """)
        layout = QVBoxLayout(card)
        val_label = QLabel(value)
        val_label.setStyleSheet(f"color: {C_ACCENT}; font-size: 24px; font-weight: bold;")
        val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_label = QLabel(label)
        lbl_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
        lbl_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(val_label)
        layout.addWidget(lbl_label)
        card.val_label = val_label
        return card

    def _toggle_cookie_area(self, checked: bool):
        self.cookie_widget.setVisible(checked)

    def _show_qr_login(self):
        dlg = QrLoginDialog()
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.cookie_result:
            self.txt_cookie.setText(dlg.cookie_result)

    def _build_steps(self, follow_enabled: bool):
        # 清除旧步骤
        for w in self.step_widgets.values():
            w.deleteLater()
        self.step_widgets.clear()

        steps = [
            ("resolve", "解析目标", 1),
            ("fetch", "拉取评论", 2),
            ("dedup", "用户去重", 3),
        ]
        if follow_enabled:
            steps.append(("follow", "关注筛选", 4))
            steps.append(("draw", "随机抽奖", 5))
        else:
            steps.append(("draw", "随机抽奖", 4))

        for sid, title, idx in steps:
            widget = StepWidget(sid, title, idx)
            self.steps_container.addWidget(widget)
            self.step_widgets[sid] = widget

    def _set_step(self, step_id: str, state: str, detail: str = ""):
        w = self.step_widgets.get(step_id)
        if w:
            w.set_state(state, detail)

    def _start_draw(self):
        target_id = self.input_target.text().strip()
        if not target_id:
            self._show_error("请输入 BV 号或动态 ID")
            return

        source_type = "video" if self.tab_source.currentIndex() == 0 else "dynamic"
        count = self.spin_count.value()
        max_pages = self.spin_pages.value()
        seed_val = self.spin_seed.value()
        seed = None if seed_val == -1 else seed_val
        delay = self.spin_delay.value()
        follow_filter = self.chk_follow.isChecked()
        cookie = self.txt_cookie.toPlainText().strip()

        # 重置 UI
        self.error_label.setVisible(False)
        self.result_group.setVisible(False)
        self.progress_group.setVisible(True)
        self.btn_start.setEnabled(False)
        self.draw_stage.setVisible(False)

        # 清除旧中奖者卡片
        while self.revealed_container.count():
            item = self.revealed_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._build_steps(follow_filter)

        # 启动线程
        self.worker = DrawWorker({
            "source_type": source_type,
            "target_id": target_id,
            "count": count,
            "max_pages": max_pages,
            "seed": seed,
            "delay": delay,
            "follow_filter": follow_filter,
            "cookie": cookie,
        })
        self.worker.progress.connect(self._on_progress)
        self.worker.roll.connect(self._on_roll)
        self.worker.winner_reveal.connect(self._on_winner_reveal)
        self.worker.finished_result.connect(self._on_result)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    def _on_progress(self, step: str, data: dict):
        state = data.get("state", "")
        detail = data.get("detail", "")

        if step == "resolve":
            self._set_step("resolve", "active", "正在解析目标信息...")
        elif step == "resolve_done":
            self._set_step("resolve", "done", detail)
            self._set_step("fetch", "active", "正在获取评论...")
        elif step == "fetch":
            self._set_step("fetch", "active", "正在获取评论...")
        elif step == "fetching":
            self._set_step("fetch", "active", detail)
        elif step == "fetch_done":
            self._set_step("fetch", "done", detail)
            self._set_step("dedup", "active", "正在去重...")
        elif step == "dedup":
            self._set_step("dedup", "active", "正在去重...")
        elif step == "dedup_done":
            self._set_step("dedup", "done", detail)
            if "follow" in self.step_widgets:
                self._set_step("follow", "active", "正在获取粉丝列表，筛选关注者...")
            else:
                self._set_step("draw", "active", "正在随机抽取...")
        elif step == "follow":
            self._set_step("follow", "active", detail)
        elif step == "follow_progress":
            self._set_step("follow", "active", detail)
        elif step == "follow_done":
            self._set_step("follow", "done", detail)
            self._set_step("draw", "active", "正在随机抽取...")
        elif step == "follow_error":
            self._set_step("follow", "error", detail)
            self._set_step("draw", "active", "正在随机抽取...")
        elif step == "draw_start":
            self._set_step("draw", "active", detail)
            self.draw_stage.setVisible(True)
            self.rolling_label.setText("---")
            self.rolling_label.setStyleSheet(f"""
                background: #0f0f0f; border: 1px solid {C_ACCENT2}; border-radius: 8px;
                color: {C_ACCENT}; font-size: 20px; font-weight: bold;
            """)
            self.draw_label.setText(f"🎰 第 1 / {data.get('winner_count', '?')} 位中奖者")
        elif step == "draw_done":
            self._set_step("draw", "done", "抽奖完成！")

    def _on_roll(self, data: dict):
        round_num = data["round"]
        total = data["total"]
        all_names = data["all_names"]
        target_name = data["target_name"]

        self.draw_label.setText(f"🎰 第 {round_num} / {total} 位中奖者")
        self.rolling_label.setStyleSheet(f"""
            background: #0f0f0f; border: 1px solid {C_ACCENT2}; border-radius: 8px;
            color: {C_ACCENT}; font-size: 20px; font-weight: bold;
        """)
        self.rolling_label.setText(all_names[random.randint(0, len(all_names) - 1)])

        if self.roll_timer:
            self.roll_timer.stop()

        self.roll_iterations = 0
        self._roll_data = data

        def tick():
            self.roll_iterations += 1
            if self.roll_iterations >= self.ROLL_MAX:
                self.rolling_label.setText(target_name)
                self.rolling_label.setStyleSheet(f"""
                    background: #0f0f0f; border: 2px solid {C_GOLD}; border-radius: 8px;
                    color: {C_GOLD}; font-size: 22px; font-weight: bold;
                """)
                self.roll_timer.stop()
                return

            self.rolling_label.setText(all_names[random.randint(0, len(all_names) - 1)])
            progress = self.roll_iterations / self.ROLL_MAX
            interval = int(40 + 80 * progress)
            self.roll_timer.setInterval(interval)

        self.roll_timer = QTimer(self)
        self.roll_timer.timeout.connect(tick)
        self.roll_timer.start(40)

    def _on_winner_reveal(self, data: dict):
        winner = data["winner"]
        round_num = data["round"]

        card = QFrame()
        medal = "🥇" if round_num == 1 else ("🥈" if round_num == 2 else ("🥉" if round_num == 3 else f"#{round_num}"))
        card.setStyleSheet(f"""
            QFrame {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255,215,0,0.15), stop:1 rgba(255,215,0,0.05));
                border: 1px solid {C_GOLD}; border-radius: 8px;
                padding: 10px 16px;
            }}
        """)
        layout = QHBoxLayout(card)
        info = QVBoxLayout()

        name_label = QLabel(f"{medal} {winner['uname']}")
        name_label.setStyleSheet(f"color: {C_GOLD}; font-size: 15px; font-weight: bold;")
        info.addWidget(name_label)

        uid_label = QLabel(f"UID: {winner['mid']}")
        uid_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 11px;")
        info.addWidget(uid_label)

        comment_text = (winner.get("content") or "")[:40]
        if comment_text:
            comment_label = QLabel(comment_text)
            comment_label.setStyleSheet(f"color: {C_TEXT2}; font-size: 11px;")
            info.addWidget(comment_label)

        layout.addLayout(info, 1)
        self.revealed_container.addWidget(card)

    def _on_result(self, data: dict):
        # 完成所有步骤
        for sid, w in self.step_widgets.items():
            if not w.detail_label.text().startswith("✕"):
                w.set_state("done")

        self.draw_stage.setVisible(False)

        # 显示结果
        self.stat_comments.val_label.setText(str(data["total_comments"]))
        label_text = "关注者数" if data["follow_filter_enabled"] else "去重用户"
        self.stat_users.findChildren(QLabel)[1].setText(label_text)
        self.stat_users.val_label.setText(str(data["unique_count"]))
        self.stat_winners.val_label.setText(str(data["winner_count"]))

        # 中奖者列表
        while self.winners_layout.count():
            item = self.winners_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for i, w in enumerate(data["winners"]):
            medal = "🥇" if i == 0 else ("🥈" if i == 1 else ("🥉" if i == 2 else f"#{i+1}"))
            card = QFrame()
            border_color = C_GOLD if i == 0 else ("#c0c0c0" if i == 1 else ("#cd7f32" if i == 2 else C_BORDER))
            card.setStyleSheet(f"""
                QFrame {{
                    background: {C_SURFACE2}; border: 1px solid {border_color};
                    border-radius: 10px; padding: 14px 16px;
                }}
            """)
            h = QHBoxLayout(card)

            rank = QLabel(medal)
            rank.setFixedSize(32, 32)
            rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rank.setStyleSheet(f"font-size: 18px; font-weight: bold;")
            h.addWidget(rank)

            info = QVBoxLayout()
            name = QLabel(w["uname"])
            name.setStyleSheet(f"color: {C_TEXT}; font-size: 15px; font-weight: 600;")
            info.addWidget(name)
            uid = QLabel(f"UID: {w['mid']}")
            uid.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
            info.addWidget(uid)
            comment = (w.get("content") or "")[:50]
            if comment:
                c = QLabel(comment)
                c.setStyleSheet(f"color: {C_TEXT2}; font-size: 12px;")
                info.addWidget(c)
            h.addLayout(info, 1)
            self.winners_layout.addWidget(card)

        self.winners_layout.addStretch()
        self.result_group.setVisible(True)
        self.btn_start.setEnabled(True)

    def _on_error(self, msg: str):
        self._set_step("resolve", "error", msg)
        self.error_label.setText("❌ " + msg)
        self.error_label.setVisible(True)
        self.btn_start.setEnabled(True)
        self.draw_stage.setVisible(False)

    def _show_error(self, msg: str):
        self.error_label.setText("❌ " + msg)
        self.error_label.setVisible(True)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # 强制暗色调色板
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0f0f0f"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#1a1a1a"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#252525"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#252525"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#e8e8e8"))
    app.setPalette(palette)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())
