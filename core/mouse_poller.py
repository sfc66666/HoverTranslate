"""
轮询式鼠标检测器 —— 无需管理员权限的降级方案。

与 mouse_hook 的区别：
  mouse_hook:   SetWindowsHookEx(WH_MOUSE_LL) → 需要管理员权限，事件驱动
  mouse_poller: GetAsyncKeyState 轮询 → 无需管理员，50ms 定时器

原理：
  每 50ms 检查鼠标左键状态:
    - 从"按下"到"弹起" + 期间有位移 → 判定为拖选完成
    - 延迟 200ms 后触发回调（等待应用渲染选中文本）

限制：
  - 极低 CPU 开销 (~0.1%)
  - 只能检测左键拖选（右键/中键忽略）
  - 在超高负载下可能漏事件（极端情况）
"""

import ctypes
import ctypes.wintypes as wintypes
import logging
import threading
import time
from enum import Enum, auto
from typing import Callable, Optional

logger = logging.getLogger(__name__)

user32 = ctypes.windll.user32

VK_LBUTTON = 0x01


class PollState(Enum):
    IDLE = auto()
    PRESSED = auto()
    DRAGGING = auto()


class MousePoller:
    """
    轮询式鼠标拖选检测器（无需管理员权限）。

    Args:
        on_selection: 拖选完成回调
        poll_interval_ms: 轮询间隔 (默认 50ms)
        min_drag_distance: 最小拖拽像素
        debounce_ms: 松手后延迟
        cooldown_ms: 两次触发最小间隔
    """

    def __init__(self,
                 on_selection: Callable[[], None],
                 poll_interval_ms: int = 50,
                 min_drag_distance: int = 8,
                 debounce_ms: int = 200,
                 cooldown_ms: int = 1000):
        self._on_selection = on_selection
        self._poll_interval_ms = poll_interval_ms
        self._min_drag_distance = min_drag_distance
        self._debounce_ms = debounce_ms
        self._cooldown_ms = cooldown_ms

        # 状态
        self._state = PollState.IDLE
        self._press_x = 0
        self._press_y = 0
        self._last_trigger_time = 0.0
        self._debounce_timer: Optional[threading.Timer] = None

        # 控制
        self._running = False
        self._paused = False
        self._poll_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # ================================================================
    # 轮询循环
    # ================================================================

    def start(self):
        """启动轮询线程"""
        if self._running:
            return
        self._running = True
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True, name="MousePoller")
        self._poll_thread.start()
        logger.info(f"鼠标轮询已启动 (间隔 {self._poll_interval_ms}ms)")

    def stop(self):
        """停止轮询"""
        self._running = False
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        self._cancel_debounce()
        logger.info("鼠标轮询已停止")

    def _poll_loop(self):
        """主轮询循环（在后台线程运行）"""
        while self._running:
            try:
                time.sleep(self._poll_interval_ms / 1000.0)
                if self._paused:
                    continue
                self._check_mouse()
            except Exception as e:
                logger.error(f"轮询异常: {e}", exc_info=True)

    def _check_mouse(self):
        """检查鼠标状态"""
        # GetAsyncKeyState: 最高位=当前按下，最低位=上次调用后到现在的变化
        key_state = user32.GetAsyncKeyState(VK_LBUTTON)
        is_down = (key_state & 0x8000) != 0

        # 获取鼠标位置
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x, y = pt.x, pt.y

        with self._lock:
            if is_down and self._state == PollState.IDLE:
                # 按下
                self._state = PollState.PRESSED
                self._press_x = x
                self._press_y = y
                self._cancel_debounce()

            elif is_down and self._state == PollState.PRESSED:
                # 移动中
                dx = x - self._press_x
                dy = y - self._press_y
                if dx * dx + dy * dy >= self._min_drag_distance ** 2:
                    self._state = PollState.DRAGGING

            elif not is_down and self._state in (PollState.PRESSED, PollState.DRAGGING):
                # 弹起
                if self._state == PollState.DRAGGING:
                    now = time.time()
                    if now - self._last_trigger_time >= self._cooldown_ms / 1000.0:
                        self._last_trigger_time = now
                        self._schedule_callback()
                self._state = PollState.IDLE

    # ================================================================
    # 回调
    # ================================================================

    def _schedule_callback(self):
        """延迟触发（等待应用渲染）"""
        self._debounce_timer = threading.Timer(
            self._debounce_ms / 1000.0,
            self._fire
        )
        self._debounce_timer.daemon = True
        self._debounce_timer.start()

    def _fire(self):
        try:
            logger.debug("轮询检测到选择完成")
            self._on_selection()
        except Exception as e:
            logger.error(f"选择回调异常: {e}", exc_info=True)

    def _cancel_debounce(self):
        if self._debounce_timer and self._debounce_timer.is_alive():
            self._debounce_timer.cancel()
        self._debounce_timer = None

    # ================================================================
    # 控制
    # ================================================================

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self):
        self._paused = True
        self._cancel_debounce()

    def resume(self):
        self._paused = False

    @property
    def is_running(self) -> bool:
        return self._running
