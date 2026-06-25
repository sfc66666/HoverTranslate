"""
配置管理 —— JSON 文件 + 环境变量 + 合理默认值。

配置优先级：环境变量 > JSON 文件 > 默认值
"""

import json
import logging
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".hover_translate"
CONFIG_FILE = CONFIG_DIR / "config.json"


@dataclass
class AppConfig:
    """应用配置"""

    # ---- DeepSeek API ----
    api_key: str = ""
    api_url: str = "https://api.deepseek.com/v1/chat/completions"
    model: str = "deepseek-chat"
    temperature: float = 0.3
    api_timeout: int = 10

    # ---- 翻译行为 ----
    pdf_clean: bool = True           # 自动清理 PDF 换行
    incremental_mode: bool = False   # 增量翻译（连续选中追加上下文）
    auto_detect_lang: bool = True    # 自动检测语言方向

    # ---- 悬浮窗 ----
    auto_hide_ms: int = 15000        # 自动隐藏时间（毫秒），0=不自动隐藏
    window_opacity: float = 0.94     # 窗口透明度
    max_window_width: int = 400      # 窗口最大宽度（像素）

    # ---- 鼠标检测 ----
    min_drag_distance: int = 8       # 最小拖拽距离（像素）
    debounce_ms: int = 200           # 松手后延迟（等渲染）
    cooldown_ms: int = 1000          # 两次触发最小间隔
    force_poll: bool = False         # 强制轮询模式（无需管理员）

    # ---- 文本限制 ----
    min_text_length: int = 2
    max_text_length: int = 1500

    # ---- 调试 ----
    debug: bool = False


def _env_or(val: str, default) -> str:
    """从环境变量读取，不存在则返回默认"""
    return os.environ.get(val, default)


def load_config() -> AppConfig:
    """
    加载配置。

    优先级：环境变量 > config.json > 默认值
    """
    config = AppConfig()

    # 1. 先读 JSON 文件
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key, value in data.items():
                if hasattr(config, key):
                    setattr(config, key, value)
            logger.info(f"已加载配置文件: {CONFIG_FILE}")
        except Exception as e:
            logger.warning(f"配置文件读取失败: {e}")

    # 2. 环境变量覆盖（优先级更高）
    env_map = {
        "DEEPSEEK_API_KEY": "api_key",
        "DEEPSEEK_API_URL": "api_url",
        "DEEPSEEK_MODEL": "model",
        "HT_AUTO_HIDE_MS": "auto_hide_ms",
        "HT_COOLDOWN_MS": "cooldown_ms",
        "HT_DEBUG": "debug",
    }

    for env_var, attr in env_map.items():
        env_val = os.environ.get(env_var, "")
        if env_val:
            target_type = type(getattr(config, attr))
            try:
                if target_type == bool:
                    setattr(config, attr, env_val.lower() in ("1", "true", "yes"))
                elif target_type == int:
                    setattr(config, attr, int(env_val))
                elif target_type == float:
                    setattr(config, attr, float(env_val))
                else:
                    setattr(config, attr, env_val)
            except (ValueError, TypeError):
                logger.warning(f"环境变量 {env_var}={env_val!r} 类型不匹配，已忽略")

    return config


def save_config(config: AppConfig) -> bool:
    """保存配置到文件"""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        data = asdict(config)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        logger.info(f"配置已保存到 {CONFIG_FILE}")
        return True
    except Exception as e:
        logger.error(f"保存配置失败: {e}")
        return False


def config_status(config: AppConfig) -> str:
    """生成配置状态摘要"""
    lines = [
        f"API Key: {'[OK] 已设置' if config.api_key else '[!!] 未设置'}",
        f"Model: {config.model}",
        f"PDF 清理: {'开' if config.pdf_clean else '关'}",
        f"增量模式: {'开' if config.incremental_mode else '关'}",
        f"自动隐藏: {config.auto_hide_ms}ms" if config.auto_hide_ms else "自动隐藏: 关",
        f"冷却时间: {config.cooldown_ms}ms",
        f"配置文件: {CONFIG_FILE}",
    ]
    return "\n".join(lines)
