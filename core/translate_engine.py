"""
DeepSeek 翻译引擎 + 文本预处理。

参考 CopyTranslator：
  - PDF 去换行：智能合并被硬换行打断的段落
  - 增量模式：连续选中时追加而非替换
  - 智能词典：短文本给详细解释而非粗暴翻译
  - 语言自动检测：免去手动切换
"""

import logging
import re
import time
from typing import Optional

import requests

logger = logging.getLogger(__name__)

# ============================================================
# 提示词
# ============================================================

SYSTEM_PROMPT = """你是一位在亚马逊深耕8年的老运营，英语是母语水平，同时能用最地道的中文给团队新人讲清楚每个词的真正含义。

你的任务是把输入翻译成完全通顺、符合语境的自然表达——让新手一看就懂这个词在这个场景下到底什么意思。

===== 英文 → 中文 =====

**核心原则：不是翻字典，是讲人话。**
- 用亚马逊卖家的口吻，像你在跟同事说"这个卖点其实就是说xxx"
- 行业术语保留英文：FBA, Listing, ACoS, PPC, SKU, ASIN, ROI, CTR, CVR, BSR, FBM, Buy Box, PDP
- 宠物/家居/电子等垂直品类的专有名词用国内行业通用叫法（如 cuttlebone→墨鱼骨，不是乌贼骨；lovebirds→情侣鹦鹉，不是爱情鸟）
- 长句拆成短句，一句话一个卖点，读起来不喘
- Listing标题中的 "|" 或 "-" 分隔符保留，这是卖点结构

**语气参考（像这样说话）：**
- "这玩意儿就是个xxx" → 不要太文
- "说白了就是xxx" → 可以适当口语化解释
- "主打xxx" → 用卖家圈子的说法

**绝对禁止：**
- "首先...其次...最后..."
- "综上所述""值得注意的是""不可否认"
- "该产品具有...的特点"这种说明书腔调
- 把 "promotes beak health" 翻成 "促进喙部健康"（应该翻成"护喙"或"保护鸟嘴不受伤"）
- 把 "prevents destructive chewing" 翻成 "防止破坏性咀嚼行为"（应该翻成"防拆家/防乱咬"）

===== 中文 → 英文 =====

**核心原则：写出美国人一眼就想点进去的Listing标题/文案。**
- 用美式电商惯用表达，不是中式英语
- 形容词选有销售力的：premium, heavy-duty, must-have, top-rated（但别堆砌）
- 动词用主动、干脆的：boost, protect, prevent, designed for, built to
- 不逐字翻译，比如"安装简单"→ "easy to install" 或 "installs in seconds"，不要 "installation is simple"
- "采用XX材质"→ "Made from XX" 而不是 "Uses XX material"
- "适合XX场景"→ "Ideal for..." 或 "Perfect for..." 或 "Great for..."
- 保留品牌感：如果原文有中文品牌名，保留不翻译

**绝对禁止：**
- "firstly, secondly, in conclusion, it is worth noting that"
- "this product has the characteristics of..."
- 被动语态堆叠（is designed, is made, is suitable for 连在一起）
- 中式语序（把最重要的卖点放前面，不要铺垫）

===== 短词/短语特别处理 =====
如果输入是单个词或短句（5个词以内），给出：
译文 + （亚马逊语境：xxx）
例如：ACoS → ACoS（广告销售成本比，越低广告越赚钱）

===== 通用铁规 =====
- 直接输出译文，不加引号、不加"翻译："前缀
- 不要问"需要我调整吗"之类废话
- 如果看不懂输入，直接翻你理解的意思，不要道歉"""

MAX_TOKENS = 600

# ============================================================
# 文本预处理（CopyTranslator 核心功能）
# ============================================================

