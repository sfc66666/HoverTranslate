"""
全局鼠标钩子 —— 检测"鼠标拖选文本"动作。

与 CopyTranslator dragCopy 机制对比：
  CopyTranslator: 鼠标松开 → 模拟 Ctrl+C → 读剪贴板
  本实现:      鼠标松开 → 延迟 200ms → UIA 直接读选中文本（零剪贴板）

状态机：
  IDLE → (mousedown) → PRESSED → (move > threshold) → DRAGGING
  DRAGGING → (mouseup) → 触发延迟定时器
  延迟定时器到期 → 调用回调 → IDLE

特性：
  - 区分"点击"和"拖选"（位移阈值）
  - 防抖延迟（等应用完成选中渲染）
  - 冷却时间（防止连续高频触发）
  - 支持暂停/恢复（输入法组合框打开时暂停）
"""

import ctypes
import ctypes.wintypes as wintypes
import logging
import threading
import time
from enum import Enum, auto
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ============================================================
# Windows API 常量 & 类型
# ============================================================

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WH_MOUSE_LL = 14

WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207

# 低级鼠标钩子结构
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


# 钩子回调函数类型
HOOK_PROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_long,  # LRESULT
    ctypes.c_int,   # nCode
    wintypes.WPARAM, # wParam
    ctypes.POINTER(MSLLHOOKSTRUCT)  # lParam
)


# ============================================================
# 选择状态机
# ============================================================

class State(Enum):
    IDLE = auto()
    PRESSED = auto()
    DRAGGING = auto()
    COOLDOWN = auto()  # 冷却中


class SelectionDetector:
    """
    检测鼠标拖选文本事件。

    Args:
        on_selection: 选中文本回调 (当用户完成拖选后调用)
        min_drag_distance: 最小拖拽距离（像素），低于此值视为点击
        debounce_ms: 防抖延迟（ms）— 松手后等这么久再读选中文本
        cooldown_ms: 冷却时间（ms）— 两次触发的最小间隔
    """

    def __init__(self,
                 on_selection: Callable[[], None],
                 min_drag_distance: int = 8,
                 debounce_ms: int = 200,
                 cooldown_ms: int = 800):
        self._on_selection = on_selection
        self._min_drag_distance = min_drag_distance
        self._debounce_ms = debounce_ms
        self._cooldown_ms = cooldown_ms

        # 状态
        self._state = State.IDLE
        self._press_x = 0
        self._press_y = 0
        self._last_trigger_time = 0.0
        self._debounce_timer: Optional[threading.Timer] = None

        # 暂停标志（输入法激活等场景）
        self._paused = False
        self._lock = threading.Lock()

    def handle_mouse_event(self, wParam: int, pt_x: int, pt_y: int) -> bool:
        """
        处理鼠标事件。

        Returns:
            True 如果事件被"消费"（触发了选择回调）
        """
        with self._lock:
            if self._paused:
                return False

            if wParam == WM_LBUTTONDOWN:
                return self._on_press(pt_x, pt_y)
            elif wParam == WM_MOUSEMOVE:
                return self._on_move(pt_x, pt_y)
            elif wParam == WM_LBUTTONUP:
                return self._on_release(pt_x, pt_y)
            # 其他按键（右键/中键）→ 取消当前选择
            elif wParam in (WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                self._reset()
        return False

    def _on_press(self, x: int, y: int) -> bool:
        self._cancel_debounce()
        self._state = State.PRESSED
        self._press_x = x
        self._press_y = y
        return False

    def _on_move(self, x: int, y: int) -> bool:
        if self._state != State.PRESSED:
            return False

        dx = x - self._press_x
        dy = y - self._press_y
        if dx * dx + dy * dy >= self._min_drag_distance ** 2:
            self._state = State.DRAGGING
        return False

    def _on_release(self, x: int, y: int) -> bool:
        if self._state in (State.PRESSED, State.DRAGGING):
            if self._state == State.DRAGGING:
                # 检查冷却
                now = time.time()
                if now - self._last_trigger_time < self._cooldown_ms / 1000.0:
                    logger.debug("冷却中，跳过")
                    self._reset()
                    return False

                self._last_trigger_time = now
                # 延迟回调（等待应用渲染选中文本）
                self._debounce_timer = threading.Timer(
                    self._debounce_ms / 1000.0,
                    self._fire
                )
                self._debounce_timer.daemon = True
                self._debounce_timer.start()
                self._state = State.COOLDOWN
                return True
            else:
                # 纯点击，不算选择
                self._reset()
        return False

    def _fire(self):
        """防抖定时器到期 → 触发回调"""
        try:
            logger.debug("防抖到期，触发选择回调")
            self._on_selection()
        except Exception as e:
            logger.error(f"选择回调异常: {e}", exc_info=True)
        finally:
            self._state = State.IDLE

    def _reset(self):
        self._cancel_debounce()
        self._state = State.IDLE

    def _cancel_debounce(self):
        if self._debounce_timer and self._debounce_timer.is_alive():
            self._debounce_timer.cancel()
        self._debounce_timer = None

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self):
        """暂停检测（例如输入法激活时）"""
        with self._lock:
            self._paused = True
            self._reset()
        logger.debug("鼠标钩子已暂停")

    def resume(self):
        """恢复检测"""
        with self._lock:
            self._paused = False
        logger.debug("鼠标钩子已恢复")


# ============================================================
# 低级鼠标钩子
# ============================================================

class MouseHook:
    """
    全局低级鼠标钩子（WH_MOUSE_LL）。

    需要在有消息循环的线程中运行。
    """

    def __init__(self, detector: SelectionDetector):
        self._detector = detector
        self._hook_handle = None
        self._hook_proc = HOOK_PROC_TYPE(self._hook_callback)
        self._running = False
        self._installed = False

    def install(self):
        """安装钩子（需要管理员权限）"""
        if self._installed:
            return

        h_module = kernel32.GetModuleHandleW(None)
        self._hook_handle = user32.SetWindowsHookExW(
            WH_MOUSE_LL,
            self._hook_proc,
            h_module,
            0  # 0 = 全局钩子（对所有线程）
        )

        if not self._hook_handle:
            error = ctypes.get_last_error()
            raise OSError(
                f"安装鼠标钩子失败 (错误码: {error})。"
                f"请以管理员身份运行，或检查杀毒软件是否拦截。"
            )

        self._installed = True
        logger.info("全局鼠标钩子已安装")

    def uninstall(self):
        """卸载钩子"""
        if self._hook_handle:
            user32.UnhookWindowsHookEx(self._hook_handle)
            self._hook_handle = None
        self._installed = False
        logger.info("全局鼠标钩子已卸载")

    def _hook_callback(self, nCode: int, wParam: int, lParam) -> int:
        """
        钩子回调（在钩子线程中执行，不是主线程也不是 Python 线程）。

        注意：此回调必须快速返回，不能在此做耗时操作。
        """
        try:
            if nCode >= 0:
                p = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT))
                pt_x = p.contents.pt.x
                pt_y = p.contents.pt.y
                # 交给 detector 处理（只做轻量状态机）
                self._detector.handle_mouse_event(wParam, pt_x, pt_y)
        except Exception:
            pass  # 钩子中不能抛异常

        # 必须调用下一个钩子
        return user32.CallNextHookEx(self._hook_handle, nCode, wParam, lParam)

    @property
    def is_installed(self) -> bool:
        return self._installed
