# 🖱️ HoverTranslate — 选中即翻译

任意界面**鼠标选中英文/中文** → 松手自动弹出翻译悬浮窗。

## 与 CopyTranslator 的区别

| | CopyTranslator | HoverTranslate |
|---|---|---|
| 文本捕获 | 剪贴板（Ctrl+C 后读取） | **UIA 直读（零剪贴板）** |
| 触发方式 | 手动复制 / dragCopy | 鼠标拖选松手自动触发 |
| 剪贴板影响 | ❌ 会覆盖剪贴板 | ✅ 完全不碰（降级方案有 100ms 窗口） |
| 翻译引擎 | 多引擎可选 | DeepSeek（专注去AI味） |
| PDF 清理 | ✅ | ✅ |
| 增量翻译 | ✅ | ✅ |
| 悬浮窗 | Electron 窗口 | Tkinter 原生（极轻量） |

## 安装

```powershell
# 1. 安装 Python 依赖
cd hover_translate
pip install -r requirements.txt

# 2. 设置 API Key
$env:DEEPSEEK_API_KEY = 'sk-你的DeepSeek密钥'

# 3. 以管理员身份运行（全局鼠标钩子需要）
python hover_translate.py
```

## 使用方法

```
任意应用（浏览器/VS Code/Office/PDF...）
  → 鼠标选中英文或中文
  → 松手
  → 悬浮窗弹出翻译（鼠标附近）
  → 自动消失（5秒）/ 点击关闭 / ESC 关闭
```

悬浮窗操作：
- **点击空白处** — 关闭
- **📌** — 钉住窗口（不自动消失）
- **📋** — 复制翻译结果
- **✕** / **ESC** — 关闭
- **拖拽标题栏** — 移动窗口

## 命令行参数

```
python hover_translate.py --debug          # 调试模式，查看日志
python hover_translate.py --status         # 查看配置
python hover_translate.py --incremental    # 增量翻译模式
python hover_translate.py --no-auto-hide   # 窗口不自动消失
python hover_translate.py --no-pdf-clean   # 禁用 PDF 清理
```

## 配置

优先级：**环境变量 > JSON 配置文件 > 默认值**

```powershell
# 环境变量
$env:DEEPSEEK_API_KEY = 'sk-...'
$env:HT_COOLDOWN_MS = '1500'
$env:HT_DEBUG = '1'
```

JSON 配置文件位置：`~/.hover_translate/config.json`

```json
{
  "api_key": "sk-...",
  "model": "deepseek-chat",
  "temperature": 0.3,
  "auto_hide_ms": 5000,
  "cooldown_ms": 1000,
  "min_drag_distance": 8,
  "debounce_ms": 200,
  "incremental_mode": false,
  "pdf_clean": true
}
```

## 技术架构

```
┌──────────────────────────────────────────┐
│            hover_translate.py             │
│              (主控制器)                    │
├──────────────────────────────────────────┤
│                                           │
│  ┌─────────────┐    ┌──────────────────┐  │
│  │ mouse_hook   │    │  text_capture     │  │
│  │ (拖选检测)   │───▶│  (UIA 零剪贴板)   │  │
│  │ WH_MOUSE_LL │    │  → TextPattern    │  │
│  │ 状态机       │    │  → Win32 EM_GETSEL│  │
│  └─────────────┘    └──────┬───────────┘  │
│                            │               │
│                            ▼               │
│              ┌──────────────────┐          │
│              │ clipboard_fallback│ (兜底)  │
│              │ 保存→复制→读→恢复│          │
│              └──────┬───────────┘          │
│                     │                      │
│                     ▼                      │
│  ┌──────────────────────┐                  │
│  │ translate_engine      │                 │
│  │ DeepSeek API          │                 │
│  │ PDF 清理 + 去AI味     │                 │
│  └──────┬───────────────┘                  │
│         │                                  │
│         ▼                                  │
│  ┌──────────────────────┐                  │
│  │ floating_window       │                 │
│  │ Tkinter 单例悬浮窗    │                 │
│  │ 线程安全 + 自动定位   │                 │
│  └──────────────────────┘                  │
│                                           │
└──────────────────────────────────────────┘
```

### 文本捕获策略

| 优先级 | 方案 | 适用场景 |
|--------|------|----------|
| 1 | **UIA TextPattern** | Chrome/Edge/Firefox/VS Code/Office |
| 2 | **UIA 子树搜索** | 浏览器内嵌 iframe/Shadow DOM |
| 3 | **Win32 EM_GETSEL** | 传统编辑框/记事本 |
| 4 | **剪贴板兜底** | 以上全部失败（保存→复制→读→恢复） |

## 故障排除

| 问题 | 解决 |
|------|------|
| 鼠标钩子安装失败 | 以管理员身份运行终端 |
| 选中后无反应 | `--debug` 看日志，检查 UIA 是否识别当前应用 |
| 翻译太慢 | 检查网络，DeepSeek 通常 < 1s |
| 频繁误触发 | 增大冷却时间：`$env:HT_COOLDOWN_MS='2000'` |

## License

MIT
