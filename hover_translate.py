#!/usr/bin/env python3
"""
🖱️ HoverTranslate — 选中即翻译（零剪贴板方案）

选中任意英文/中文文本 → 松手自动弹出翻译悬浮窗

技术栈：
  - Windows UI Automation: 直接读选中文本，不碰剪贴板
  - 全局低级鼠标钩子: 检测"拖选"动作
  - DeepSeek API: 自然翻译，去 AI 味
  - Tkinter 悬浮窗: 主线程安全，单例复用

用法：
  python hover_translate.py              # 正常启动
  python hover_translate.py --debug      # 调试模式（详细日志）
  python hover_translate.py --status     # 查看配置状态

管理员权限：
  SetWindowsHookEx(WH_MOUSE_LL) 需要管理员权限。
  右键 → 以管理员身份运行终端，或编译后设置 manifest。

参考项目：CopyTranslator (github.com/CopyTranslator/CopyTranslator)
"""

import argparse
import logging
import signal
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent))

from core.config import load_config, config_status, apply_provider_preset, AppConfig
from core.text_capture import get_selected_text
from core.clipboard_fallback import ClipboardFallback
from core.translate_engine import TranslateEngine, detect_language
from core.floating_window import FloatingWindow
from core.mouse_hook import SelectionDetector, MouseHook
from core.mouse_poller import MousePoller
from core.vocab import save_entry

# ============================================================
# 日志
# ============================================================

def setup_logging(debug: bool = False):
    level = logging.DEBUG if debug else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    datefmt = "%H:%M:%S"
    logging.basicConfig(level=level, format=fmt, datefmt=datefmt)

logger = logging.getLogger("hover_translate")

# ============================================================
# 应用主类
# ============================================================

