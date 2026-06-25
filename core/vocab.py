"""
生词本 —— 收藏翻译记录，方便复习。

存储格式：JSONL（每行一个 JSON），路径 ~/.hover_translate/vocab.jsonl
"""

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

VOCAB_DIR = Path.home() / ".hover_translate"
VOCAB_FILE = VOCAB_DIR / "vocab.jsonl"


def save_entry(original: str, translation: str, direction: str) -> bool:
    """
    保存一条翻译到生词本。

    Args:
        original: 原文
        translation: 译文
        direction: 翻译方向 (如 "英→中")

    Returns:
        True 成功
    """
    try:
        VOCAB_DIR.mkdir(parents=True, exist_ok=True)

        entry = {
            "original": original,
            "translation": translation,
            "direction": direction,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tags": []
        }

        with open(VOCAB_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        logger.info(f"已收藏: {original[:30]}...")
        return True

    except Exception as e:
        logger.error(f"收藏失败: {e}")
        return False


def list_entries(limit: int = 50) -> list[dict]:
    """列出最近的收藏（最新的在前）"""
    entries = []
    try:
        if not VOCAB_FILE.exists():
            return entries
        with open(VOCAB_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except Exception as e:
        logger.error(f"读取生词本失败: {e}")

    # 最新在前
    entries.reverse()
    return entries[:limit]


def count_entries() -> int:
    """返回收藏总数"""
    try:
        if not VOCAB_FILE.exists():
            return 0
        with open(VOCAB_FILE, "r", encoding="utf-8") as f:
            return sum(1 for _ in f)
    except Exception:
        return 0


def delete_entry(index: int) -> bool:
    """按索引删除一条（0=最新）"""
    entries = list_entries(limit=99999)
    if index < 0 or index >= len(entries):
        return False
    entries.pop(index)
    # 倒回原始顺序写回
    entries.reverse()
    try:
        with open(VOCAB_FILE, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return True
    except Exception as e:
        logger.error(f"删除失败: {e}")
        return False
