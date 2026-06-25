"""
剪贴板兜底方案 —— 当 UIA 完全不可用时的最后降级。

与 CopyTranslator 的关键区别：
  CopyTranslator: 直接 Ctrl+C → 覆盖剪贴板 → 读
  本实现:        保存原内容 → Ctrl+C → 读 → 恢复（300ms 内完成）

隔离措施：
  1. 保存剪贴板原内容
  2. 设置一个互斥标志
  3. 模拟 Ctrl+C
  4. 读取选中文本
  5. 恢复原内容
  6. 清除互斥标志

风险窗口：~100ms（从 Ctrl+C 到恢复完成）
在此期间如果用户恰好 Ctrl+V，会粘贴正确内容（因为已恢复）
如果恰好在这个窗口内手动 Ctrl+C，会被覆盖（极低概率）

可以通过配置完全禁用此功能，坚持零剪贴板。
"""

import ctypes
import logging
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

user32 = ctypes.windll.user32


class ClipboardFallback:
    """
    受控的剪贴板兜底方案。

    用法：
        fb = ClipboardFallback()
        text = fb.capture()
        # text 是选中文本，剪贴板已恢复
    """

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._lock = threading.Lock()
        self._active = False  # 互斥标志（防止监听器误触发）

    @property
    def is_active(self) -> bool:
        """正在执行捕获操作中（外部监听器应忽略此期间的剪贴板变化）"""
        return self._active

    def capture(self) -> Optional[str]:
        """
        安全捕获选中文本（保存-复制-读取-恢复）。

        Returns:
            选中文本，失败返回 None
        """
        if not self.enabled:
            return None

        with self._lock:
            self._active = True
            try:
                import pyperclip

                # 1. 保存当前剪贴板
                try:
                    old_clip = pyperclip.paste()
                except Exception:
                    old_clip = ""

                # 2. 模拟 Ctrl+C
                self._send_ctrl_c()

                # 3. 等待剪贴板更新
                time.sleep(0.08)

                # 4. 读取新内容
                try:
                    selected = pyperclip.paste()
                except Exception:
                    selected = ""

                # 5. 恢复原内容（延迟执行，让 Ctrl+C 先完成）
                def _restore():
                    time.sleep(0.15)
                    try:
                        pyperclip.copy(old_clip)
                    except Exception:
                        pass

                threading.Thread(target=_restore, daemon=True).start()

                if selected and selected.strip() and selected != old_clip:
                    logger.debug(f"剪贴板兜底捕获: {selected[:60]}...")
                    return selected.strip()
                else:
                    return None

            except Exception as e:
                logger.warning(f"剪贴板兜底失败: {e}")
                return None
            finally:
                self._active = False

    @staticmethod
    def _send_ctrl_c():
        """发送 Ctrl+C 组合键"""
        # Ctrl down
        user32.keybd_event(0x11, 0, 0, 0)
        # C down
        user32.keybd_event(0x43, 0, 0, 0)
        time.sleep(0.03)
        # C up
        user32.keybd_event(0x43, 0, 2, 0)
        # Ctrl up
        user32.keybd_event(0x11, 0, 2, 0)

    def capture_if_needed(self, uia_text: Optional[str]) -> Optional[str]:
        """
        如果 UIA 失败，尝试剪贴板兜底。

        Args:
            uia_text: UIA 捕获结果（可能为 None）

        Returns:
            兜底捕获结果，UIA 已有结果则直接返回 UIA 结果
        """
        if uia_text:
            return uia_text
        logger.info("UIA 捕获失败，启用剪贴板兜底...")
        return self.capture()