class HoverTranslateApp:
    """
    应用主控制器。

    协调：鼠标钩子 → 文本捕获 → 翻译 → 悬浮窗
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self.engine: TranslateEngine = None
        self.window: FloatingWindow = None
        self.detector: SelectionDetector = None
        self.hook: MouseHook = None
        self.poller: MousePoller = None     # 非管理员降级方案
        self.root: tk.Tk = None
        self.clipboard_fb: ClipboardFallback = None   # 兜底方案

        # 统计
        self._translate_count = 0
        self._start_time = time.time()

    # ================================================================
    # 初始化
    # ================================================================

    def initialize(self):
        """初始化所有组件（在主线程调用）"""
        # 1. 翻译引擎
        if not self.config.api_key:
            print("\n" + "=" * 50)
            print("  [!] 请先设置 DeepSeek API Key！")
            print("=" * 50)
            print("  方式一（推荐）: 设置环境变量")
            print("    PowerShell: $env:DEEPSEEK_API_KEY='sk-你的Key'")
            print("    CMD:        set DEEPSEEK_API_KEY=sk-你的Key")
            print("  方式二: 创建配置文件")
            print(f"    {Path.home() / '.hover_translate' / 'config.json'}")
            print("=" * 50 + "\n")
            sys.exit(1)

        self.engine = TranslateEngine(
            api_key=self.config.api_key,
            api_url=self.config.api_url,
            model=self.config.model,
            temperature=self.config.temperature,
            timeout=self.config.api_timeout
        )

        # 2. Tkinter 根窗口
        self.root = tk.Tk()
        self.root.withdraw()  # 隐藏主窗口

        # 3. 悬浮窗
        self.window = FloatingWindow(self.root)
        self.window.on_save = self._on_vocab_save

        # 4. 鼠标选择检测器
        self.detector = SelectionDetector(
            on_selection=self._on_selection_detected,
            min_drag_distance=self.config.min_drag_distance,
            debounce_ms=self.config.debounce_ms,
            cooldown_ms=self.config.cooldown_ms
        )

        # 5. 全局鼠标钩子（优先）或轮询降级
        if self.config.force_poll:
            self._start_poller()
        else:
            try:
                self.hook = MouseHook(self.detector)
                self.hook.install()
                self._hook_mode = "hook"
                logger.info("使用全局鼠标钩子（管理员模式）")
            except OSError as e:
                print(f"  [!] 鼠标钩子需要管理员权限，切换到轮询模式（功能相同）")
                logger.warning(f"钩子安装失败: {e}，降级为轮询模式")
                self._start_poller()

        # 6. 剪贴板兜底（UIA 失败时启用）
        self.clipboard_fb = ClipboardFallback(enabled=True)

        logger.info("所有组件初始化完成")

    def _start_poller(self):
        """启动轮询模式"""
        self.poller = MousePoller(
            on_selection=self._on_selection_detected,
            poll_interval_ms=50,
            min_drag_distance=self.config.min_drag_distance,
            debounce_ms=self.config.debounce_ms,
            cooldown_ms=self.config.cooldown_ms
        )
        self.poller.start()
        self._hook_mode = "poll"
        print(f"  [OK] 已切换到轮询模式（无需管理员权限）")
        logger.info("使用轮询模式检测鼠标选择")

    def _on_vocab_save(self, original: str, translation: str) -> bool:
        """收藏回调 — 保存到生词本"""
        direction = "中→英" if detect_language(original) == "zh" else "英→中"
        return save_entry(original, translation, direction)

    # ================================================================
    # 核心流程：检测 → 捕获 → 翻译 → 显示
    # ================================================================

    def _on_selection_detected(self):
        """
        鼠标钩子检测到"拖选完成"事件。

        注意：此回调在 Timer 线程中执行，
        翻译 API 调用在子线程做，悬浮窗更新切回主线程。
        """
        # 在后台线程执行翻译流程，避免阻塞任何 UI
        threading.Thread(target=self._translate_pipeline, daemon=True).start()

    def _translate_pipeline(self):
        """翻译管道（在后台线程运行）"""
        t_start = time.time()

        # ---- 阶段 1：捕获选中文本（UIA 零剪贴板） ----
        text = get_selected_text()

        # UIA 失败 → 剪贴板兜底（保存-复制-读-恢复，窗口 ~100ms）
        if not text and self.clipboard_fb:
            text = self.clipboard_fb.capture_if_needed(text)

        if not text:
            logger.debug("未捕获到选中文本")
            return

        text = text.strip()
        if len(text) < self.config.min_text_length:
            logger.debug(f"文本太短 ({len(text)} 字符)")
            return
        if len(text) > self.config.max_text_length:
            text = text[:self.config.max_text_length]
            logger.debug(f"文本截断至 {self.config.max_text_length} 字符")

        logger.info(f"📝 捕获: {text[:80]}{'...' if len(text) > 80 else ''}")

        # ---- 阶段 2：翻译 ----
        result = self.engine.translate(
            text,
            incremental=self.config.incremental_mode,
            pdf_clean=self.config.pdf_clean
        )

        elapsed_ms = int((time.time() - t_start) * 1000)
        src_lang = detect_language(text)
        direction = "中→英" if src_lang == "zh" else "英→中"

        logger.info(f"🌐 {direction} 翻译完成 ({elapsed_ms}ms): {result[:80]}...")

        # ---- 阶段 3：显示悬浮窗 ----
        status = f"{direction} · {elapsed_ms}ms · #{self._translate_count + 1}"
        self.window.show(
            result,
            original=text,
            status=status,
            duration_ms=self.config.auto_hide_ms
        )

        self._translate_count += 1

        # ---- 阶段 4：失败时降级为剪贴板方案（可选） ----
        # 如果 UIA 完全失败，可以在配置中打开 fallback
        # 但默认不启用，坚持零剪贴板

    # ================================================================
    # 主循环
    # ================================================================

    def run(self):
        """运行主消息循环"""
        from core.config import PROVIDER_PRESETS
        preset = PROVIDER_PRESETS.get(self.config.provider, {})
        provider_name = preset.get("name", self.config.provider)
        mode_desc = "全局鼠标钩子" if self._hook_mode == "hook" else "轮询模式 (无需管理员)"
        print("\n" + "=" * 50)
        print("  HoverTranslate - 选中即翻译")
        print("=" * 50)
        print(f"  状态: [OK] 已启动")
        print(f"  引擎: {provider_name} / {self.config.model}")
        print(f"  检测: {mode_desc}")
        print(f"  用法: 任意界面选中英文/中文，松手自动翻译")
        print(f"  操作: 点击悬浮窗关闭 | 钉住 | 收藏 | 复制")
        print(f"  退出: 关闭此窗口 或 Ctrl+C")
        print("=" * 50 + "\n")

        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            print("\n[*] 收到退出信号...")
        finally:
            self.shutdown()

    def shutdown(self):
        """清理资源"""
        logger.info("正在关闭...")

        # 卸载钩子/轮询
        if self.hook:
            try:
                self.hook.uninstall()
            except Exception as e:
                logger.warning(f"卸载钩子异常: {e}")
        if self.poller:
            try:
                self.poller.stop()
            except Exception as e:
                logger.warning(f"停止轮询异常: {e}")

        # 关闭 Tkinter
        if self.root:
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass

        # 统计
        elapsed = time.time() - self._start_time
        logger.info(
            f"已关闭。运行 {elapsed:.0f}s，"
            f"翻译 {self._translate_count} 次"
        )


# ============================================================
# CLI 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="HoverTranslate - 选中即翻译（零剪贴板方案）"
    )
    parser.add_argument(
        "--debug", action="store_true",
        help="启用调试日志"
    )
    parser.add_argument(
        "--status", action="store_true",
        help="显示配置状态后退出"
    )
    parser.add_argument(
        "--no-pdf-clean", action="store_true",
        help="禁用 PDF 文本清理"
    )
    parser.add_argument(
        "--incremental", action="store_true",
        help="启用增量翻译模式"
    )
    parser.add_argument(
        "--no-auto-hide", action="store_true",
        help="禁用自动隐藏（窗口一直显示）"
    )
    parser.add_argument(
        "--force-poll", action="store_true",
        help="强制使用轮询模式（无需管理员权限）"
    )
    parser.add_argument(
        "--provider", type=str, default=None,
        choices=["deepseek", "mimo", "openai", "custom"],
        help="模型提供商: deepseek / mimo / openai / custom"
    )
    parser.add_argument(
        "--api-key", type=str, default=None,
        help="API Key（覆盖配置文件）"
    )
    parser.add_argument(
        "--model", type=str, default=None,
        help="模型名称（覆盖配置文件）"
    )
    parser.add_argument(
        "--api-url", type=str, default=None,
        help="API 地址（自定义提供商时使用）"
    )

    args = parser.parse_args()

    # 加载配置
    config = load_config()

    # 命令行覆盖
    if args.debug:
        config.debug = True
    if args.no_pdf_clean:
        config.pdf_clean = False
    if args.incremental:
        config.incremental_mode = True
    if args.no_auto_hide:
        config.auto_hide_ms = 0
    if args.force_poll:
        config.force_poll = True
    if args.provider:
        config.provider = args.provider
    if args.api_key:
        config.api_key = args.api_key
    if args.model:
        config.model = args.model
        model_explicit = True
    else:
        model_explicit = False
    url_explicit = bool(args.api_url)
    if args.api_url:
        config.api_url = args.api_url

    # CLI 覆盖 provider 后重新拉预设，保留用户显式指定的值
    if args.provider:
        apply_provider_preset(config, force=True)
        if model_explicit:
            config.model = args.model
        if url_explicit:
            config.api_url = args.api_url
    else:
        apply_provider_preset(config, force=False)

    # 日志
    setup_logging(config.debug)

    # 仅显示状态
    if args.status:
        print(config_status(config))
        return

    # 启动应用
    app = HoverTranslateApp(config)
    app.initialize()
    app.run()


if __name__ == "__main__":
    main()