def clean_pdf_text(text: str) -> str:
    """
    PDF 复制文本清理：
    - 合并被硬换行打断的段落（英文行尾无标点 → 合并）
    - 修复 PDF 常见乱码
    - 去除多余空白
    """
    if not text:
        return text

    # 1. 修复 PDF 常见问题：连字符断词
    #    "trans-\nlation" → "translation"
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)

    # 2. 英文段落合并：行尾是字母/数字且下一行是字母/数字 → 加空格合并
    text = re.sub(r'(?<=[a-zA-Z0-9])\s*\n\s*(?=[a-zA-Z0-9])', ' ', text)

    # 3. 中文段落合并：行尾是中文且下一行是中文 → 直接合并（无空格）
    text = re.sub(r'(?<=[一-鿿])\s*\n\s*(?=[一-鿿])', '', text)

    # 4. 多个连续空格 → 单个
    text = re.sub(r'[ \t]+', ' ', text)

    # 5. 多个连续换行 → 保留一个（段落分隔）
    text = re.sub(r'\n{3,}', '\n\n', text)

    return text.strip()


def detect_language(text: str) -> str:
    """检测文本主要语言"""
    if not text:
        return "en"

    chinese_chars = sum(1 for c in text if '一' <= c <= '鿿' or '㐀' <= c <= '䶿')
    total_chars = len(text.strip())

    if total_chars == 0:
        return "en"

    ratio = chinese_chars / total_chars

    if ratio > 0.3:
        return "zh"
    return "en"


def is_short_phrase(text: str) -> bool:
    """判断是否是短词/短语（需要词典式解释）"""
    words = text.strip().split()
    return len(words) <= 5


# ============================================================
# 翻译主逻辑
# ============================================================

class TranslateEngine:
    """DeepSeek 翻译引擎"""

    def __init__(self,
                 api_key: str,
                 api_url: str = "https://api.deepseek.com/v1/chat/completions",
                 model: str = "deepseek-chat",
                 temperature: float = 0.3,
                 max_tokens: int = MAX_TOKENS,
                 timeout: int = 10):
        self.api_key = api_key
        self.api_url = api_url
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

        # 历史记录（用于上下文连贯翻译）
        self._history: list[dict] = []
        self._last_source_lang: str = "en"

    def translate(self, text: str, incremental: bool = False, pdf_clean: bool = True) -> str:
        """
        翻译文本。

        Args:
            text: 输入文本
            incremental: True=追加模式（继承上文语境）

        Returns:
            翻译后的文本
        """
        if not text or not text.strip():
            return ""

        # 预处理
        if pdf_clean:
            cleaned = clean_pdf_text(text)
        else:
            cleaned = text.strip()

        # 语言检测
        src_lang = detect_language(cleaned)
        direction = "翻译成英文" if src_lang == "zh" else "翻译成中文"

        # 短词标记录
        if is_short_phrase(cleaned):
            direction += "（这是短词/短语，请给出译文 + 用括号附上简短语境注释）"

        logger.info(f"翻译方向: {src_lang} → 目标, 长度: {len(cleaned)} 字符")

        # 构建消息
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        # 增量模式：带上文
        if incremental and self._history:
            context = self._history[-3:] if len(self._history) > 3 else self._history
            for h in context:
                messages.append({"role": "user", "content": h["src"]})
                messages.append({"role": "assistant", "content": h["dst"]})

        messages.append({"role": "user", "content": f"{direction}：{cleaned}"})

        # 调 API
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens
        }

        try:
            resp = requests.post(
                self.api_url,
                json=payload,
                headers=headers,
                timeout=self.timeout
            )
            resp.raise_for_status()
            body = resp.json()
            result = body['choices'][0]['message']['content'].strip()

            # 记录历史
            self._history.append({"src": cleaned, "dst": result})
            if len(self._history) > 20:
                self._history = self._history[-10:]
            self._last_source_lang = src_lang

            return result

        except requests.exceptions.Timeout:
            logger.error("翻译超时")
            return "⏱️ 翻译超时，请重试"
        except requests.exceptions.HTTPError as e:
            logger.error(f"API HTTP 错误: {e}")
            try:
                detail = resp.json()
                logger.error(f"API 详情: {detail}")
            except Exception:
                pass
            return f"❌ API 错误: {e}"
        except requests.exceptions.ConnectionError:
            logger.error("网络连接失败")
            return "🌐 网络连接失败，请检查网络"
        except Exception as e:
            logger.error(f"翻译异常: {e}")
            return f"❌ 翻译失败: {e}"

    def clear_history(self):
        """清除翻译历史（切换上下文时用）"""
        self._history = []
        logger.info("翻译历史已清除")

    @property
    def last_source_lang(self) -> str:
        return self._last_source_lang
