"""
零剪贴板文本捕获 —— 用 Windows UI Automation 直接读取选中文本。

策略（按优先级降级）：
  1. UIA TextPattern.GetSelection()  — 现代应用 (Chrome/VSCode/Edge/Office)
  2. UIA TextChildPattern + GetText   — 浏览器内嵌文本
  3. Win32 EM_GETSEL + WM_GETTEXT     — 传统 Win32 编辑框
  4. 兜底：不碰剪贴板，返回 None（由上层决定是否 fallback 到复制方案）

CopyTranslator 参考：它主要是剪贴板方案；dragCopy 实为模拟 Ctrl+C。
本模块彻底不走剪贴板。
"""

import ctypes
import ctypes.wintypes as wintypes
import logging
import time
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# ============================================================
# Windows API 常量
# ============================================================
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
EM_GETSEL = 0x00B0
EM_GETSELTEXT = 0x043E  # 需要 comctl32 v6

# UIA 常量（直接定义，避免依赖 comtypes）
UIA_TextPatternId = 10014
UIA_ValuePatternId = 10002
UIA_TextChildPatternId = 10026
UIA_IsTextPatternAvailablePropertyId = 30020
UIA_IsValuePatternAvailablePropertyId = 30006


# ============================================================
# UIAutomation 方式（主力）
# ============================================================

def _get_selected_text_uia() -> Optional[str]:
    """
    使用 UIAutomation TextPattern 获取选中文本。
    适用于：Chrome, Edge, Firefox, VS Code, Office, 大部分现代应用。
    """
    try:
        import uiautomation as auto
    except ImportError:
        logger.debug("uiautomation 未安装，跳过 UIA 方案")
        return None

    try:
        # 获取当前焦点控件
        control = auto.GetFocusedControl()
        if not control:
            logger.debug("UIA: 无法获取焦点控件")
            return None

        # ---- 方案 A：TextPattern（主流方案） ----
        try:
            text_pattern = control.GetPattern(auto.PatternId.TextPattern)
            if text_pattern:
                selections = text_pattern.GetSelection()
                if selections:
                    texts = []
                    for sel_range in selections:
                        t = sel_range.GetText(-1)  # -1 = 全部文本
                        if t:
                            texts.append(t)
                    if texts:
                        result = ' '.join(texts).strip()
                        if result:
                            logger.debug(f"UIA TextPattern 捕获: {result[:60]}...")
                            return result
        except Exception:
            logger.debug("UIA TextPattern 失败，尝试备用方案", exc_info=True)

        # ---- 方案 B：TextChildPattern（浏览器内嵌文本） ----
        try:
            # 递归在子树中查找TextPattern
            def find_text_in_subtree(elem, depth=0):
                if depth > 3:
                    return None
                try:
                    tp = elem.GetPattern(auto.PatternId.TextPattern)
                    if tp:
                        sel = tp.GetSelection()
                        if sel and sel[0].GetText(-1).strip():
                            return sel[0].GetText(-1).strip()
                except Exception:
                    pass
                try:
                    for child in elem.GetChildren():
                        r = find_text_in_subtree(child, depth + 1)
                        if r:
                            return r
                except Exception:
                    pass
                return None

            subtree_result = find_text_in_subtree(control)
            if subtree_result:
                logger.debug(f"UIA TextChildPattern 捕获: {subtree_result[:60]}...")
                return subtree_result
        except Exception:
            logger.debug("UIA TextChildPattern 失败", exc_info=True)

        return None

    except Exception as e:
        logger.warning(f"UIA 捕获异常: {e}")
        return None


# ============================================================
# Win32 EM_GETSEL 方式（传统编辑框降级）
# ============================================================

def _get_selected_text_win32() -> Optional[str]:
    """
    通过 Win32 消息获取传统 Edit/RichEdit 控件的选中文本。
    完全不碰剪贴板。
    """
    try:
        # 获取前景窗口的焦点控件
        fg_hwnd = user32.GetForegroundWindow()
        focused_hwnd = user32.GetFocus()

        if not focused_hwnd:
            logger.debug("Win32: 无法获取焦点控件句柄")
            return None

        # 获取选中范围
        # EM_GETSEL: wParam=start_ptr, lParam=end_ptr
        start = wintypes.DWORD()
        end = wintypes.DWORD()
        user32.SendMessageW(focused_hwnd, EM_GETSEL,
                            ctypes.byref(start), ctypes.byref(end))

        sel_start = start.value
        sel_end = end.value

        if sel_start >= sel_end:
            logger.debug("Win32: 无选中文本（光标位置）")
            return None

        # 获取控件文本总长度
        text_len = user32.SendMessageW(focused_hwnd, WM_GETTEXTLENGTH, 0, 0)
        if text_len <= 0 or text_len > 10000:
            return None

        # 获取全部文本
        buf = ctypes.create_unicode_buffer(text_len + 2)
        user32.SendMessageW(focused_hwnd, WM_GETTEXT, text_len + 1, ctypes.byref(buf))

        full_text = buf.value
        if not full_text:
            return None

        # 截取选中部分
        selected = full_text[sel_start:sel_end].strip()

        if selected:
            logger.debug(f"Win32 EM_GETSEL 捕获: {selected[:60]}...")
            return selected

        return None

    except Exception as e:
        logger.debug(f"Win32 捕获异常: {e}")
        return None


# ============================================================
# 主入口
# ============================================================

def get_selected_text() -> Optional[str]:
    """
    获取当前选中文本（完全不碰剪贴板）。

    优先级：
      1. UIA TextPattern（现代应用）
      2. UIA 子树搜索（浏览器）
      3. Win32 EM_GETSEL（传统控件）

    Returns:
        选中文本，获取失败返回 None
    """
    # 方案 1+2：UIA（含子树降级）
    text = _get_selected_text_uia()
    if text:
        return text

    # 方案 3：Win32 传统控件
    text = _get_selected_text_win32()
    if text:
        return text

    logger.debug("所有方案均未获取到选中文本")
    return None


def get_focused_app_info() -> Tuple[Optional[str], Optional[str]]:
    """获取当前焦点应用信息（调试用）"""
    try:
        import uiautomation as auto
        control = auto.GetFocusedControl()
        if control:
            name = control.Name
            control_type = str(control.ControlTypeName) if hasattr(control, 'ControlTypeName') else 'Unknown'
            return name, control_type
    except Exception:
        pass
    return None, None


# ============================================================
# 自检
# ============================================================

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    print("=" * 50)
    print("  文本捕获模块自检")
    print("  请在任意应用选中一段文字，然后回到这里按 Enter")
    print("=" * 50)
    input()

    app_name, app_type = get_focused_app_info()
    print(f"\n当前焦点应用: {app_name} ({app_type})")

    text = get_selected_text()
    if text:
        print(f"\n[OK] 捕获成功！\n---\n{text}\n---")
    else:
        print("\n[!!] 捕获失败，尝试 fallback...")
        # 不在这里做 fallback，留给上层
