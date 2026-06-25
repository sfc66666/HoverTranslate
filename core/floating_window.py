"""
翻译悬浮窗。

特性：
  - 单例模式，反复触发复用同一窗口（不叠加）
  - 主线程安全（所有 tkinter 操作通过 root.after 调度）
  - 自动定位到鼠标附近
  - 点击/ESC 关闭，超时自动隐藏
  - 支持"钉住"模式（不自动消失）
  - 可拖拽移动
"""

import logging
import tkinter as tk
from typing import Optional, Callable

logger = logging.getLogger(__name__)


class FloatingWindow:
    """
    翻译悬浮窗（单例）。

    线程安全说明：
      所有 tkinter 操作必须通过 show()/hide() 方法，
      这些方法内部用 root.after() 调度到主线程。
    """

    # 配色
    COLORS = {
        "bg": "#1e1f22",        # 暗色背景
        "fg": "#e3e5e8",        # 浅色文字
        "accent": "#5865f2",    # 强调色（Discord 蓝）
        "border": "#3f4147",    # 边框
        "close_btn": "#ed4245", # 关闭按钮红
        "pin_active": "#f0b232",# 钉住激活色
        "copy_btn": "#3ba55d",  # 复制按钮绿
    }

    _instance: Optional["FloatingWindow"] = None

    def __init__(self, root: tk.Tk):
        """
        Args:
            root: Tkinter 根窗口（必须是主线程的 Tk 实例）
        """
        if FloatingWindow._instance is not None:
            raise RuntimeError("FloatingWindow 是单例，请用 FloatingWindow.instance()")

        self.root = root
        self._window: Optional[tk.Toplevel] = None
        self._label: Optional[tk.Label] = None
        self._status_bar: Optional[tk.Label] = None
        self._hide_timer: Optional[str] = None  # after id
        self._pinned = False
        self._visible = False
        self._drag_x = 0
        self._drag_y = 0

        # 回调
        self.on_pin_toggle: Optional[Callable[[bool], None]] = None
        self.on_copy: Optional[Callable[[str], None]] = None
        self.on_save: Optional[Callable[[str, str], None]] = None  # (original, translation)

        # 当前显示的内容
        self._current_text: str = ""
        self._current_original: str = ""

        # 在主线程创建窗口
        self._create_window()

        FloatingWindow._instance = self
        logger.info("悬浮窗已初始化")

    @classmethod
    def instance(cls) -> Optional["FloatingWindow"]:
        return cls._instance

    # ================================================================
    # 窗口创建
    # ================================================================

    def _create_window(self):
        """在主线程创建窗口结构（只调用一次）"""
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)          # 无标题栏
        win.attributes("-topmost", True)    # 置顶
        win.attributes("-alpha", 0.94)      # 半透明
        win.withdraw()                       # 初始隐藏

        # 防止窗口失焦时隐藏
        win.bind("<FocusOut>", lambda e: None)

        # ---- 顶部拖拽栏 ----
        title_bar = tk.Frame(win, bg=self.COLORS["border"], height=18, cursor="fleur")
        title_bar.pack(fill="x", side="top")
        title_bar.bind("<Button-1>", self._on_drag_start)
        title_bar.bind("<B1-Motion>", self._on_drag_move)

        # 钉住按钮
        self._pin_btn = tk.Label(
            title_bar, text="📌", bg=self.COLORS["border"], fg="#888",
            font=("Segoe UI", 9), cursor="hand2",
            width=2, anchor="center"
        )
        self._pin_btn.place(relx=0.0, rely=0.5, anchor="w", x=4)
        self._pin_btn.bind("<Button-1>", self._toggle_pin)

        # 关闭按钮
        close_btn = tk.Label(
            title_bar, text="✕", bg=self.COLORS["border"], fg="#888",
            font=("Segoe UI", 9, "bold"), cursor="hand2",
            width=2, anchor="center"
        )
        close_btn.place(relx=1.0, rely=0.5, anchor="e", x=-4)
        close_btn.bind("<Button-1>", lambda e: self.hide())
        close_btn.bind("<Enter>", lambda e: close_btn.config(fg=self.COLORS["close_btn"]))
        close_btn.bind("<Leave>", lambda e: close_btn.config(fg="#888"))

        # ---- 翻译文本区 ----
        text_frame = tk.Frame(win, bg=self.COLORS["bg"], padx=12, pady=10)
        text_frame.pack(fill="both", expand=True)

        self._label = tk.Label(
            text_frame,
            text="",
            bg=self.COLORS["bg"],
            fg=self.COLORS["fg"],
            font=("Microsoft YaHei", 10),
            wraplength=380,
            justify="left",
            anchor="w"
        )
        self._label.pack(fill="both", expand=True)

        # ---- 底部状态栏 ----
        bottom_frame = tk.Frame(win, bg=self.COLORS["border"], height=22)
        bottom_frame.pack(fill="x", side="bottom")

        self._status_bar = tk.Label(
            bottom_frame,
            text="",
            bg=self.COLORS["border"],
            fg="#888",
            font=("Segoe UI", 8),
            anchor="w",
            padx=6
        )
        self._status_bar.pack(side="left", fill="x", expand=True)

        # 收藏按钮
        save_btn = tk.Label(
            bottom_frame,
            text="⭐",
            bg=self.COLORS["border"],
            fg="#888",
            font=("Segoe UI", 9),
            cursor="hand2",
            width=2, anchor="center"
        )
        save_btn.pack(side="right", padx=(0, 2))
        save_btn.bind("<Button-1>", self._on_save_click)
        save_btn.bind("<Enter>", lambda e: save_btn.config(fg="#f0b232"))
        save_btn.bind("<Leave>", lambda e: save_btn.config(fg="#888"))
        self._save_btn = save_btn

        # 复制按钮
        copy_btn = tk.Label(
            bottom_frame,
            text="📋",
            bg=self.COLORS["border"],
            fg="#888",
            font=("Segoe UI", 9),
            cursor="hand2",
            width=2, anchor="center"
        )
        copy_btn.pack(side="right", padx=(0, 2))
        copy_btn.bind("<Button-1>", self._on_copy_click)
        copy_btn.bind("<Enter>", lambda e: copy_btn.config(fg=self.COLORS["copy_btn"]))
        copy_btn.bind("<Leave>", lambda e: copy_btn.config(fg="#888"))

        # 绑定全局事件
        win.bind("<Escape>", lambda e: self.hide())
        win.bind("<Button-1>", lambda e: self.hide() if e.widget == self._label else None)

        self._window = win

    # ================================================================
    # 显示/隐藏
    # ================================================================

    def show(self, text: str, original: str = "", status: str = "", duration_ms: int = 15000):
        """
        显示翻译文本（线程安全 — 可在任意线程调用）。

        Args:
            text: 翻译后的文本
            original: 原文（用于收藏）
            status: 状态栏文字 (如 "中→英 · 0.3s")
            duration_ms: 自动隐藏时间（毫秒），0=不自动隐藏
        """
        self._current_text = text
        self._current_original = original
        self._root_after(lambda: self._show_impl(text, status, duration_ms))

    def _show_impl(self, text: str, status: str, duration_ms: int):
        """在主线程执行实际的显示逻辑"""
        if self._window is None:
            return

        # 更新文本
        self._label.config(text=text)
        self._status_bar.config(text=status if status else " ")

        # 自动调整窗口大小
        self._window.update_idletasks()

        # 定位到鼠标附近
        x, y = self._window.winfo_pointerxy()
        # 确保不超出屏幕
        screen_w = self._window.winfo_screenwidth()
        screen_h = self._window.winfo_screenheight()
        win_w = self._window.winfo_reqwidth()
        win_h = self._window.winfo_reqheight()

        target_x = x + 20
        target_y = y + 10

        # 右边界检查
        if target_x + win_w > screen_w - 20:
            target_x = screen_w - win_w - 20
        # 下边界检查
        if target_y + win_h > screen_h - 20:
            target_y = y - win_h - 10  # 显示在鼠标上方

        self._window.geometry(f"+{target_x}+{target_y}")

        # 显示
        if not self._visible:
            self._window.deiconify()
            self._visible = True
        self._window.lift()

        # 自动隐藏
        self._cancel_hide_timer()
        if not self._pinned and duration_ms > 0:
            self._hide_timer = self._window.after(duration_ms, self.hide)

    def hide(self):
        """隐藏窗口（线程安全）"""
        self._root_after(self._hide_impl)

    def _hide_impl(self):
        if self._window and self._visible:
            self._window.withdraw()
            self._visible = False
            self._cancel_hide_timer()

    # ================================================================
    # 钉住
    # ================================================================

    def _toggle_pin(self, event=None):
        self._pinned = not self._pinned
        if self._pinned:
            self._pin_btn.config(fg=self.COLORS["pin_active"])
            self._cancel_hide_timer()
            if self._status_bar:
                self._status_bar.config(text="📌 已钉住 · 点击 ✕ 或 ESC 关闭")
        else:
            self._pin_btn.config(fg="#888")
            if self._status_bar:
                self._status_bar.config(text=" ")

        if self.on_pin_toggle:
            self.on_pin_toggle(self._pinned)

    # ================================================================
    # 拖拽
    # ================================================================

    def _on_drag_start(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag_move(self, event):
        if self._window:
            dx = event.x - self._drag_x
            dy = event.y - self._drag_y
            x = self._window.winfo_x() + dx
            y = self._window.winfo_y() + dy
            self._window.geometry(f"+{x}+{y}")

    # ================================================================
    # 复制
    # ================================================================

    def _on_save_click(self, event=None):
        """收藏当前翻译到生词本"""
        if self.on_save and self._current_original and self._current_text:
            ok = self.on_save(self._current_original, self._current_text)
            if ok and self._status_bar:
                self._save_btn.config(fg="#f0b232")
                original_status = self._status_bar.cget("text")
                self._status_bar.config(text="[OK] 已收藏到生词本!")
                self._window.after(1500, lambda: (
                    self._status_bar.config(text=original_status),
                    self._save_btn.config(fg="#888")
                ))
        else:
            logger.debug("无内容可收藏")

    def _on_copy_click(self, event=None):
        """复制翻译结果到剪贴板（这是唯一碰剪贴板的地方——用户主动操作）"""
        try:
            import pyperclip
            pyperclip.copy(self._current_text)
            # 反馈
            if self._status_bar:
                original = self._status_bar.cget("text")
                self._status_bar.config(text="[OK] 已复制!")
                self._window.after(1500, lambda: self._status_bar.config(text=original))
        except Exception as e:
            logger.warning(f"复制失败: {e}")

    # ================================================================
    # 工具方法
    # ================================================================

    def _root_after(self, fn, delay_ms: int = 0):
        """线程安全地在主线程执行函数"""
        self.root.after(delay_ms, fn)

    def _cancel_hide_timer(self):
        if self._hide_timer is not None and self._window:
            try:
                self._window.after_cancel(self._hide_timer)
            except Exception:
                pass
            self._hide_timer = None

    @property
    def is_pinned(self) -> bool:
        return self._pinned

    @property
    def is_visible(self) -> bool:
        return self._visible
