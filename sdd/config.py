"""设置与数据目录。"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field

from . import APP_NAME
from .i18n import tr


def data_dir() -> str:
    if os.environ.get("SDD_HOME"):
        d = os.environ["SDD_HOME"]
    elif sys.platform == "win32":
        d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
    else:
        d = os.path.join(os.path.expanduser("~"), ".local", "share", APP_NAME.lower())
    os.makedirs(d, exist_ok=True)
    return d


def instance_name() -> str:
    """单实例锁的名字：**每个数据目录一个**。
    默认目录沿用旧名 APP_NAME，新版启动时仍会把"显示画布"转交给正在运行的旧版（两者共用同一份数据，不能同时写）；
    指定了 SDD_HOME（测试、便携、验收）就用独立的名字，不会唤起、也不会顶掉使用者正在用的那个实例。"""
    home = os.environ.get("SDD_HOME")
    if not home:
        return APP_NAME
    import hashlib
    key = os.path.normcase(os.path.realpath(os.path.abspath(home)))
    return f"{APP_NAME}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]}"


DEFAULT_PRESETS = [
    "config.preset_explain",
    "config.preset_what_is_wrong",
    "config.preset_translate",
    "config.preset_summarize",
    "config.preset_next_step",
]


@dataclass
class Settings:
    # provider: auto | anthropic | openai | claude-cli | codex-cli | mock
    # auto：有显式 Key 用 Key；否则用本机已登录的 Claude CLI / Codex CLI（免 Key）；都没有 -> 离线演示
    provider: str = "auto"
    claude_cli_model: str = ""             # 空 = CLI 默认模型
    claude_cli_fast_model: str = "haiku"   # 划线/解释用
    codex_cli_model: str = ""
    cli_timeout: int = 180
    anthropic_key: str = ""
    anthropic_base: str = "https://api.anthropic.com"
    openai_key: str = ""
    openai_base: str = "https://api.openai.com/v1"
    chat_model: str = "claude-sonnet-5-5"
    fast_model: str = "claude-haiku-5-5"
    hotkey_capture: str = "Ctrl+Alt+Q"     # 截图提问
    hotkey_canvas: str = "Ctrl+Alt+W"      # 显示/隐藏画布
    hotkey_gloss: str = "Ctrl+Alt+E"       # 划线蒙版
    hotkey_record: str = "Ctrl+Alt+R"      # 录屏（再按一次=完成）
    record_fps: float = 10.0
    record_max_seconds: int = 120
    max_video_frames: int = 8              # 一段录屏最多给模型几帧
    middle_drag: bool = False              # 中键模式：按住中键拖动 = 截图
    presets: list = field(default_factory=lambda: [tr(p) for p in DEFAULT_PRESETS])
    profile: str = field(default_factory=lambda: tr("config.native_chinese_speaker_comfortable_everyday"))
    threshold: float = 0.5
    ocr_lang: str = ""                      # 空=系统用户语言；如 en-US / zh-Hans-CN
    canvas_opacity: float = 0.62
    max_context_images: int = 4
    # 0.5.0
    theme: str = "ink"                      # 见 theme.THEMES
    mux_path: str = ""                      # tmux / psmux 可执行文件；空 = 自动查找
    agent_workdir: str = ""                 # 新建 Agent 会话的默认工作目录；空 = 用户主目录
    agent_wait_max: int = 0                 # 等 Agent 一轮回答最多多少秒；0 = 一直等（可随时停止等待）
    # 0.8.0
    update_check: bool = True               # 启动后和每 12 小时检查一次稳定新版（只提示，点了才升级）
    language: str = "auto"                  # 界面语言：auto（跟随系统，未知时为中文）| zh | en

    @property
    def effective_provider(self) -> str:
        if self.provider != "auto":
            return self.provider
        if self.anthropic_key or os.environ.get("ANTHROPIC_API_KEY"):
            return "anthropic"
        if self.openai_key or os.environ.get("OPENAI_API_KEY"):
            return "openai"
        from .agents import REGISTRY
        info = REGISTRY.first_usable()
        if info is not None:
            return info.kind + "-cli"
        if not REGISTRY.done:
            return "auto"          # 后台检测尚未完成；推理线程届时再解析
        return "mock"

    def key_for(self, provider: str) -> str:
        if provider == "anthropic":
            return self.anthropic_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if provider == "openai":
            return self.openai_key or os.environ.get("OPENAI_API_KEY", "")
        return ""


def settings_path() -> str:
    return os.path.join(data_dir(), "settings.json")


def load_settings() -> Settings:
    s = Settings()
    p = settings_path()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            for k, v in d.items():
                if hasattr(s, k):
                    setattr(s, k, v)
        except Exception:
            pass
    return s


def save_settings(s: Settings):
    with open(settings_path(), "w", encoding="utf-8") as f:
        json.dump(asdict(s), f, ensure_ascii=False, indent=1)
