# -*- coding: utf-8 -*-
"""本地生成 Telegram 对话 Quote 贴纸。

命令：回复某条消息发送 `-q [数量]`，把被回复消息及其后的若干条消息渲染成一张
模拟 Telegram 对话的贴纸（不依赖任何外部 API，纯本地 Pillow 绘制）。

特性：
- 同一发送者的连续消息：昵称只出现在第一条，头像只出现在最后一条。
- 消息气泡白色，对方无头像时按 Telegram 风格用昵称首字母 + 渐变底色。
- 大会员 emoji status 渲染在昵称右侧。
- 自定义（大会员）emoji 会下载并渲染进文字。
- 图片 / 贴纸 / 视频 / GIF 显示缩略图或首帧，语音显示波形。
- 相册（媒体组）会合并成一个气泡，多条媒体与说明文字按原顺序排列。
"""
import asyncio
import contextlib
import gzip
import html
import io
import math
import os
import re
import unicodedata
from datetime import datetime
from typing import Optional

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import logs, pip_install, alias_command
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont
except ModuleNotFoundError:
    pip_install("Pillow")
    from PIL import Image, ImageChops, ImageDraw, ImageFont

try:
    import regex
except ModuleNotFoundError:
    pip_install("regex")
    import regex

from telethon.tl import functions, types as tl_types


# =============================================================================
#   依赖
# =============================================================================

_LOTTIE_CLS = None
_LOTTIE_TRIED = False


def _lottie():
    """惰性加载 rlottie-python，用于渲染 TGS 动画贴纸/emoji 的首帧。"""
    global _LOTTIE_CLS, _LOTTIE_TRIED
    if _LOTTIE_TRIED:
        return _LOTTIE_CLS
    _LOTTIE_TRIED = True
    try:
        from rlottie_python import LottieAnimation
        _LOTTIE_CLS = LottieAnimation
        return _LOTTIE_CLS
    except Exception:
        pass
    try:
        pip_install("rlottie-python")
        from rlottie_python import LottieAnimation
        _LOTTIE_CLS = LottieAnimation
    except Exception as e:
        logs.warning(f"quote: rlottie-python 不可用，TGS 贴纸将无法渲染：{e}")
        _LOTTIE_CLS = None
    return _LOTTIE_CLS


# =============================================================================
#   字体
# =============================================================================

_WIN_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")

# 系统字体目录（覆盖 Windows / Linux 常见发行版）
_FONT_DIRS = [
    _WIN_FONTS,
    os.path.expanduser("~/.local/share/fonts"),
    os.path.expanduser("~/.fonts"),
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "/Library/Fonts",
    "/System/Library/Fonts",
    "/System/Library/Fonts/Supplemental",
]

# 按关键字在字体目录中模糊匹配，避免把路径写死到某个发行版
_FONT_HINTS = {
    "regular": ["notosanscjk-regular", "notosanssc-regular", "notosans-regular",
                "sourcehansans-regular", "msyh.ttc", "segoeui.ttf",
                "dejavusans.ttf", "arial.ttf", "liberationsans-regular",
                "notosanssc", "droidsansfallback"],
    "bold": ["notosanscjk-bold", "notosanssc-bold", "notosans-bold",
             "sourcehansans-bold", "msyhbd.ttc", "segoeuib.ttf",
             "dejavusans-bold.ttf", "arialbd.ttf", "liberationsans-bold"],
    "italic": ["notosans-italic", "segoeuii.ttf", "dejavusans-oblique.ttf",
               "ariali.ttf", "liberationsans-italic"],
    "bolditalic": ["notosans-bolditalic", "segoeuiz.ttf",
                   "dejavusans-boldoblique.ttf", "arialbi.ttf",
                   "liberationsans-bolditalic"],
    "mono": ["notosansmono-regular", "dejavusansmono.ttf", "consola.ttf",
             "liberationmono-regular", "cour.ttf"],
    "mono_bold": ["notosansmono-bold", "dejavusansmono-bold.ttf",
                  "consolab.ttf", "liberationmono-bold"],
    "emoji": ["notocoloremoji", "seguiemj.ttf", "notoemoji-regular",
              "applecoloremoji", "emoji.ttf"],
    # 通用 CJK 兜底：任何样式下中文/日文/韩文缺失时都回退到它
    "_cjk": ["notosanscjk-regular", "notosanssc-regular", "sourcehansans-regular",
             "droidsansfallback", "wqy-zenhei", "msyh.ttc", "simhei.ttf",
             "simsun.ttc", "notosanssc", "unifont"],
}

# 系统里实在找不到时按需下载（缓存到 data/quote/fonts）
_FONT_DOWNLOADS = {
    "regular": ("NotoSansSC-Regular.otf",
                "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf"),
    "bold": ("NotoSansSC-Bold.otf",
             "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf"),
    "italic": ("NotoSansSC-Regular.otf",
               "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf"),
    "bolditalic": ("NotoSansSC-Bold.otf",
                   "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf"),
    "mono": ("NotoSansSC-Regular.otf",
             "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf"),
    "mono_bold": ("NotoSansSC-Bold.otf",
                  "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf"),
    "emoji": ("NotoColorEmoji.ttf",
              "https://cdn.jsdelivr.net/gh/googlefonts/noto-emoji@main/fonts/NotoColorEmoji.ttf"),
    "_cjk": ("NotoSansSC-Regular.otf",
             "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf"),
}

_FONT_CACHE_DIR = os.path.join("data", "quote", "fonts")

_FONT_PATH: dict = {}
_FONT_CACHE: dict = {}
_COVERAGE_CACHE: dict = {}

_FALLBACKS = {
    "regular": ["regular", "_cjk"],
    "bold": ["bold", "regular", "_cjk"],
    "italic": ["italic", "regular", "_cjk"],
    "bolditalic": ["bolditalic", "bold", "italic", "regular", "_cjk"],
    "mono": ["mono", "regular", "_cjk"],
    "mono_bold": ["mono_bold", "mono", "bold", "regular", "_cjk"],
    "_cjk": ["_cjk"],
}


def _iter_font_files():
    for directory in _FONT_DIRS:
        if not os.path.isdir(directory):
            continue
        for root, _dirs, files in os.walk(directory):
            for name in files:
                if name.lower().endswith((".ttf", ".otf", ".ttc", ".otc")):
                    yield os.path.join(root, name)


def _match_system_font(hints):
    """按 hints（小写、去扩展名）在系统字体里模糊匹配，优先精确文件名。"""
    files = list(_iter_font_files())
    lowered = [(os.path.basename(p).lower(), p) for p in files]

    for hint in hints:
        for name, path in lowered:
            if name == hint:
                return path
    for hint in hints:
        stem = os.path.splitext(hint)[0]
        for name, path in lowered:
            if stem in name:
                # Windows 的 msyh.ttc 等 ttc 需要 index=0，交由调用方处理
                return path
    return None


def _font_usable(path: str) -> bool:
    """字体必须能正常渲染基本拉丁/数字，否则放弃（避免出现豆腐块）。"""
    if not path or not os.path.exists(path):
        return False

    def render(font, text):
        image = Image.new("L", (600, 120), 0)
        ImageDraw.Draw(image).text((10, 30), text, font=font, fill=255)
        return image.tobytes()

    try:
        font = ImageFont.truetype(path, 40, index=0)
    except Exception:
        try:
            font = ImageFont.truetype(path, 40)
        except Exception:
            return False
    try:
        # 字形存在时，渲染结果必然与 .notdef（私用区）不同
        return render(font, "Zimk019") != render(font, "\uE000\uE001\uE002\uE003\uE004\uE005\uE006")
    except Exception:
        return False


def _download_font(kind: str) -> Optional[str]:
    info = _FONT_DOWNLOADS.get(kind)
    if not info:
        return None
    filename, url = info
    target = os.path.join(_FONT_CACHE_DIR, filename)
    if os.path.exists(target) and os.path.getsize(target) > 1024:
        return target
    try:
        import urllib.request
        os.makedirs(_FONT_CACHE_DIR, exist_ok=True)
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
        if proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            opener = urllib.request.build_opener()
        with opener.open(url, timeout=60) as response:
            data = response.read()
        if len(data) < 1024:
            return None
        with open(target, "wb") as f:
            f.write(data)
        logs.info(f"quote: 已下载字体 {filename}")
        return target
    except Exception as e:
        logs.warning(f"quote: 字体 {filename} 下载失败：{e}")
        return None


def _resolve_font_paths():
    for key, hints in _FONT_HINTS.items():
        path = _match_system_font(hints)
        if path and (key == "emoji" or _font_usable(path)):
            _FONT_PATH[key] = path


_resolve_font_paths()

# 已在下载/已判定失败的类型，避免重复尝试
_FONT_DOWNLOAD_STATE: dict = {}


def _ensure_font(kind: str) -> Optional[str]:
    """惰性获取字体路径：系统缺失时按需下载并缓存。"""
    cached = _FONT_PATH.get(kind)
    if cached and os.path.exists(cached):
        return cached
    if kind in _FONT_DOWNLOAD_STATE:
        return _FONT_PATH.get(kind)
    _FONT_DOWNLOAD_STATE[kind] = True

    downloaded = _download_font(kind)
    if downloaded and (kind == "emoji" or _font_usable(downloaded)):
        _FONT_PATH[kind] = downloaded
        return downloaded
    for alternative in _FALLBACKS.get(kind, [])[1:]:
        resolved = _ensure_font(alternative)
        if resolved:
            _FONT_PATH[kind] = resolved
            return resolved
    return None


def _font(kind: str, size: int):
    size = max(1, int(size))
    key = (kind, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    path = _ensure_font(kind)
    result = None
    if path:
        try:
            result = ImageFont.truetype(path, size, index=0)
        except Exception:
            try:
                result = ImageFont.truetype(path, size)
            except Exception:
                result = None
    if result is None:
        for alternative in _FALLBACKS.get(kind, [])[1:]:
            alternative_path = _ensure_font(alternative)
            if alternative_path:
                return _font(alternative, size)
        result = ImageFont.load_default()
    _FONT_CACHE[key] = result
    return result


def _font_has_glyph(kind: str, size: int, char: str) -> bool:
    """判断某字体是否真的含有该字符的字形（无 Raqm 时用于逐字回退）。"""
    path = _ensure_font(kind)
    if not path or not os.path.exists(path):
        return True
    key = (path, size, char)
    cached = _COVERAGE_CACHE.get(key)
    if cached is not None:
        return cached
    has = True
    try:
        font = ImageFont.truetype(path, size, index=0)
        image = Image.new("L", (size * 4, size * 2), 0)
        ImageDraw.Draw(image).text((size, size // 2), char, font=font, fill=255)
        target = image.getbbox()
        probe = Image.new("L", (size * 4, size * 2), 0)
        ImageDraw.Draw(probe).text((size, size // 2), "\uE000", font=font, fill=255)
        has = bool(target) and target != probe.getbbox()
    except Exception:
        has = True
    _COVERAGE_CACHE[key] = has
    return has


_CHAR_FONT_CACHE: dict = {}


def _font_and_text(kind: str, size: int, cluster: str):
    """返回 (字体, 实际绘制文本)。

    数学粗体/全角/带圈等"兼容字符"在普通字体里没有字形，NFKC 归一化后
    才能正常显示（例如 𝐙 -> Z）。
    """
    key = (kind, size, cluster)
    cached = _CHAR_FONT_CACHE.get(key)
    if cached is not None:
        return cached

    result = None
    for alternative in _FALLBACKS.get(kind, [kind]):
        if _font_has_glyph(alternative, size, cluster):
            result = (_font(alternative, size), cluster)
            break

    if result is None:
        normalized = unicodedata.normalize("NFKC", cluster)
        if normalized and normalized != cluster:
            for alternative in _FALLBACKS.get(kind, [kind]):
                if _font_has_glyph(alternative, size, normalized):
                    result = (_font(alternative, size), normalized)
                    break

    if result is None:
        result = (_font(kind, size), cluster)
    _CHAR_FONT_CACHE[key] = result
    return result


def _measure_text(text: str, kind: str, size: int) -> float:
    """按逐字符回退规则累计文本宽度（无 Raqm 时不能用单一字体测量）。"""
    total = 0.0
    for match in regex.finditer(r"\X", text):
        font, drawn = _font_and_text(kind, size, match.group())
        total += font.getlength(drawn)
    return total


# =============================================================================
#   布局常量（逻辑像素，绘制时统一乘以 SS 超采样）
# =============================================================================
#
# 比例参考 Telegram 客户端：正文 16sp / 昵称 14sp / 头像 42dp，
# 即正文约为头像的 0.38，这样气泡与头像的比例才和真实界面一致。

SS = 4

TEXT_SIZE = 16
NAME_SIZE = 16
SMALL_SIZE = 12
TIME_SIZE = 11
# 时间基线比正文末行基线低多少，以及时间底距气泡边框的留白
TIME_BASELINE_DROP = 4
TIME_EDGE = 4
MONO_RATIO = 0.94

LINE_RATIO = 1.35
MAX_TEXT_W = 252
MIN_BUBBLE_W = 96

BUBBLE_RADIUS = 15
BUBBLE_TAIL = 8
PAD_L, PAD_T, PAD_R, PAD_B = 10, 7, 10, 7
ELEM_GAP = 5
NAME_GAP = 2

AVATAR = 42
AVATAR_GAP = 8
GROUP_GAP = 2
MSG_GAP = 12
MARGIN = 5

MEDIA_MAX_W = 220
MEDIA_MAX_H = 250
STICKER_MAX = 130

NAME_COLORS = ["#FC5C51", "#FA790F", "#895DD5", "#0FB297",
               "#0FC9D6", "#3CA5EC", "#D54FAF"]
AVATAR_COLORS = [
    ("#FF885E", "#FF516A"), ("#FFCD6A", "#FFA85C"), ("#E0A2F3", "#D669ED"),
    ("#A0DE7E", "#54CB68"), ("#53EDD6", "#28C9B7"), ("#72D5FD", "#2A9EF1"),
    ("#FFA8A8", "#FF719A"),
]

TEXT_COLOR = "#000000"
LINK_COLOR = "#3CA5EC"
CODE_BG = "#F0F1F3"
BUBBLE_BG = "#FFFFFF"
BUBBLE_BORDER = "#E3E6EA"
TIME_COLOR = "#8A9099"


# 超采样倍数：绘制时按此倍率放大，最后一次性缩小到贴纸尺寸以获得抗锯齿边缘。
# 由 _set_supersample 在每次生成前按内容规模调整（小图不会因放大而模糊，
# 大图也不会占用过多内存）。
_MIN_SS = 2
_MAX_SS = 8
_MAX_PIXELS = 4_000_000


def _set_supersample(message_count: int, longest_line: int = 0):
    """按消息数量估算画布规模，选取合适的超采样倍数。"""
    global SS
    est_w = max(280, min(MAX_TEXT_W + 120, longest_line + 120))
    est_h = 80 * max(1, message_count) + 40
    try:
        ideal = math.sqrt(_MAX_PIXELS / float(est_w * est_h))
    except Exception:
        ideal = _MIN_SS
    SS = max(_MIN_SS, min(_MAX_SS, int(round(ideal))))


def S(value) -> int:
    return max(1, int(round(value * SS)))


# =============================================================================
#   工具
# =============================================================================

_EMOJI_RE = regex.compile(r"^\p{Extended_Pictographic}$")
_REGIONAL_RE = regex.compile(r"^\p{Regional_Indicator}$")
_KEYCAP_RE = regex.compile(r"^[\d#*]\uFE0F?\u20E3$")
_SKIN_TONES = "\U0001F3FB\U0001F3FC\U0001F3FD\U0001F3FE\U0001F3FF"
_CJK_RE = regex.compile(
    r"[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af"
    r"\u3000-\u303f\u3040-\u30ff\u31f0-\u31ff\uf900-\ufaff]"
)

_STICKY = set(".!,?:;)]}%\"'\u2019\u201D\u2026\u3001\u3002\uFF0C\uFF0E\uFF01\uFF09")


def _is_emoji_cluster(text: str) -> bool:
    if not text:
        return False
    if _KEYCAP_RE.match(text):
        return True
    if _REGIONAL_RE.match(text[0]):
        return True
    return bool(_EMOJI_RE.match(text[0]))


def _is_cjk_cluster(text: str) -> bool:
    return bool(text) and bool(_CJK_RE.match(text[0]))


def _hex_to_rgb(value: str):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _blend(color_a, color_b, t: float):
    a = _hex_to_rgb(color_a) if isinstance(color_a, str) else color_a
    b = _hex_to_rgb(color_b) if isinstance(color_b, str) else color_b
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _peer_index(peer_id, mod: int) -> int:
    try:
        return abs(int(peer_id)) % mod
    except Exception:
        return 0


def _format_time(when) -> str:
    """把消息时间格式化为 HH:MM（使用本地时区）。"""
    if when is None:
        return ""
    try:
        if getattr(when, "tzinfo", None) is not None:
            when = when.astimezone()
        return when.strftime("%H:%M")
    except Exception:
        return ""


def _font_for_text(kind: str, size: int, text: str):
    """挑选能覆盖整段文本的字体（用于时间等短标签）。"""
    for alternative in _FALLBACKS.get(kind, [kind]):
        if all(_font_has_glyph(alternative, size, ch) for ch in set(text)):
            return _font(alternative, size)
    return _font(kind, size)


def _time_font(time_text: str):
    size = S(TIME_SIZE)
    font = _font_for_text("regular", size, time_text)
    width = int(round(font.getlength(time_text)))
    ascent, descent = font.getmetrics()
    return font, time_text, width, ascent, descent


def _attach_time(text_image, meta: dict, time_text: str, max_w: int):
    """把时间贴到正文右下角，与 Telegram 一致地右对齐。

    正文排版时已用 reserve_last 给末行留出时间宽度，因此时间通常与末行同排；
    万一末行放不下（如不可断行的长串），则另起一行右对齐。
    时间基线与末行文本基线对齐后下移 TIME_BASELINE_DROP：上半部分在行内，
    下半部分吊到行下，气泡保留完整底边距 PAD_B。
    """
    if not time_text or text_image is None:
        return text_image

    font, drawn, time_w, time_asc, time_desc = _time_font(time_text)
    color = _hex_to_rgb(TIME_COLOR)
    gap = S(8)

    last_w = int(meta.get("last_line_w", 0))
    last_top = int(meta.get("last_top", 0))
    last_ascent = int(meta.get("last_ascent", 0))
    last_h = int(meta.get("last_line_h", last_ascent + time_desc))
    # 末行的真实底边，不含块之间的段后间距
    text_bottom = min(text_image.height, max(0, last_top + last_h))
    base = text_image.crop((0, 0, text_image.width, text_bottom))

    required = last_w + gap + time_w
    if required <= max_w:
        content_w = max(text_image.width, required)
        # 时间与末行文本共基线：上半部分压在行内，下半部分吊到行下
        baseline = max(time_asc,
                       last_top + last_ascent + S(TIME_BASELINE_DROP))
        height = max(text_bottom, baseline + time_desc)
    else:
        content_w = max(text_image.width, time_w)
        baseline = text_bottom + S(2) + time_asc
        height = baseline + time_desc

    width = content_w + S(1)
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    out.alpha_composite(base, (0, 0))
    ImageDraw.Draw(out).text(
        (content_w - time_w, baseline), drawn, font=font, fill=color, anchor="ls")

    return out


def _render_time_pill(time_text: str) -> Image.Image:
    """渲染媒体消息的半透明时间胶囊。"""
    font, drawn, time_w, time_asc, time_desc = _time_font(time_text)
    pad_x, pad_y = S(6), S(2)
    pill_w = time_w + pad_x * 2
    pill_h = time_asc + time_desc + pad_y * 2
    pill = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(pill)
    draw.rounded_rectangle(
        (0, 0, pill_w - 1, pill_h - 1),
        radius=pill_h // 2, fill=(0, 0, 0, 110))
    draw.text(
        (pad_x, pad_y + time_asc), drawn, font=font,
        fill=(255, 255, 255, 255), anchor="ls")
    return pill


def _attach_sticker_time(image: Image.Image, time_text: str) -> Image.Image:
    """给贴纸下方留出独立的时间行，以免遮挡贴纸内容。"""
    pill = _render_time_pill(time_text)
    width = max(image.width, pill.width)
    pill_y = image.height + S(4)
    out = Image.new("RGBA", (width, pill_y + pill.height), (0, 0, 0, 0))
    out.alpha_composite(image, (0, 0))
    out.alpha_composite(pill, (width - pill.width, pill_y))
    return out


def _attach_time_line(image: Image.Image, time_text: str,
                      inline: bool = False) -> Image.Image:
    """行式附件（语音/音频/文件）的时间。

    inline=True（语音）：与左侧"时长, 大小"状态行同底，不额外增高。
    inline=False（文件/音频等双行卡片）：在下方右对齐另起一行。
    """
    if not time_text:
        return image
    font, drawn, time_w, time_asc, time_desc = _time_font(time_text)
    color = _hex_to_rgb(TIME_COLOR)
    edge = S(TIME_EDGE)

    if inline:
        content_w = max(image.width, time_w + edge * 2)
        # 时间行底与状态行底对齐（状态行底约在 高度 - 底边距 处）
        baseline = max(image.height - edge - S(2), time_asc)
        height = max(image.height, baseline + time_desc)
        out = Image.new("RGBA", (content_w, height), (0, 0, 0, 0))
        out.alpha_composite(image, (0, 0))
        ImageDraw.Draw(out).text(
            (content_w - edge - time_w, baseline), drawn, font=font,
            fill=color, anchor="ls")
        return out

    content_w = max(image.width, time_w + edge * 2)
    pad = S(2)
    out = Image.new(
        "RGBA", (content_w, image.height + time_asc + time_desc + pad),
        (0, 0, 0, 0))
    out.alpha_composite(image, (0, 0))
    ImageDraw.Draw(out).text(
        (content_w - edge - time_w, image.height + pad + time_asc), drawn,
        font=font, fill=color, anchor="ls")
    return out


def _initial_letters(first: Optional[str], last: Optional[str], fallback: str = "?") -> str:
    def first_rune(value):
        if not value:
            return ""
        value = unicodedata.normalize("NFKC", value).strip()
        if not value:
            return ""
        m = regex.match(r"\X", value)
        return m.group() if m else ""

    a = first_rune(first)
    b = first_rune(last)
    if a and b:
        return (a + b).upper()
    if a:
        return a.upper()
    if fallback:
        return first_rune(fallback).upper() or "?"
    return "?"


def _gradient(size: int, color_a: str, color_b: str) -> Image.Image:
    base = Image.new("RGB", (1, size))
    px = base.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = _blend(color_a, color_b, t)
    return base.resize((size, size), Image.LANCZOS)


def _circle_mask(size: int) -> Image.Image:
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def _cover_square(img: Image.Image) -> Image.Image:
    img = img.convert("RGBA")
    side = min(img.width, img.height)
    if img.width == img.height:
        return img
    left = (img.width - side) // 2
    top = (img.height - side) // 2
    return img.crop((left, top, left + side, top + side))


def _fit(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    """等比缩放到 box 内（同 Telegram：按比例填满，不保留原始像素尺寸）。

    放大倍数以超采样倍数为上限，避免小图被无限拉大而糊掉。
    """
    if img.width <= 0 or img.height <= 0:
        return img
    ratio = min(max_w / img.width, max_h / img.height)
    ratio = min(ratio, max(1.0, float(SS)))
    new_w = max(1, int(round(img.width * ratio)))
    new_h = max(1, int(round(img.height * ratio)))
    if (new_w, new_h) == img.size:
        return img
    return img.resize((new_w, new_h), Image.LANCZOS)


def _trim_alpha(img: Image.Image, margin: int = 0) -> Image.Image:
    """裁掉四周透明留白，让排版以可见图形的边界为准。"""
    if img.mode != "RGBA":
        return img
    bounds = img.getchannel("A").getbbox()
    if not bounds:
        return img
    left, top, right, bottom = bounds
    if margin:
        left = max(0, left - margin)
        top = max(0, top - margin)
        right = min(img.width, right + margin)
        bottom = min(img.height, bottom + margin)
    if (left, top, right, bottom) == (0, 0, img.width, img.height):
        return img
    return img.crop((left, top, right, bottom))


def _decode_image(data) -> Optional[Image.Image]:
    if not data:
        return None
    if isinstance(data, (bytes, bytearray)):
        data = io.BytesIO(data)
    try:
        return Image.open(data).convert("RGBA")
    except Exception:
        return None


def _render_tgs(data: bytes, size: int = 256) -> Optional[Image.Image]:
    lottie = _lottie()
    if not lottie:
        return None
    try:
        raw = gzip.decompress(data).decode("utf-8")
    except Exception:
        return None
    try:
        anim = lottie.from_data(raw)
        total = max(1, int(anim.lottie_animation_get_totalframe()))
        frame = int(total * 0.4)
        return anim.render_pillow_frame(frame_num=frame, width=size, height=size).convert("RGBA")
    except Exception as e:
        logs.warning(f"quote: TGS 渲染失败：{e}")
        return None


def _decode_sticker(data, mime: str = "") -> Optional[Image.Image]:
    if not data:
        return None
    if isinstance(data, str):
        with open(data, "rb") as f:
            data = f.read()
    if mime == "application/x-tgsticker" or data[:2] == b"\x1f\x8b":
        return _render_tgs(data)
    if mime == "video/webm" or data[:4] == b"\x1a\x45\xdf\xa3":
        return None
    return _decode_image(data)


# =============================================================================
#   富文本：实体 -> 样式
# =============================================================================

_LINK_ENTITIES = {
    "MessageEntityTextUrl", "MessageEntityUrl", "MessageEntityMention",
    "MessageEntityMentionName", "MessageEntityEmail", "MessageEntityPhone",
    "MessageEntityBotCommand", "MessageEntityHashtag", "MessageEntityCashtag",
}


class _CharStyle:
    __slots__ = ("bold", "italic", "underline", "strike", "mono", "spoiler",
                 "link", "blockquote", "custom_emoji", "sub", "sup")

    def __init__(self):
        self.bold = False
        self.italic = False
        self.underline = False
        self.strike = False
        self.mono = False
        self.spoiler = False
        self.link = False
        self.blockquote = False
        self.custom_emoji = None
        self.sub = False
        self.sup = False

    def key(self):
        return (self.bold, self.italic, self.underline, self.strike,
                self.mono, self.spoiler, self.link, self.blockquote,
                self.custom_emoji, self.sub, self.sup)


def _utf16_map(text: str):
    mapping = {}
    u = 0
    for index, char in enumerate(text):
        mapping[u] = index
        u += 2 if ord(char) > 0xFFFF else 1
    mapping[u] = len(text)
    return mapping


def _build_styles(text: str, entities) -> list:
    styles = [_CharStyle() for _ in range(len(text))]
    if not entities:
        return styles
    mapping = _utf16_map(text)
    for ent in entities:
        start = mapping.get(getattr(ent, "offset", 0))
        end = mapping.get(getattr(ent, "offset", 0) + getattr(ent, "length", 0))
        if start is None or end is None or end <= start:
            continue
        name = type(ent).__name__
        for i in range(start, end):
            style = styles[i]
            if name == "MessageEntityBold":
                style.bold = True
            elif name == "MessageEntityItalic":
                style.italic = True
            elif name == "MessageEntityUnderline":
                style.underline = True
            elif name == "MessageEntityStrike":
                style.strike = True
            elif name in ("MessageEntityCode", "MessageEntityPre"):
                style.mono = True
            elif name == "MessageEntitySpoiler":
                style.spoiler = True
            elif name in ("MessageEntityBlockquote", "MessageEntityExpandableBlockquote"):
                style.blockquote = True
            elif name in _LINK_ENTITIES:
                style.link = True
            elif name == "MessageEntityCustomEmoji":
                style.custom_emoji = getattr(ent, "document_id", None)
    return styles


# =============================================================================
#   富文本（RichText / PageBlock）→ 样式与可渲染文本
# =============================================================================


# RichText 修饰符：递归子节点并叠加一项样式
_RICH_MODIFIERS = {
    "TextBold": "bold",
    "TextItalic": "italic",
    "TextUnderline": "underline",
    "TextStrike": "strike",
    "TextFixed": "mono",
    "TextSpoiler": "spoiler",
    "TextSubscript": "sub",
    "TextSuperscript": "sup",
    "TextUrl": "link",
    "TextEmail": "link",
    "TextPhone": "link",
    "TextMention": "link",
    "TextHashtag": "link",
    "TextBotCommand": "link",
    "TextCashtag": "link",
    "TextAutoUrl": "link",
    "TextAutoEmail": "link",
    "TextAutoPhone": "link",
    "TextBankCard": "link",
    "TextMentionName": "link",
}


def _rich_walk(text, style: dict, out: list):
    """递归遍历 RichText 树，输出 [(片段文本, 样式dict, custom_emoji_id)]。"""
    if text is None:
        return
    name = type(text).__name__
    if name == "TextEmpty":
        return
    if name == "TextPlain":
        value = getattr(text, "text", "") or ""
        if value:
            out.append((value, dict(style), None))
        return
    if name == "TextConcat":
        for item in (getattr(text, "texts", None) or []):
            _rich_walk(item, style, out)
        return
    if name == "TextCustomEmoji":
        alt = getattr(text, "alt", "") or "😀"
        out.append((alt, dict(style), getattr(text, "document_id", None)))
        return
    if name == "TextDate":
        out.append((_rich_date_text(text), dict(style), None))
        return
    if name == "TextImage":
        out.append(("[图片]", dict(style), None))
        return
    if name == "TextMath":
        for piece, extra in _latex_runs(getattr(text, "source", "") or ""):
            merged = dict(style)
            merged.update(extra)
            out.append((piece, merged, None))
        return
    if name in _RICH_MODIFIERS:
        style[_RICH_MODIFIERS[name]] = True
    child = getattr(text, "text", None)
    if child is not None:
        _rich_walk(child, style, out)


# ---------------------------------------------------------------------------
#   LaTeX -> 带上下标样式的文本片段
# ---------------------------------------------------------------------------

# 常用符号/希腊字母/运算符
_LATEX_SYMBOLS = {
    "infty": "∞", "infinity": "∞", "partial": "∂", "nabla": "∇",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "varpi": "ϖ", "rho": "ρ", "sigma": "σ", "varsigma": "ς",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
    "Omega": "Ω",
    "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "sum": "∑", "prod": "∏", "coprod": "∐",
    "times": "×", "div": "÷", "pm": "±", "mp": "∓", "cdot": "·", "ast": "∗",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "sim": "∼", "propto": "∝",
    "ll": "≪", "gg": "≫",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "supset": "⊃",
    "subseteq": "⊆", "supseteq": "⊇", "cup": "∪", "cap": "∩",
    "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "nexists": "∄", "neg": "¬", "lnot": "¬",
    "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔",
    "mapsto": "↦", "uparrow": "↑", "downarrow": "↓",
    "infty": "∞", "angle": "∠", "perp": "⊥", "parallel": "∥",
    "degree": "°", "circ": "∘", "bullet": "•", "star": "⋆",
    "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "langle": "⟨", "rangle": "⟩", "Vert": "‖", "vert": "|",
    "ldots": "…", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱",
    "quad": "  ", "qquad": "    ", ",": " ", ";": " ", "!": "", " ": " ",
    "%": "%", "&": "", "$": "", "#": "#", "{": "{", "}": "}",
    "_": "_", "^": "^",
}

# unicode 上下标映射，供无法用样式渲染的场合兜底
_SUB_MAP = str.maketrans({
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅",
    "6": "₆", "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋",
    "=": "₌", "(": "₍", ")": "₎", "a": "ₐ", "e": "ₑ", "h": "ₕ",
    "i": "ᵢ", "j": "ⱼ", "k": "ₖ", "l": "ₗ", "m": "ₘ", "n": "ₙ",
    "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ", "t": "ₜ", "u": "ᵤ",
    "v": "ᵥ", "x": "ₓ",
})
_SUP_MAP = str.maketrans({
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶",
    "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽",
    ")": "⁾", "n": "ⁿ", "i": "ⁱ", "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ",
    "e": "ᵉ", "g": "ᵍ", "h": "ʰ", "k": "ᵏ", "l": "ˡ", "m": "ᵐ", "o": "ᵒ",
    "p": "ᵖ", "r": "ʳ", "s": "ˢ", "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ",
    "x": "ˣ", "y": "ʸ", "z": "ᶻ",
})


def _latex_script(text: str, base: str):
    """把 ^/_ 的参数转成 Unicode 上下标。

    返回 (文本, 是否已用 Unicode 表达)。已转换的不再叠加 sub/sup 样式，
    否则会被二次缩小并再次偏移。转不了的退回原文本 + 样式上/下标。
    """
    if not text:
        return "", False
    table = _SUB_MAP if base == "sub" else _SUP_MAP
    converted = text.translate(table)
    if len(converted) == len(text):
        if not any(o.isalnum() and o == m for o, m in zip(text, converted)):
            return converted, True
    return text, False


def _latex_read_group(source: str, index: int):
    """从 index 处读取一个 {..} 分组或单个 token，返回 (内容, 新下标)。"""
    if index >= len(source):
        return "", index
    if source[index] == "{":
        depth = 0
        start = index + 1
        while index < len(source):
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
                if depth == 0:
                    return source[start:index], index + 1
            index += 1
        return source[start:], index
    if source[index] == "\\":
        match = re.match(r"\\[A-Za-z]+", source[index:])
        if match:
            return match.group(), index + len(match.group())
        return source[index:index + 2], index + 2
    return source[index], index + 1


def _latex_runs(source: str) -> list:
    """把一段 LaTeX 转成 [(文本, 样式增补)]，上下标用样式表达。

    仅覆盖富文本消息里常见的简写公式（积分/求和/分数/根号/上下标/希腊字母），
    不追求完整排版，但相比直接显示源码已经接近真实观感。
    """
    if not source:
        return []
    out = []
    buffer = []

    def flush(style=None):
        if buffer:
            out.append(("".join(buffer), dict(style) if style else {}))
            buffer.clear()

    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == "\\":
            match = re.match(r"\\([A-Za-z]+)", source[i:])
            if match:
                cmd = match.group(1)
                i += len(match.group())
                if cmd == "frac":
                    num, i = _latex_read_group(source, i)
                    while i < n and source[i].isspace():
                        i += 1
                    den, i = _latex_read_group(source, i)
                    num_text = "".join(p for p, _s in _latex_runs(num))
                    den_text = "".join(p for p, _s in _latex_runs(den))
                    if len(num_text) > 1:
                        num_text = f"({num_text})"
                    if len(den_text) > 1:
                        den_text = f"({den_text})"
                    buffer.append(f"{num_text}/{den_text}")
                elif cmd == "sqrt":
                    arg, i = _latex_read_group(source, i)
                    inner = "".join(p for p, _s in _latex_runs(arg))
                    buffer.append(f"√{inner}")
                elif cmd in ("left", "right", "displaystyle", "textstyle",
                             "limits", "nolimits", "mathrm", "mathbf",
                             "operatorname"):
                    if cmd in ("mathrm", "mathbf", "operatorname"):
                        arg, i = _latex_read_group(source, i)
                        for part, style in _latex_runs(arg):
                            buffer.append(part)
                    continue
                elif cmd == "text":
                    arg, i = _latex_read_group(source, i)
                    buffer.append(arg)
                else:
                    buffer.append(_LATEX_SYMBOLS.get(cmd, cmd))
                continue
            symbol = _LATEX_SYMBOLS.get(source[i + 1:i + 2])
            buffer.append(symbol if symbol is not None else source[i + 1:i + 2])
            i += 2
            continue
        if ch in "^_":
            base = "sup" if ch == "^" else "sub"
            arg, i = _latex_read_group(source, i + 1)
            script_text = "".join(p for p, _s in _latex_runs(arg))
            flush()
            mapped, unicode_done = _latex_script(script_text, base)
            out.append((mapped, {} if unicode_done else {base: True}))
            continue
        if ch == "{":
            arg, i = _latex_read_group(source, i)
            buffer.append("".join(p for p, _s in _latex_runs(arg)))
            continue
        if ch == "}":
            i += 1
            continue
        if ch in ("$",):
            i += 1
            continue
        buffer.append(ch)
        i += 1
    flush()
    return [(text, style) for text, style in out if text]


def _rich_runs(text) -> list:
    """RichText → [(片段文本, 样式dict, custom_emoji_id)]。"""
    out = []
    _rich_walk(text, {}, out)
    return out


def _rich_plain(text) -> str:
    return "".join(part for part, _style, _emoji in _rich_runs(text))


def _rich_date_text(text) -> str:
    """按 TG 的 textDate 标志本地化日期文本。"""
    import time as _time
    raw = getattr(text, "date", None)
    try:
        when = raw if isinstance(raw, datetime) else datetime.fromtimestamp(int(raw))
        if when.tzinfo is None:
            when = when.astimezone()
    except Exception:
        return _rich_plain(getattr(text, "text", None))
    if getattr(text, "relative", False):
        delta = _time.time() - when.timestamp()
        if delta < 60:
            return "刚刚"
        if delta < 3600:
            return f"{int(delta // 60)} 分钟前"
        if delta < 86400:
            return f"{int(delta // 3600)} 小时前"
        return f"{int(delta // 86400)} 天前"
    if getattr(text, "day_of_week", False):
        week = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][when.weekday()]
        return f"{week} {when.strftime('%Y年%m月%d日')} {when.strftime('%H:%M')}"
    if getattr(text, "long_date", False):
        return when.strftime("%Y年%m月%d日")
    if getattr(text, "short_date", False):
        return when.strftime("%m月%d日")
    if getattr(text, "long_time", False):
        return when.strftime("%H:%M:%S")
    if getattr(text, "short_time", False):
        return when.strftime("%H:%M")
    return when.strftime("%Y年%m月%d日 %H:%M")


def _rich_to_token_runs(rich_text, size: int, custom_emoji: dict,
                        base_color: str = None, force_bold: bool = False,
                        force_styles: dict = None):
    """RichText → token 列表（复用 _tokenize 的样式回退/emoji 逻辑）。"""
    tokens = []
    for part, style_map, emoji_id in _rich_runs(rich_text):
        if not part:
            continue
        style = _CharStyle()
        for key, value in style_map.items():
            setattr(style, key, value)
        if force_styles:
            for key, value in force_styles.items():
                setattr(style, key, value)
        if force_bold:
            style.bold = True
        if emoji_id and custom_emoji.get(emoji_id) is not None:
            style.custom_emoji = emoji_id
        color = _style_color(style, base_color)
        tokens.extend(_tokenize(part, None, size, custom_emoji, False, color,
                                fixed_style=style))
    return tokens


def _rich_custom_emoji_ids(rich_text) -> list:
    return [emoji_id for _part, _style, emoji_id in _rich_runs(rich_text) if emoji_id]


# 富文本块类型 → (字号倍数, 是否加粗, 是否等宽, 对齐, 段前间距, 段后间距)
_RICH_BLOCK_STYLE = {
    "PageBlockTitle": (1.35, True, False, "left", 4, 6),
    "PageBlockKicker": (0.85, True, False, "left", 2, 3),
    "PageBlockHeader": (1.15, True, False, "left", 6, 4),
    "PageBlockSubheader": (1.05, True, False, "left", 4, 3),
    "PageBlockSubtitle": (1.0, True, False, "left", 2, 3),
    "PageBlockHeading1": (1.5, True, False, "left", 8, 6),
    "PageBlockHeading2": (1.3, True, False, "left", 7, 5),
    "PageBlockHeading3": (1.15, True, False, "left", 6, 4),
    "PageBlockHeading4": (1.05, True, False, "left", 5, 3),
    "PageBlockHeading5": (1.0, True, False, "left", 4, 3),
    "PageBlockHeading6": (0.95, True, False, "left", 4, 3),
    "PageBlockParagraph": (1.0, False, False, "left", 3, 3),
    "PageBlockPreformatted": (0.95, False, True, "left", 4, 4),
    "PageBlockFooter": (0.85, False, False, "left", 5, 2),
    "PageBlockThinking": (0.95, False, False, "left", 3, 3),
    "PageBlockAuthorDate": (0.9, False, False, "left", 2, 3),
}

_RICH_QUOTE_TYPES = {"PageBlockBlockquote", "PageBlockPullquote",
                     "PageBlockBlockquoteBlocks"}
_RICH_MEDIA_TYPES = {"PageBlockPhoto", "PageBlockVideo", "PageBlockAudio",
                     "PageBlockDocument", "PageBlockEmbed", "PageBlockMap",
                     "PageBlockCollage", "PageBlockSlideshow", "PageBlockChannel",
                     "PageBlockRelatedArticles"}
_RICH_MEDIA_LABEL = {
    "PageBlockPhoto": "[图片]",
    "PageBlockVideo": "[视频]",
    "PageBlockAudio": "[音频]",
    "PageBlockDocument": "[文件]",
    "PageBlockEmbed": "[嵌入内容]",
    "PageBlockMap": "[位置]",
    "PageBlockCollage": "[相册]",
    "PageBlockSlideshow": "[幻灯片]",
    "PageBlockChannel": "[频道]",
    "PageBlockRelatedArticles": "[相关文章]",
}


def _rich_list_prefix(item, index: int) -> str:
    if getattr(item, "checkbox", False):
        return "☑ " if getattr(item, "checked", False) else "☐ "
    num = getattr(item, "num", None)
    if num:
        return f"{num}. "
    if getattr(item, "value", None):
        return f"{item.value}. "
    return "• "


def _rich_ordered_prefix(item, index: int) -> str:
    num = getattr(item, "num", None) or getattr(item, "value", None)
    return f"{num}. " if num else f"{index + 1}. "


def _render_rich_blocks(blocks, size: int, max_w: int, custom_emoji: dict,
                        color: str = TEXT_COLOR, meta: dict = None,
                        reserve_last: int = 0):
    """把富文本 PageBlock 列表渲染成一张图（标题/列表/引用/公式/代码等）。

    返回 (image, meta)。meta 用于把时间贴到最后一个文本块的末行。
    """
    sections = []  # [(tokens, max_w, align, gap_before, gap_after, quote)]

    def add_text(rich_text, scale=1.0, bold=False, align="left", gap_b=3,
                 gap_a=3, quote=False, prefix="", max_scale=1.0):
        block_size = max(1, int(size * scale))
        tokens = _rich_to_token_runs(rich_text, block_size, custom_emoji, color,
                                     force_bold=bold)
        if prefix:
            prefix_style = _CharStyle()
            prefix_style.bold = bold
            prefix_tokens = _tokenize(prefix, None, block_size, custom_emoji,
                                      False, color, fixed_style=prefix_style)
            tokens = prefix_tokens + tokens
        if not tokens:
            return
        sections.append((tokens, block_size, int(max_w * max_scale),
                         align, gap_b, gap_a, quote))

    def walk(block_list, indent=0):
        for block in (block_list or []):
            name = type(block).__name__
            if name in _RICH_BLOCK_STYLE:
                scale, bold, _mono, align, gap_b, gap_a = _RICH_BLOCK_STYLE[name]
                add_text(getattr(block, "text", None), scale, bold, align,
                         gap_b, gap_a, max_scale=0.86 if indent else 1.0)
            elif name in _RICH_QUOTE_TYPES:
                add_text(getattr(block, "text", None), 1.0, False, "left",
                         5, 5, quote=True, max_scale=0.94)
                caption = getattr(block, "caption", None)
                if caption is not None and _rich_plain(caption):
                    add_text(caption, 0.85, False, "left", 1, 4, quote=True,
                             max_scale=0.94)
                nested = getattr(block, "blocks", None)
                if nested:
                    walk(nested, indent + 1)
            elif name in ("PageBlockList", "PageBlockOrderedList"):
                ordered = name == "PageBlockOrderedList"
                for index, item in enumerate(getattr(block, "items", None) or []):
                    prefix = (_rich_ordered_prefix(item, index) if ordered
                              else _rich_list_prefix(item, index))
                    item_text = getattr(item, "text", None)
                    if item_text is not None:
                        add_text(item_text, 1.0, False, "left", 2, 2,
                                 prefix=prefix, max_scale=0.9)
                    else:
                        for sub in (getattr(item, "blocks", None) or []):
                            walk([sub], indent + 1)
            elif name == "PageBlockTable":
                rows = getattr(block, "rows", None) or []
                for row in rows:
                    cells = []
                    for cell in (getattr(row, "cells", None) or []):
                        value = _rich_plain(getattr(cell, "text", None))
                        if value:
                            cells.append(value)
                    if not cells:
                        continue
                    text = "  ·  ".join(cells)
                    add_text(_plain_rich_text(text), 0.95, False, "left",
                             2, 2, max_scale=0.96)
            elif name == "PageBlockDetails":
                add_text(getattr(block, "title", None), 1.0, True, "left", 4, 2)
                walk(getattr(block, "blocks", None), indent + 1)
            elif name == "PageBlockMath":
                # 公式块的 source 是 LaTeX 字符串，包成 TextMath 走公式转换
                source = getattr(block, "source", "") or ""
                if source:
                    add_text(_math_rich_text(source), 1.05, False, "center",
                             5, 5)
            elif name == "PageBlockDivider":
                # 分隔线：用一个空段占位，绘制阶段画横线
                sections.append(([], 0, max_w, "divider", 4, 4, False))
            elif name == "PageBlockUnsupported":
                add_text(_plain_rich_text("[不支持的内容]"), 0.9, False,
                         "left", 3, 3)
            elif name in _RICH_MEDIA_TYPES:
                add_text(_plain_rich_text(_RICH_MEDIA_LABEL.get(name, "[媒体]")),
                         0.95, False, "left", 3, 3)
        return

    walk(blocks)
    if not sections:
        return None, {}

    # 逐段渲染；引用段额外留出左侧竖线的空间
    quote_gutter = S(14) if any(sec[6] for sec in sections) else 0
    last_text_index = max(
        (i for i, sec in enumerate(sections)
         if sec[3] not in ("divider", "center") and not sec[6]), default=-1)
    images = []
    for index, (tokens, block_size, block_max_w, align, gap_b, gap_a,
                quote) in enumerate(sections):
        if align == "divider":
            images.append((None, {}, align, gap_b, gap_a, quote))
            continue
        sub_meta = {}
        avail_w = max(block_size, block_max_w - (quote_gutter if quote else 0))
        reserve = reserve_last if index == last_text_index else 0
        sub = _layout_tokens(tokens, block_size, avail_w, sub_meta, reserve)
        images.append((sub, sub_meta, align, gap_b, gap_a, quote))

    text_w = max((img.width + (quote_gutter if q else 0)
                  for img, _m, _a, _b, _c, q in images if img is not None),
                 default=1)
    total_w = max(1, text_w)
    # 首段不留段前间距、末段不留段后间距，避免与气泡内边距叠加
    total_h = max(1, sum(
        (0 if index == 0 else S(gap_b))
        + (img.height if img is not None else S(1))
        + (0 if index == len(images) - 1 else S(gap_a))
        for index, (img, _m, _a, gap_b, gap_a, _q) in enumerate(images)))

    canvas = Image.new("RGBA", (total_w + 2, total_h + 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    y = 0
    last_meta = {}
    last_top = 0
    last_inline = True
    for index, (img, sub_meta, align, gap_b, gap_a, quote) in enumerate(images):
        # 首段不留段前间距、末段不留段后间距，避免与气泡内边距叠加
        y += 0 if index == 0 else S(gap_b)
        if align == "divider":
            line_y = y + S(1)
            draw.line((0, line_y, total_w, line_y), fill=_hex_to_rgb(BUBBLE_BORDER),
                      width=S(1))
            y += S(1) + S(gap_a)
            last_top = y
            last_meta = {}
            last_inline = False
            continue
        gutter = quote_gutter if quote else 0
        if align == "center":
            x = gutter + (total_w - gutter - img.width) // 2
        else:
            x = gutter
        if quote:
            # 引用段的左侧竖线
            draw.rounded_rectangle(
                (max(0, x - S(8)), y, max(0, x - S(8)) + S(3), y + img.height),
                radius=S(2), fill=_hex_to_rgb(LINK_COLOR) + (255,))
        canvas.alpha_composite(img, (int(x), int(y)))
        last_top = y + int(sub_meta.get("last_top", 0))
        last_meta = sub_meta
        last_inline = (align != "center" and not quote)
        if index < len(images) - 1:
            y += img.height + S(gap_a)
        else:
            y += img.height

    if meta is not None:
        # 末段是居中/引用/分隔线时时间不适合并排，last_line_w 置满宽强制换行
        last_line_w = int(last_meta.get("last_line_w", 0))
        if not last_inline:
            last_line_w = total_w
        meta["width"] = total_w + 2
        meta["height"] = total_h + 2
        meta["last_line_w"] = min(last_line_w, total_w)
        meta["last_line_h"] = int(last_meta.get("last_line_h", size))
        meta["last_top"] = int(last_top)
        meta["last_ascent"] = int(last_meta.get("last_ascent", size))
        meta["line_count"] = len(images)
    return canvas, (meta if meta is not None else {})


class TextPlain:
    """无 Telethon RichText 类型时的最小替身（类名需与 TL 类型一致）。"""

    def __init__(self, text):
        self.text = text


class TextMath:
    """无 Telethon RichText 类型时的公式替身（类名需与 TL 类型一致）。"""

    def __init__(self, source):
        self.source = source


_RICH_TYPES = {"TextPlain": TextPlain, "TextMath": TextMath}


def _wrap_rich(name: str, **kwargs):
    """优先用 Telethon 的 RichText 类型，缺类型时退回本地替身。"""
    try:
        from telethon.tl import types as _tl
        cls = getattr(_tl, name, None)
        if cls is not None:
            return cls(**kwargs)
    except Exception:
        pass
    return _RICH_TYPES.get(name, TextPlain)(**kwargs)


def _plain_rich_text(text: str):
    """把普通字符串包装成 RichText（用于占位/表格文本）。"""
    return _wrap_rich("TextPlain", text=text)


def _math_rich_text(source: str):
    """把 LaTeX 字符串包装成 RichText 公式节点。"""
    return _wrap_rich("TextMath", source=source)


def _style_key(style: _CharStyle) -> str:
    if style.mono:
        return "mono_bold" if style.bold else "mono"
    if style.bold and style.italic:
        return "bolditalic"
    if style.bold:
        return "bold"
    if style.italic:
        return "italic"
    return "regular"


def _style_color(style: _CharStyle, base_color: str = None) -> str:
    if style.link:
        return LINK_COLOR
    return base_color or TEXT_COLOR


# =============================================================================
#   富文本：排版
# =============================================================================

class _Token:
    __slots__ = ("text", "kind", "font", "color", "width", "height",
                 "style", "image", "ascent", "descent")

    def __init__(self, text="", kind="text", font=None, color=TEXT_COLOR,
                 width=0, height=0, style=None, image=None, ascent=0, descent=0):
        self.text = text
        self.kind = kind
        self.font = font
        self.color = color
        self.width = width
        self.height = height
        self.style = style
        self.image = image
        self.ascent = ascent
        self.descent = descent


def _emoji_size(size: int) -> int:
    return int(size * 1.08)


def _base_emoji(cluster: str) -> str:
    """Pillow(无 Raqm) 不合成 ZWJ/肤色/变体序列，退回到基础码点绘制。"""
    value = cluster.replace("\uFE0F", "")
    for modifier in _SKIN_TONES:
        value = value.replace(modifier, "")
    if "\u200D" in value:
        value = value.split("\u200D")[0]
    return value or cluster


def _render_emoji(cluster: str, box: int) -> Optional[Image.Image]:
    path = _ensure_font("emoji")
    if not path:
        return None

    # NotoColorEmoji（CBDT 位图字体）只支持固定 109px，其它尺寸需先按 109 渲染再缩放
    render_box = 109 if "NotoColorEmoji" in path else box

    keycap = _KEYCAP_RE.match(cluster)
    if keycap:
        image = Image.new("RGBA", (box, box), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((1, 1, box - 2, box - 2), radius=box // 6,
                               fill=(90, 96, 106, 255))
        font = _font("bold", int(box * 0.62))
        draw.text((box // 2, box // 2), keycap.group(1), font=font,
                  fill=(255, 255, 255, 255), anchor="mm")
        return image

    def draw_one(value):
        try:
            font = ImageFont.truetype(path, render_box)
        except Exception:
            return None
        pad = render_box * 3
        image = Image.new("RGBA", (pad, pad), (0, 0, 0, 0))
        ImageDraw.Draw(image).text((render_box, render_box), value, font=font,
                                   embedded_color=True, fill=(0, 0, 0, 255),
                                   anchor="la")
        bounds = image.getbbox()
        return image.crop(bounds) if bounds else None

    image = draw_one(cluster)
    limit = render_box * 1.35
    if image is None or image.width > limit:
        image = draw_one(_base_emoji(cluster))
    if image is None:
        return None
    ratio = min(box / image.width, box / image.height)
    return image.resize((max(1, int(image.width * ratio)),
                         max(1, int(image.height * ratio))), Image.LANCZOS)


def _tokenize(text: str, entities, size: int, custom_emoji: dict,
              force_bold: bool = False, base_color: str = None,
              fixed_style: "_CharStyle" = None) -> list:
    if fixed_style is not None:
        styles = [fixed_style] * len(text)
    else:
        styles = _build_styles(text, entities)
        if force_bold:
            for style in styles:
                style.bold = True
    emoji_size = _emoji_size(size)
    tokens = []
    for match in regex.finditer(r"\X", text):
        cluster = match.group()
        index = match.start()
        if cluster == "\r":
            continue
        if cluster == "\n":
            tokens.append(_Token(text="\n", kind="newline"))
            continue
        style = styles[index] if index < len(styles) else _CharStyle()
        if style.custom_emoji:
            image = custom_emoji.get(style.custom_emoji)
            if image is not None:
                image = image.resize((emoji_size, emoji_size), Image.LANCZOS)
                tokens.append(_Token(kind="cemoji", width=emoji_size,
                                     height=emoji_size, image=image, style=style))
                continue
        if _is_emoji_cluster(cluster):
            image = _render_emoji(cluster, emoji_size)
            if image is not None:
                tokens.append(_Token(kind="cemoji", width=image.width,
                                     height=image.height, image=image, style=style))
                continue
        font_size = int(size * MONO_RATIO) if style.mono else size
        if style.sub or style.sup:
            font_size = max(1, int(font_size * 0.72))
        font, drawn = _font_and_text(_style_key(style), font_size, cluster)
        width = font.getlength(drawn)
        ascent, descent = font.getmetrics()
        tokens.append(_Token(text=drawn, kind="text", font=font,
                             color=_style_color(style, base_color), width=width,
                             style=style, ascent=ascent, descent=descent))
    return tokens


def _can_break_before(token: _Token, prev: _Token) -> bool:
    if token.kind != "text" or prev is None:
        return False
    if token.text and token.text[0] in _STICKY:
        return False
    if prev.kind != "text":
        return True
    if prev.text and prev.text[-1].isspace():
        return True
    return _is_cjk_cluster(prev.text) or _is_cjk_cluster(token.text)


def _wrap(tokens: list, max_w: int, reserve_last: int = 0) -> list:
    lines = []
    current = []
    current_w = 0
    for token in tokens:
        if token.kind == "newline":
            lines.append(current)
            current = []
            current_w = 0
            continue
        if current and current_w + token.width > max_w and _can_break_before(token, current[-1]):
            lines.append(current)
            current = [token]
            current_w = token.width
        else:
            current.append(token)
            current_w += token.width
    if current or not lines:
        lines.append(current)
    # 末行给时间戳留位：末行太宽时把尾部折到新的一行，让时间能并排在末行右侧
    if reserve_last > 0 and lines:
        last = lines[-1]
        last_w = sum(token.width for token in last)
        if len(last) > 1 and last_w + reserve_last > max_w:
            lines = lines[:-1] + _wrap(last, max_w - reserve_last, 0)
    return lines


def _line_metrics(line: list, size: int):
    ascent = 0
    descent = 0
    height = 0
    for token in line:
        if token.kind == "text":
            ascent = max(ascent, token.ascent)
            descent = max(descent, token.descent)
        else:
            height = max(height, token.height)
    if ascent == 0:
        ascent = int(size * 1.0)
        descent = int(size * 0.28)
    line_h = max(height, ascent + descent, int(size * LINE_RATIO))
    return ascent, descent, line_h


def _render_text_meta(text: str, entities, size: int, max_w: int,
                      color: str = TEXT_COLOR, custom_emoji: dict = None,
                      force_bold: bool = False, reserve_last: int = 0):
    """同 _render_text，但额外返回排版元信息（供时间戳使用）。"""
    meta = {}
    image = _render_text(text, entities, size, max_w, color, custom_emoji,
                         force_bold, meta, reserve_last)
    return image, meta


def _render_text(text: str, entities, size: int, max_w: int,
                 color: str = TEXT_COLOR, custom_emoji: dict = None,
                 force_bold: bool = False, meta: dict = None,
                 reserve_last: int = 0):
    custom_emoji = custom_emoji or {}
    tokens = _tokenize(text, entities, size, custom_emoji, force_bold, color)
    return _layout_tokens(tokens, size, max_w, meta, reserve_last)


def _draw_code_bg(draw, start_x, end_x, y, line_h):
    if end_x <= start_x:
        return
    draw.rounded_rectangle(
        (start_x - S(2), y + S(1), end_x + S(2), y + line_h - S(1)),
        radius=S(4), fill=CODE_BG)


def _render_rich_text(rich_text, size: int, max_w: int,
                      color: str = TEXT_COLOR, custom_emoji: dict = None,
                      force_bold: bool = False, meta: dict = None,
                      reserve_last: int = 0):
    """渲染 RichText 节点，样式由富文本树决定，排版复用 _render_text。"""
    custom_emoji = custom_emoji or {}
    tokens = _rich_to_token_runs(rich_text, size, custom_emoji, color, force_bold)
    return _layout_tokens(tokens, size, max_w, meta, reserve_last)


def _layout_tokens(tokens, size: int, max_w: int, meta: dict = None,
                   reserve_last: int = 0):
    """与 _render_text 相同的排版/绘制，但接受现成的 token 列表。"""
    lines = _wrap(tokens, max_w, reserve_last)

    metrics = [_line_metrics(line, size) for line in lines]
    line_widths = [sum(token.width for token in line) for line in lines]
    width = max(line_widths) if line_widths else 0
    width = max(1, int(width))
    height = max(1, sum(m[2] for m in metrics))

    if meta is not None:
        last_top = sum(m[2] for m in metrics[:-1]) if len(metrics) > 1 else 0
        meta["width"] = width
        meta["height"] = height
        meta["last_line_w"] = int(line_widths[-1]) if line_widths else 0
        meta["last_line_h"] = int(metrics[-1][2]) if metrics else size
        meta["last_top"] = int(last_top)
        meta["last_ascent"] = int(metrics[-1][0]) if metrics else size
        meta["line_count"] = len(lines)

    image = Image.new("RGBA", (width + 2, height + 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    y = 0
    for line, (ascent, descent, line_h) in zip(lines, metrics):
        positions = []
        x = 0
        for token in line:
            positions.append(x)
            x += token.width

        run_start = None
        run_end = 0
        for token, tx in zip(line, positions):
            mono = token.kind == "text" and token.style.mono
            if mono:
                if run_start is None:
                    run_start = tx
                run_end = tx + token.width
            elif run_start is not None:
                _draw_code_bg(draw, run_start, run_end, y, line_h)
                run_start = None
        if run_start is not None:
            _draw_code_bg(draw, run_start, run_end, y, line_h)

        for token, x in zip(line, positions):
            if token.kind == "text":
                baseline = y + ascent
                if token.style.sup:
                    baseline = y + int(ascent * 0.55)
                elif token.style.sub:
                    baseline = y + line_h - S(2)
                draw.text((x, baseline), token.text, font=token.font,
                          fill=token.color, anchor="ls")
                if token.style.underline:
                    line_y = y + line_h - S(2)
                    draw.line((x, line_y, x + token.width, line_y),
                              fill=token.color, width=S(1))
                if token.style.strike:
                    strike_y = baseline - ascent // 2
                    draw.line((x, strike_y, x + token.width, strike_y),
                              fill=token.color, width=S(1))
                if token.style.spoiler:
                    draw.rounded_rectangle(
                        (x - S(1), y + S(2), x + token.width + S(1), y + line_h - S(2)),
                        radius=S(5), fill=(120, 130, 145, 255))
            else:  # cemoji / emoji 图片
                top = y + (line_h - token.height) // 2
                image.alpha_composite(token.image, (int(x), int(top)))
        y += line_h

    return image


# =============================================================================
#   头像
# =============================================================================

_AVATAR_CACHE: dict = {}
_CACHE_LIMIT = 128


def _cache_put(cache: dict, key, value):
    if len(cache) >= _CACHE_LIMIT:
        for stale in list(cache)[: _CACHE_LIMIT // 4]:
            cache.pop(stale, None)
    cache[key] = value


def _make_initials_avatar(name: str, peer_id) -> Image.Image:
    size = S(AVATAR)
    color_a, color_b = AVATAR_COLORS[_peer_index(peer_id, len(AVATAR_COLORS))]
    base = _gradient(size, color_a, color_b).convert("RGBA")

    letters = _initial_letters(None, None, name)
    font_size = int(size * (0.42 if len(letters) > 1 else 0.50))
    font, drawn = _font_and_text("bold", font_size, letters)
    draw = ImageDraw.Draw(base)
    draw.text((size // 2, size // 2 + font_size * 0.02), drawn, font=font,
              fill=(255, 255, 255, 255), anchor="mm")

    base.putalpha(_circle_mask(size))
    return base


async def _get_avatar(client, entity, peer_id, name: str):
    if peer_id is None:
        peer_id = name
    # 缓存的是原图（尺寸无关），每次按当前超采样倍数裁剪，避免尺寸错配
    key = peer_id
    source = _AVATAR_CACHE.get(key)
    if source is None:
        image = None
        if entity is not None:
            data = None
            with contextlib.suppress(Exception):
                data = await client.download_profile_photo(entity, file=io.BytesIO())
            if data:
                with contextlib.suppress(Exception):
                    image = _decode_image(data)
        source = image if image is not None else "initials"
        _cache_put(_AVATAR_CACHE, key, source)

    size = S(AVATAR)
    if source == "initials":
        return _make_initials_avatar(name, peer_id)
    image = _cover_square(source).resize((size, size), Image.LANCZOS)
    image.putalpha(_circle_mask(size))
    return image


# =============================================================================
#   自定义 emoji
# =============================================================================

_CEMOJI_CACHE: dict = {}


async def _load_custom_emoji(client, doc_ids):
    missing = [d for d in {int(i) for i in doc_ids if i} if d not in _CEMOJI_CACHE]
    if not missing:
        return
    result = {}
    with contextlib.suppress(Exception):
        docs = await client(functions.messages.GetCustomEmojiDocumentsRequest(
            document_id=missing))
        for doc in docs:
            doc_id = getattr(doc, "id", None)
            if not doc_id:
                continue
            data = None
            with contextlib.suppress(Exception):
                data = await client.download_media(doc, file=io.BytesIO())
            image = _decode_sticker(
                data.getvalue() if isinstance(data, io.BytesIO) else data,
                getattr(doc, "mime_type", "") or "")
            if image is not None:
                result[doc_id] = image
    for doc_id in missing:
        _cache_put(_CEMOJI_CACHE, doc_id, result.get(doc_id))


# =============================================================================
#   媒体 / 附件
# =============================================================================

async def _download_thumb(msg, big=True):
    """下载图片/视频缩略图。视频最大缩略图可能是视频片段，优先取静态图。"""
    candidates = (-1, 0) if big else (0, -1)
    for thumb in candidates:
        data = None
        with contextlib.suppress(Exception):
            data = await msg.download_media(file=io.BytesIO(), thumb=thumb)
        image = _decode_image(data)
        if image is not None:
            return image
    return None


def _media_from_photo(msg, image: Optional[Image.Image]) -> Optional[Image.Image]:
    if image is None:
        return None
    return _fit(image, S(MEDIA_MAX_W), S(MEDIA_MAX_H))


async def _media_from_sticker(msg, document) -> Optional[Image.Image]:
    data = None
    with contextlib.suppress(Exception):
        data = await msg.download_media(file=io.BytesIO())
    image = _decode_sticker(
        data.getvalue() if isinstance(data, io.BytesIO) else data,
        getattr(document, "mime_type", "") or "")
    if image is None:
        image = await _download_thumb(msg)
    if image is None:
        return None
    # TGS/贴纸常带大量透明留白，裁掉后时间才能紧贴可见图形下方
    image = _trim_alpha(image)
    return _fit(image, S(STICKER_MAX), S(STICKER_MAX))


def _play_badge(image: Image.Image, label: Optional[str]):
    size = image.size
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    radius = S(15)
    draw.ellipse((S(8), S(8), S(8) + radius * 2, S(8) + radius * 2),
                 fill=(0, 0, 0, 120))
    cx = S(8) + radius
    cy = S(8) + radius
    r = int(radius * 0.42)
    draw.polygon([(cx - r // 2, cy - r), (cx - r // 2, cy + r), (cx + r, cy)],
                 fill=(255, 255, 255, 255))
    if label:
        font = _font("bold", S(13))
        width = draw.textlength(label, font=font)
        draw.rounded_rectangle(
            (size[0] - width - S(18), size[1] - S(28), size[0] - S(8), size[1] - S(8)),
            radius=S(6), fill=(0, 0, 0, 130))
        draw.text((size[0] - width - S(13), size[1] - S(18)), label, font=font,
                  fill=(255, 255, 255, 255), anchor="lm")
    return Image.alpha_composite(image, overlay)


def _waveform_bars(values: list, count: int) -> list:
    """把原始波形重采样成 count 根柱子，按 TG 的峰值聚合方式取值。"""
    values = [max(0, int(v)) for v in values if v is not None]
    if not values:
        values = [0] * count
    if len(values) >= count:
        # TG：每根柱取覆盖区间内的峰值（max），保证波形轮廓不丢尖峰
        bars = []
        for i in range(count):
            start = int(i * len(values) / count)
            end = max(start + 1, int((i + 1) * len(values) / count))
            bars.append(max(values[start:end]))
        return bars
    # 样本比柱子少时循环取样
    bars = []
    index = 0.0
    step = len(values) / count
    for _ in range(count):
        bars.append(values[min(len(values) - 1, int(index))])
        index += step
    return bars


def _render_voice(msg, document, accent: str) -> Image.Image:
    """模仿 Telegram 语音消息：左侧播放圆钮，右侧波形 + 时长/大小状态行。

    采用固定的标准宽度（TG 的 msgFileMinWidth），因此比旧版更宽、更接近真实界面。
    """
    attrs = {}
    for attr in getattr(document, "attributes", []):
        if type(attr).__name__ == "DocumentAttributeAudio":
            attrs = attr
            break
    duration = int(getattr(attrs, "duration", 0) or 0)
    waveform = getattr(attrs, "waveform", None) or b""
    size = getattr(document, "size", 0) or 0

    # TG 的 msgFileLayout：padding(12,8,10,8) + thumbSize 44 + thumbSkip 11，
    # 状态行 statusTop 34 落在圆形按钮右侧、波形下方。
    thumb = S(44)
    pad_l, pad_t, pad_r, pad_b = S(12), S(8), S(10), S(8)
    thumb_skip = S(11)
    bar_w, bar_gap = S(2), S(1)
    wave_min, wave_max = S(3), S(17)
    status_top = S(34)

    # 波形宽度按 TG 的 kWaveformSamplesCount(100) 根柱子计算
    wave_w = (bar_w + bar_gap) * 100 - bar_gap
    width = pad_l + thumb + thumb_skip + wave_w + pad_r

    status = _format_duration(duration)
    size_text = _format_size(size)
    if size_text:
        status = f"{status}, {size_text}"
    font = _font("regular", S(13))
    ascent, descent = font.getmetrics()

    height = max(pad_t + thumb + pad_b, status_top + ascent + descent + pad_b)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    accent_rgb = _hex_to_rgb(accent)

    # 播放圆钮 + 三角形
    draw.ellipse((pad_l, pad_t, pad_l + thumb, pad_t + thumb),
                 fill=accent_rgb)
    radius = thumb // 2
    center_y = pad_t + radius
    r = int(radius * 0.42)
    cx = pad_l + radius
    draw.polygon([(cx - r // 2, center_y - r),
                  (cx - r // 2, center_y + r),
                  (cx + r, center_y)],
                 fill=(255, 255, 255, 255))

    wave_left = pad_l + thumb + thumb_skip

    # 波形：与 TG 相同，静音段也有 wave_min 的高度，整体在 wave_max 内居中
    values = list(waveform) if waveform else []
    count = max(1, int(wave_w // (bar_w + bar_gap)))
    bars = _waveform_bars(values, count)
    peak = max(bars) or 1
    wave_center = pad_t + wave_max // 2
    delta = wave_max - wave_min
    for i, value in enumerate(bars):
        bar_h = wave_min + int(value * delta / peak)
        top = wave_center - bar_h // 2
        x = wave_left + i * (bar_w + bar_gap)
        draw.rectangle((x, top, x + bar_w - 1, top + bar_h), fill=accent_rgb)

    # 状态行：时长（+ 文件大小），位于波形下方、播放钮右侧，与 TG 一致
    draw.text((wave_left, status_top), status, font=font,
              fill=(120, 128, 140, 255), anchor="la")
    return image


def _format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _format_size(size) -> str:
    try:
        size = float(size or 0)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _render_document(msg, document, accent: str, title: str, subtitle: str,
                     icon: str = "doc") -> Image.Image:
    height = S(46)
    width = S(MEDIA_MAX_W)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    accent_rgb = _hex_to_rgb(accent)

    radius = S(19)
    circle_x = S(3)
    draw.ellipse((circle_x, (height - radius * 2) // 2, circle_x + radius * 2,
                  (height + radius * 2) // 2), fill=accent_rgb)
    _draw_icon(draw, icon, circle_x + radius, height // 2, radius)

    text_left = circle_x + radius * 2 + S(12)
    font_title = _font_and_text("regular", S(16), title[:1] or "A")[0]
    font_sub = _font_and_text("regular", S(13), subtitle[:1] or "A")[0]
    draw.text((text_left, height // 2 - S(9)),
              _ellipsize(title, "regular", S(16), width - text_left - S(10)),
              font=font_title, fill=TEXT_COLOR, anchor="lm")
    draw.text((text_left, height // 2 + S(10)), subtitle, font=font_sub,
              fill=(130, 138, 150, 255), anchor="lm")
    return image


def _ellipsize(text: str, kind: str, size: int, max_w: int) -> str:
    if _measure_text(text, kind, size) <= max_w:
        return text
    ellipsis = "…"
    while text and _measure_text(text + ellipsis, kind, size) > max_w:
        text = text[:-1]
    return text + ellipsis


def _draw_icon(draw, kind: str, cx: int, cy: int, radius: int):
    r = radius * 0.5
    if kind == "music":
        stem_x = cx + r * 0.35
        stem_w = max(1, int(r * 0.22))
        draw.line((stem_x, cy - r * 0.9, stem_x, cy + r * 0.55),
                  fill=(255, 255, 255, 255), width=stem_w)
        draw.line((stem_x, cy - r * 0.9, cx - r * 0.45, cy - r * 0.45),
                  fill=(255, 255, 255, 255), width=stem_w)
        draw.ellipse((cx - r * 0.85, cy + r * 0.15, cx + r * 0.05, cy + r * 1.0),
                     fill=(255, 255, 255, 255))
        return
    body_w = r * 1.15
    body_h = r * 1.5
    left = cx - body_w / 2
    top = cy - body_h / 2
    right = left + body_w
    bottom = top + body_h
    fold = body_w * 0.34
    draw.polygon([(left, top), (right - fold, top), (right, top + fold),
                  (right, bottom), (left, bottom)], fill=(255, 255, 255, 255))
    for offset in (0.58, 0.78):
        line_y = top + body_h * offset
        draw.line((left + body_w * 0.2, line_y, right - body_w * 0.2, line_y),
                  fill=(_hex_to_rgb(CODE_BG)), width=max(1, int(r * 0.14)))


async def _render_media(msg, accent: str):
    """返回 (image, is_sticker, is_row, is_voice)。

    is_row 表示行式附件（语音/音频/文件/联系人等）；is_voice 进一步区分语音，
    语音的时间与状态行同底显示，其它行式附件在下方另起一行。
    """
    if msg.photo:
        return _media_from_photo(msg, await _download_thumb(msg)), False, False, False

    if msg.sticker:
        document = msg.sticker
        image = await _media_from_sticker(msg, document)
        return image, True, False, False

    if msg.video or msg.gif:
        label = "GIF" if msg.gif else _format_duration(
            getattr(msg, "video", None) and getattr(msg.video, "duration", 0) or 0)
        image = _media_from_photo(msg, await _download_thumb(msg))
        if image is None:
            return None, False, False, False
        if msg.gif:
            label = "GIF"
        if label:
            image = _play_badge(image, label)
        return image, False, False, False

    if msg.video_note:
        return _media_from_photo(msg, await _download_thumb(msg)), False, False, False

    if msg.voice:
        document = msg.voice
        return _render_voice(msg, document, accent), False, True, True

    if msg.audio:
        document = msg.audio
        attrs = {}
        for attr in getattr(document, "attributes", []):
            if type(attr).__name__ == "DocumentAttributeAudio":
                attrs = attr
                break
        title = getattr(attrs, "title", None) or _document_name(document) or "Audio"
        performer = getattr(attrs, "performer", None) or "Unknown"
        subtitle = f"{performer} · {_format_duration(getattr(attrs, 'duration', 0))}"
        return _render_document(msg, document, accent, title, subtitle,
                                "music"), False, True, False

    if msg.document:
        document = msg.document
        title = _document_name(document) or "File"
        subtitle = _format_size(getattr(document, "size", 0))
        return _render_document(msg, document, accent, title, subtitle,
                                "doc"), False, True, False

    if msg.contact:
        first = getattr(msg.contact, "first_name", "") or ""
        last = getattr(msg.contact, "last_name", "") or ""
        phone = getattr(msg.contact, "phone_number", "") or ""
        return _render_document(msg, None, accent, (first + " " + last).strip() or "Contact",
                                phone, "doc"), False, True, False

    if msg.geo:
        return _render_document(msg, None, accent, "Location", "", "doc"), False, True, False

    if getattr(msg, "poll", None):
        question = getattr(msg.poll, "question", "") or "Poll"
        return _render_document(msg, None, accent, question, "Poll", "doc"), False, True, False

    return None, False, False, False


# =============================================================================
#   消息数据提取
# =============================================================================

class QuoteMessage:
    def __init__(self):
        self.name = "?"
        self.name_color = NAME_COLORS[0]
        self.sender_id = None
        self.avatar = None
        self.show_avatar = False
        self.show_name = False
        self.emoji_status = None
        # 气泡内容按视觉顺序排列，支持相册（多条媒体 + 文字交错）
        # {"kind": "reply"|"media"|"text", ...}
        self.blocks = []
        self.media_only = False
        self.reply_color = NAME_COLORS[0]
        self.time_text = ""
        self.time_pending = False


def _apply_time(data: QuoteMessage):
    """时间贴到最后一个内容块：正文贴末行，贴纸放下方，行式附件贴行内/行尾。"""
    if not data.time_text:
        return
    for block in reversed(data.blocks):
        kind = block["kind"]
        if kind == "reply":
            continue
        if kind == "text":
            block["image"] = _attach_time(
                block["image"], block.get("meta") or {}, data.time_text,
                S(MAX_TEXT_W))
            return
        if kind == "media":
            if block.get("sticker"):
                block["image"] = _attach_sticker_time(block["image"], data.time_text)
            elif block.get("row"):
                block["image"] = _attach_time_line(
                    block["image"], data.time_text, inline=block.get("voice", False))
            else:
                data.time_pending = True
            return
    data.time_pending = True


def _display_name(entity, msg) -> str:
    if entity is not None:
        first = getattr(entity, "first_name", None)
        last = getattr(entity, "last_name", None)
        title = getattr(entity, "title", None)
        if first or last:
            return " ".join(x for x in (first, last) if x)
        if title:
            return title
    name = getattr(msg, "post_author", None)
    return name or "Unknown"


def _emoji_status_id(entity):
    status = getattr(entity, "emoji_status", None)
    if status is None:
        return None
    return getattr(status, "document_id", None)


def _message_rich(msg):
    """取消息的 RichMessage（不同 Telethon 版本字段名可能不同）。"""
    for attr in ("rich_message", "richMessage"):
        value = getattr(msg, attr, None)
        if value is not None:
            return value
    return None


async def _collect_text(msg, client, reserve_last: int = 0):
    rich = _message_rich(msg)
    if rich is not None:
        image, meta = await _collect_rich_text(msg, client, rich, reserve_last)
        if image is not None:
            return image, meta

    text = msg.message
    if not text:
        return None, None
    needed = []
    for ent in (msg.entities or []):
        if type(ent).__name__ == "MessageEntityCustomEmoji":
            doc_id = getattr(ent, "document_id", None)
            if doc_id:
                needed.append(doc_id)
    if needed:
        await _load_custom_emoji(client, needed)
    meta = {}
    image = await asyncio.to_thread(
        _render_text, text, msg.entities, S(TEXT_SIZE), S(MAX_TEXT_W),
        TEXT_COLOR, {k: v for k, v in _CEMOJI_CACHE.items() if v}, False, meta,
        reserve_last)
    return image, meta


async def _collect_rich_text(msg, client, rich, reserve_last: int = 0):
    """渲染富文本消息：优先用 blocks，退回 html/markdown 富文本字段。"""
    blocks = getattr(rich, "blocks", None) or []
    if not blocks:
        fallback = _rich_fallback_rich(rich)
        if fallback is None:
            return None, None
        return await _collect_rich_text(msg, client, fallback, reserve_last)

    needed = []
    for block in blocks:
        needed.extend(_block_custom_emoji_ids(block))
    if needed:
        await _load_custom_emoji(client, needed)

    meta = {}
    image, meta = await asyncio.to_thread(
        _render_rich_blocks, blocks, S(TEXT_SIZE), S(MAX_TEXT_W),
        {k: v for k, v in _CEMOJI_CACHE.items() if v}, TEXT_COLOR, meta,
        reserve_last)
    if image is None:
        return None, None
    return image, meta


def _rich_fallback_rich(rich):
    """InputRichMessageHTML/Markdown 之类只有源文本时，构造一个段落块。"""
    for attr in ("html", "markdown", "text"):
        value = getattr(rich, attr, None)
        if value:
            return [TextPlain(text=str(value))]
    return None


def _block_custom_emoji_ids(block) -> list:
    """递归收集块及其子块里引用到的自定义 emoji document_id。"""
    result = []
    text = getattr(block, "text", None)
    if text is not None:
        result.extend(_rich_custom_emoji_ids(text))
    caption = getattr(block, "caption", None)
    if caption is not None and hasattr(caption, "text"):
        result.extend(_rich_custom_emoji_ids(caption))
    title = getattr(block, "title", None)
    if title is not None and hasattr(title, "text"):
        result.extend(_rich_custom_emoji_ids(title))
    author = getattr(block, "author", None)
    if author is not None and hasattr(author, "text"):
        result.extend(_rich_custom_emoji_ids(author))
    for item in (getattr(block, "items", None) or []):
        item_text = getattr(item, "text", None)
        if item_text is not None:
            result.extend(_rich_custom_emoji_ids(item_text))
        for sub in (getattr(item, "blocks", None) or []):
            result.extend(_block_custom_emoji_ids(sub))
    for row in (getattr(block, "rows", None) or []):
        for cell in (getattr(row, "cells", None) or []):
            cell_text = getattr(cell, "text", None)
            if cell_text is not None:
                result.extend(_rich_custom_emoji_ids(cell_text))
    for sub in (getattr(block, "blocks", None) or []):
        result.extend(_block_custom_emoji_ids(sub))
    cover = getattr(block, "cover", None)
    if cover is not None:
        result.extend(_block_custom_emoji_ids(cover))
    return result


def _document_name(document) -> str:
    """从 Document 的 attributes 里取文件名/标题。"""
    for attr in getattr(document, "attributes", []) or []:
        kind = type(attr).__name__
        if kind == "DocumentAttributeFilename":
            name = getattr(attr, "file_name", None)
            if name:
                return name
    for attr in getattr(document, "attributes", []) or []:
        if type(attr).__name__ == "DocumentAttributeAudio":
            title = getattr(attr, "title", None)
            if title:
                return title
    return ""


def _rich_preview_text(rich) -> str:
    """富文本消息的单行预览：取各块的纯文本，用空格连接并折叠换行。"""
    parts = []
    for block in (getattr(rich, "blocks", None) or []):
        name = type(block).__name__
        text = getattr(block, "text", None)
        if text is not None:
            value = _rich_plain(text)
            if value:
                parts.append(value)
            continue
        title = getattr(block, "title", None)
        if title is not None:
            value = _rich_plain(title)
            if value:
                parts.append(value)
            continue
        items = getattr(block, "items", None) or []
        for item in items:
            item_text = getattr(item, "text", None)
            if item_text is not None:
                value = _rich_plain(item_text)
                if value:
                    parts.append(value)
        if name == "PageBlockMath":
            source = getattr(block, "source", "") or ""
            if source:
                parts.append(source)
        elif name in _RICH_MEDIA_LABEL:
            parts.append(_RICH_MEDIA_LABEL[name])
    preview = " ".join(p.strip() for p in parts if p.strip())
    return re.sub(r"\s+", " ", preview).strip()


def _reply_preview_text(replied) -> str:
    """被回复消息的预览文本，尽量贴近 Telegram 的显示方式。"""
    text = replied.message or ""
    if text:
        return text

    rich = _message_rich(replied)
    if rich is not None:
        preview = _rich_preview_text(rich)
        if preview:
            return preview

    if replied.sticker:
        for attr in getattr(replied.sticker, "attributes", []) or []:
            if type(attr).__name__ == "DocumentAttributeSticker":
                alt = getattr(attr, "alt", "") or ""
                if alt:
                    return f"{alt} 贴纸"
                break
        return "[贴纸]"
    if replied.photo:
        return "[图片]"
    if replied.video_note:
        return "[视频消息]"
    if replied.video or replied.gif:
        return "[视频]"
    if replied.voice:
        return "[语音]"
    if replied.audio:
        title = ""
        for attr in getattr(replied.audio, "attributes", []) or []:
            if type(attr).__name__ == "DocumentAttributeAudio":
                title = getattr(attr, "title", "") or ""
                break
        return title or "[音频]"
    if replied.document:
        return _document_name(replied.document) or "[文件]"
    if replied.contact:
        first = getattr(replied.contact, "first_name", "") or ""
        last = getattr(replied.contact, "last_name", "") or ""
        return (first + " " + last).strip() or "[联系人]"
    if replied.geo:
        return "[位置]"
    if getattr(replied, "poll", None):
        return getattr(replied.poll, "question", "") or "[投票]"
    return "[消息]"


def _topic_id(message: Message) -> int | None:
    """返回消息所在话题 ID；普通群或 General 话题返回 None。"""
    reply = getattr(message, "reply_to", None)
    if reply is not None and getattr(reply, "forum_topic", False):
        topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
            reply, "reply_to_msg_id", None
        )
        return topic_id if topic_id and topic_id != 1 else None
    return None


def _is_real_reply(message: Message) -> bool:
    """话题群里普通发言也会带 reply_to_msg_id（指向话题根），不能当成回复。"""
    reply = getattr(message, "reply_to", None)
    if reply is None or not getattr(reply, "reply_to_msg_id", None):
        return False
    if getattr(reply, "forum_topic", False) and getattr(
        reply, "reply_to_top_id", None
    ) is None:
        return False
    return True


async def _is_forum(message: Message) -> bool:
    """当前聊天是否为话题群。"""
    chat = getattr(message, "chat", None)
    if chat is None:
        try:
            chat = await message.get_chat()
        except Exception:
            return False
    return bool(getattr(chat, "forum", False))


async def _collect_reply(msg, client):
    if not _is_real_reply(msg):
        return None, None, NAME_COLORS[0]
    try:
        replied = await msg.get_reply_message()
    except Exception:
        replied = None
    if replied is None:
        return None, None, NAME_COLORS[0]

    entity = None
    with contextlib.suppress(Exception):
        entity = await replied.get_sender()
    name = _display_name(entity, replied)
    color = NAME_COLORS[_peer_index(getattr(replied, "sender_id", 0) or 0,
                                    len(NAME_COLORS))]

    text = _reply_preview_text(replied)
    if not text:
        return None, None, color

    image = await asyncio.to_thread(
        _render_text, text, replied.entities, S(SMALL_SIZE), S(MAX_TEXT_W - 20),
        TEXT_COLOR, {k: v for k, v in _CEMOJI_CACHE.items() if v})
    name_image = await asyncio.to_thread(
        _render_text, name, None, S(SMALL_SIZE - 2), S(MAX_TEXT_W - 20),
        color, {}, True)
    return name_image, image, color


async def _build_message(msg, client, head: bool = True,
                         reserve: int = 0) -> Optional[QuoteMessage]:
    if getattr(msg, "action", None) is not None:
        return None

    data = QuoteMessage()
    data.sender_id = getattr(msg, "sender_id", None)

    entity = None
    if head:
        with contextlib.suppress(Exception):
            entity = await msg.get_sender()
        if entity is None and data.sender_id is not None:
            with contextlib.suppress(Exception):
                entity = await client.get_entity(data.sender_id)

        data.name = _display_name(entity, msg)
        data.name_color = NAME_COLORS[_peer_index(data.sender_id or 0,
                                                  len(NAME_COLORS))]
        data.emoji_status = _emoji_status_id(entity)
        data.avatar = await _get_avatar(client, entity, data.sender_id, data.name)

    data.time_text = _format_time(getattr(msg, "date", None))

    media_needed = any([msg.photo, msg.sticker, msg.video, msg.gif, msg.video_note,
                        msg.voice, msg.audio, msg.document, msg.contact, msg.geo,
                        getattr(msg, "poll", None)])
    if media_needed:
        with contextlib.suppress(Exception):
            media_image, is_sticker, is_row, is_voice = await _render_media(
                msg, data.name_color)
            if media_image is not None:
                data.blocks.append({"kind": "media", "image": media_image,
                                    "sticker": is_sticker, "row": is_row,
                                    "voice": is_voice})

    text_image, text_meta = await _collect_text(msg, client, reserve)
    if text_image is not None:
        data.blocks.append({"kind": "text", "image": text_image,
                            "meta": text_meta})

    if head:
        reply_name, reply_text, reply_color = await _collect_reply(msg, client)
        if reply_text is not None and reply_name is not None:
            data.reply_color = reply_color or data.reply_color
            data.blocks.insert(0, {"kind": "reply", "name": reply_name,
                                   "text": reply_text})

    if not data.blocks:
        if msg.sticker:
            image, meta = await asyncio.to_thread(
                _render_text_meta, "[贴纸]", None, S(TEXT_SIZE),
                S(MAX_TEXT_W), TEXT_COLOR, None, False, reserve)
        else:
            image, meta = await asyncio.to_thread(
                _render_text_meta, "[不支持的消息]", None, S(TEXT_SIZE),
                S(MAX_TEXT_W), TEXT_COLOR, None, False, reserve)
        data.blocks.append({"kind": "text", "image": image, "meta": meta})

    return data


def _merge_group(datas: list) -> QuoteMessage:
    """把同一相册（媒体组）的多条消息合成一个气泡，块按顺序拼接。"""
    base = datas[0]
    if len(datas) == 1:
        blocks = list(base.blocks)
    else:
        blocks = []
        for data in datas:
            blocks.extend(data.blocks)
    base.blocks = blocks
    base.media_only = (
        len(blocks) == 1 and blocks[0]["kind"] == "media"
        and not blocks[0].get("row"))
    return base


async def _expand_group(client, chat_id, msg) -> list:
    """取同一条相册（媒体组）的全部消息，按 id 升序；非相册返回原消息。"""
    grouped_id = getattr(msg, "grouped_id", None)
    if grouped_id is None:
        return [msg]
    ids = [msg.id + delta for delta in range(-9, 11)]
    found = []
    with contextlib.suppress(Exception):
        found = await client.get_messages(chat_id, ids=ids) or []
    group = [m for m in found
             if m is not None and getattr(m, "grouped_id", None) == grouped_id]
    if not group:
        return [msg]
    group.sort(key=lambda m: m.id)
    return group


# =============================================================================
#   组合渲染
# =============================================================================

def _round_corners(image: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", (image.width * 2, image.height * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, image.width * 2 - 1, image.height * 2 - 1),
        radius=radius * 2, fill=255)
    mask = mask.resize(image.size, Image.LANCZOS)
    result = image.copy()
    alpha = result.getchannel("A")
    result.putalpha(ImageChops.multiply(alpha, mask))
    return result


def _mask_media_bubble(image: Image.Image, corners: dict, tail: int = 0):
    """把媒体裁成气泡形状：四角各自半径 + 左下小尾巴。

    纯媒体气泡的图片本身就是气泡，因此圆角和尾巴都要体现在图片轮廓上，
    这样连续消息的相邻圆角才会收窄、末条才有指向头像的尾巴。
    """
    w, h = image.size  # 已是设备像素
    tail_px = max(0, int(tail))
    aa = 2  # 遮罩超采样，保证边缘平滑

    W = (w + tail_px) * aa
    H = h * aa
    left = tail_px * aa
    scaled = {k: max(0, int(v)) * aa for k, v in corners.items()}

    mask = Image.new("L", (W, H), 0)
    points = _bubble_points(left, 0, w * aa, H, scaled, tail=left)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    mask = mask.resize((w + tail_px, h), Image.LANCZOS)

    out = Image.new("RGBA", (w + tail_px, h), (0, 0, 0, 0))
    out.alpha_composite(image, (tail_px, 0))
    out.putalpha(ImageChops.multiply(out.getchannel("A"), mask))
    return out


def _composite_shape(canvas: Image.Image, box, radius: int, fill, width: int = 0):
    """在半透明/不透明画布上绘制半透明色块。

    ImageDraw 直接把带 alpha 的颜色写入像素会覆盖原有 alpha（在白气泡上
    会戳出透明洞），因此这里单独画到透明图层再 alpha_composite。
    """
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill,
                                            width=width)
    canvas.alpha_composite(layer)


def _measure_blocks(data: QuoteMessage, name_image):
    """气泡内容顺序与 Telegram 一致：昵称 → 回复 → 各内容块（相册可多条媒体/文字）。

    纯媒体消息不显示昵称。
    """
    measured = []
    if data.show_name and name_image is not None and not data.media_only:
        measured.append(("name", name_image, name_image.width, name_image.height))
    for block in data.blocks:
        kind = block["kind"]
        if kind == "reply":
            name_img, text_img = block["name"], block["text"]
            width = max(name_img.width, text_img.width)
            height = name_img.height + text_img.height + S(4)
            measured.append(("reply", (name_img, text_img), width, height))
        elif kind == "media":
            image = block["image"]
            measured.append(("media", block, image.width, image.height))
        elif kind == "text":
            image = block["image"]
            measured.append(("text", image, image.width, image.height))
    return measured


def _compose(items: list, avatars: dict) -> Image.Image:
    """items: [(data, name_image)]，已按对话顺序排列。"""
    prepared = []
    for data, name_image in items:
        measured = _measure_blocks(data, name_image)
        content_w = max([m[2] for m in measured] or [S(30)])
        # 纯媒体气泡没有内边距，图片即是气泡
        pad_l = 0 if data.media_only else S(PAD_L)
        pad_r = 0 if data.media_only else S(PAD_R)
        pad_t = 0 if data.media_only else S(PAD_T)
        pad_b = 0 if data.media_only else S(PAD_B)
        # 各块之间间距：昵称与正文之间用紧凑的 NAME_GAP，其它块用 ELEM_GAP
        gaps = []
        for i in range(len(measured) - 1):
            if measured[i][0] == "name":
                gaps.append(S(NAME_GAP))
            else:
                gaps.append(S(ELEM_GAP))
        total_h = sum(m[3] for m in measured) + (
            0 if data.media_only else sum(gaps))
        prepared.append([data, measured, content_w + pad_l + pad_r, total_h,
                         pad_l, pad_t, pad_r, pad_b, gaps])

    bubble_x = S(AVATAR) + S(AVATAR_GAP) + S(MARGIN)
    total_w = bubble_x + max([p[2] for p in prepared] or [S(30)]) + S(MARGIN) + S(4)
    total_h = S(MARGIN)
    for index, item in enumerate(prepared):
        data = item[0]
        content_h = item[3]
        pad_t, pad_b = item[5], item[7]
        total_h += content_h + pad_t + pad_b
        if index < len(prepared) - 1:
            same = prepared[index + 1][0].sender_id == data.sender_id
            total_h += S(GROUP_GAP if same else MSG_GAP)
    total_h += S(MARGIN) + S(4)

    canvas = Image.new("RGBA", (int(total_w), int(total_h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    y = S(MARGIN)
    for index, item in enumerate(prepared):
        data, measured, bubble_w, content_h = item[0], item[1], item[2], item[3]
        pad_l, pad_t, pad_r, pad_b = item[4], item[5], item[6], item[7]
        gaps = item[8]
        bubble_h = content_h + pad_t + pad_b
        prev_same = index > 0 and prepared[index - 1][0].sender_id == data.sender_id
        next_same = (index < len(prepared) - 1 and
                     prepared[index + 1][0].sender_id == data.sender_id)
        is_last_of_group = not next_same
        radius = S(BUBBLE_RADIUS)
        small = S(7)

        # 同一发送者的连续气泡：朝向相邻气泡的圆角收窄，像 Telegram 那样连成一体
        corners = {
            "tl": small if prev_same else radius,
            "tr": radius,
            "br": radius,
            "bl": small if next_same else radius,
        }

        if data.media_only:
            # 纯媒体：媒体本身即气泡。
            # 贴纸保持原形状（TG 不为贴纸加圆角）；图片/视频等按气泡轮廓裁切，
            # 末条带指向头像的尾巴。
            block = measured[0][1] if measured else None
            media = block["image"] if block else None
            if media is not None:
                if block.get("sticker"):
                    shaped = media
                    shaped_x = bubble_x
                else:
                    tail = S(BUBBLE_TAIL) if is_last_of_group else 0
                    shaped = _mask_media_bubble(media, corners, tail)
                    shaped_x = bubble_x - tail
                canvas.alpha_composite(shaped, (int(shaped_x), int(y)))
        else:
            # 末条气泡带指向头像的曲面小尾巴，整体作为一条路径绘制
            tail = S(BUBBLE_TAIL) if is_last_of_group else 0
            _draw_bubble(draw, bubble_x, y, bubble_w, bubble_h, corners, tail)

            # 内容
            cursor_y = y + pad_t
            for i, (kind, value, width, height) in enumerate(measured):
                x = bubble_x + pad_l
                if kind == "reply":
                    name_image, text_image = value
                    block_w = width + S(16)
                    block_h = height + S(6)
                    _composite_shape(
                        canvas, (x, cursor_y, x + block_w, cursor_y + block_h),
                        S(7), _hex_to_rgb(data.reply_color) + (36,))
                    draw.rounded_rectangle(
                        (x + S(4), cursor_y + S(3), x + S(7), cursor_y + block_h - S(3)),
                        radius=S(2), fill=_hex_to_rgb(data.reply_color) + (255,))
                    canvas.alpha_composite(name_image, (int(x + S(12)), int(cursor_y + S(3))))
                    canvas.alpha_composite(
                        text_image, (int(x + S(12)), int(cursor_y + S(3) + name_image.height + S(2))))
                elif kind == "media":
                    image = value["image"]
                    if not value.get("sticker") and not value.get("row"):
                        image = _round_corners(image, S(12))
                    canvas.alpha_composite(image, (int(x), int(cursor_y)))
                else:
                    canvas.alpha_composite(value, (int(x), int(cursor_y)))
                gap = gaps[i] if i < len(gaps) else 0
                cursor_y += height + gap

        # 没有并进内容块的时间贴在图片或气泡内的右下角。
        if data.time_pending and data.time_text:
            pill = _render_time_pill(data.time_text)
            inset = S(6)
            canvas.alpha_composite(
                pill, (bubble_x + bubble_w - inset - pill.width,
                       y + bubble_h - inset - pill.height))

        # 头像（组内最后一条显示）
        if is_last_of_group:
            avatar = avatars.get(id(data))
            if avatar is not None:
                avatar_y = y + bubble_h - S(AVATAR)
                canvas.alpha_composite(avatar, (int(S(MARGIN)), int(avatar_y)))

        if index < len(prepared) - 1:
            same = prepared[index + 1][0].sender_id == data.sender_id
            y += bubble_h + S(GROUP_GAP if same else MSG_GAP)

    return canvas


def _bubble_points(x, y, w, h, corners, tail=0):
    """Telegram 气泡轮廓：四角可分别指定圆角，左下可换成曲面小尾巴。"""
    tl, tr, br, bl = corners["tl"], corners["tr"], corners["br"], corners["bl"]
    half = min(w / 2, h / 2)
    tl, tr, br, bl = (min(tl, half), min(tr, half), min(br, half), min(bl, half))
    pts = []

    def steps_for(radius):
        # 每段弧不超过约 2px，圆角再大也不会出现折线感
        return max(6, int(radius / 2) + 6)

    def arc(cx, cy, r, a0, a1):
        if r <= 0:
            pts.append((cx, cy))
            return
        steps = steps_for(r)
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))

    pts.append((x + tl, y))
    pts.append((x + w - tr, y))
    arc(x + w - tr, y + tr, tr, -math.pi / 2, 0)
    arc(x + w - br, y + h - br, br, 0, math.pi / 2)
    if tail > 0:
        # 底边向左伸出一段，再用贝塞尔曲线平滑收回左边缘，形成 Telegram 的尖角
        pts.append((x - tail, y + h))
        p0 = (x - tail, y + h)
        p1 = (x - tail * 0.4, y + h)
        p2 = (x, y + h - bl * 0.3)
        p3 = (x, y + h - bl)
        steps = steps_for(max(tail, bl))
        for i in range(1, steps + 1):
            t = i / steps
            mt = 1 - t
            bx = (mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0]
                  + 3 * mt * t * t * p2[0] + t ** 3 * p3[0])
            by = (mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1]
                  + 3 * mt * t * t * p2[1] + t ** 3 * p3[1])
            pts.append((bx, by))
    else:
        arc(x + bl, y + h - bl, bl, math.pi / 2, math.pi)
    pts.append((x, y + tl))
    arc(x + tl, y + tl, tl, math.pi, 1.5 * math.pi)
    return pts


def _draw_bubble(draw, x, y, w, h, corners, tail=0):
    points = _bubble_points(x, y, w, h, corners, tail)
    draw.polygon(points, fill=BUBBLE_BG)
    draw.line(points + [points[0]], fill=BUBBLE_BORDER, width=S(1), joint="curve")


def _render_name(data: QuoteMessage):
    size = S(NAME_SIZE)
    name_image = None
    if data.name:
        # 昵称用常规字重（Telegram 昵称并非粗体）；数学粗体等兼容字符由
        # _font_and_text 的 NFKC 归一化适配，而不是靠强制加粗
        name = _ellipsize(data.name, "regular", size, S(MAX_TEXT_W - 10))
        name_image = _render_text(name, None, size, S(MAX_TEXT_W * 2),
                                  data.name_color, {})
        # 裁掉行框在字形上下的空白，否则昵称与正文之间会多出一大段空隙
        name_image = _crop_alpha(name_image, S(2))

    status_id = data.emoji_status
    status_image = _CEMOJI_CACHE.get(status_id) if status_id else None
    emoji_size = int(size * 1.15)
    if status_image is not None:
        status_image = status_image.resize((emoji_size, emoji_size), Image.LANCZOS)

    name_w = name_image.width if name_image is not None else 0
    name_h = name_image.height if name_image is not None else size
    total_w = name_w + (emoji_size + S(4) if status_image is not None else 0)
    height = max(name_h, emoji_size)

    image = Image.new("RGBA", (max(1, total_w) + S(2), height + S(2)), (0, 0, 0, 0))
    if name_image is not None:
        image.alpha_composite(name_image, (0, 0))
    if status_image is not None:
        image.alpha_composite(status_image,
                              (int(name_w) + S(4), (height - emoji_size) // 2))
    return _crop_alpha(image, S(1))


def _crop_alpha(image: Image.Image, margin: int = 0) -> Image.Image:
    """裁掉图像四周透明的空白（保留 margin 的余量）。"""
    bounds = image.getchannel("A").getbbox()
    if not bounds:
        return image
    left = max(0, bounds[0] - margin)
    top = max(0, bounds[1] - margin)
    right = min(image.width, bounds[2] + margin)
    bottom = min(image.height, bounds[3] + margin)
    if (left, top, right, bottom) == (0, 0, image.width, image.height):
        return image
    return image.crop((left, top, right, bottom))


# =============================================================================
#   贴纸输出
# =============================================================================

def _to_sticker(canvas: Image.Image) -> io.BytesIO:
    width, height = canvas.size
    if width >= height:
        new_w = 512
        new_h = max(1, min(512, int(round(height * 512 / width))))
    else:
        new_h = 512
        new_w = max(1, min(512, int(round(width * 512 / height))))
    canvas = canvas.resize((new_w, new_h), Image.LANCZOS)

    buffer = io.BytesIO()
    buffer.name = "quote.webp"
    canvas.save(buffer, "WEBP", quality=92, method=6)
    size = buffer.tell()
    if size > 512 * 1024:
        buffer = io.BytesIO()
        buffer.name = "quote.webp"
        canvas.save(buffer, "WEBP", quality=78, method=6)
    buffer.seek(0)
    return buffer


async def _fetch_units(client, chat_id, reply, count, exclude_id=None,
                       topic_id=None, general_only=False):
    """把被回复消息及其后若干条整理成渲染单元，相册（媒体组）合并为一个单元。"""
    reply_group = await _expand_group(client, chat_id, reply)
    units = [reply_group]
    seen = {m.id for m in reply_group}
    if count <= 1:
        return units

    kwargs = {
        "offset_id": reply.id,
        "reverse": True,
        "limit": count * 8 + 24,
    }
    if topic_id:
        kwargs["reply_to"] = topic_id
    elif general_only:
        # General 没有 thread id 可用，只能多取一些再本地过滤
        kwargs["limit"] = count * 32 + 100

    try:
        async for msg in client.iter_messages(chat_id, **kwargs):
            if general_only and _topic_id(msg) is not None:
                continue
            if len(units) >= count:
                break
            if msg.id in seen or getattr(msg, "action", None) is not None:
                continue
            if exclude_id is not None and msg.id == exclude_id:
                continue
            group = await _expand_group(client, chat_id, msg)
            group = [m for m in group
                     if m.id not in seen
                     and not (exclude_id is not None and m.id == exclude_id)
                     and getattr(m, "action", None) is None]
            if not group:
                continue
            seen.update(m.id for m in group)
            units.append(group)
    except Exception as e:
        logs.warning(f"quote: 获取后续消息失败：{e}")
    return units


@listener(
    is_plugin=True,
    outgoing=True,
    command="q",
    description=(
        "把当前对话里的消息生成引用贴纸。\n\n"
        f"`{_HELP_PREFIX}{alias_command('q')} [数量]`：回复第一条消息后发送；默认取 1 条，最多 50 条"
    ),
    parameters="[数量]",
)
async def quote(message: Message):
    raw = " ".join(message.parameter).strip() if message.parameter else ""
    count = 1
    if raw:
        match = re.search(r"\d+", raw)
        if match:
            count = max(1, min(50, int(match.group())))
    if count < 1:
        count = 1

    try:
        reply = await message.get_reply_message() if _is_real_reply(message) else None
    except Exception:
        reply = None
    if reply is None:
        return await message.edit(
            f"❌ 请回复要制作成贴纸的第一条消息。\n用法：<code>-{html.escape(alias_command('q'))} [数量]</code>",
            parse_mode="html",
        )

    await message.edit("⏳ 正在生成对话贴纸…")
    client = message.client
    chat_id = message.chat_id
    topic_id = _topic_id(message)
    general_only = await _is_forum(message) and topic_id is None

    try:
        units = await _fetch_units(client, chat_id, reply, count,
                                   exclude_id=message.id, topic_id=topic_id,
                                   general_only=general_only)
        all_messages = [msg for unit in units for msg in unit]

        # 先按消息条数选好超采样倍数，保证小图不会因放大到 512 而模糊。
        # 富文本消息没有 message 文本，用块的纯文本估算长度。
        longest = 0
        for msg in all_messages:
            if _message_rich(msg) is not None:
                preview = _rich_preview_text(_message_rich(msg))
                longest = max(longest, len(preview) * TEXT_SIZE)
            else:
                longest = max(longest, len(msg.message or "") * TEXT_SIZE)
        _set_supersample(len(all_messages), longest)

        collected = []
        for unit in units:
            # 时间宽度：只给单元最后一条的正文末行留位
            reserve = 0
            head_time = _format_time(getattr(unit[0], "date", None))
            if head_time:
                reserve = _time_font(head_time)[2] + S(8)
            datas = []
            last_index = len(unit) - 1
            for index, msg in enumerate(unit):
                item = await _build_message(
                    msg, client, head=not datas,
                    reserve=reserve if index == last_index else 0)
                if item is not None:
                    datas.append(item)
            if not datas:
                continue
            merged = _merge_group(datas)
            _apply_time(merged)
            collected.append(merged)
        if not collected:
            return await message.edit("❌ 没有可渲染的消息。")

        for index, item in enumerate(collected):
            item.show_name = index == 0 or collected[index - 1].sender_id != item.sender_id
            item.show_avatar = index == len(collected) - 1 or \
                collected[index + 1].sender_id != item.sender_id

        # 预取大会员 status 的自定义 emoji
        status_ids = [i.emoji_status for i in collected if i.emoji_status]
        if status_ids:
            await _load_custom_emoji(client, status_ids)

        pairs = []
        avatars = {}
        for item in collected:
            name_image = await asyncio.to_thread(_render_name, item)
            pairs.append((item, name_image))
            if item.show_avatar:
                avatars[id(item)] = item.avatar

        canvas = await asyncio.to_thread(_compose, pairs, avatars)
        sticker = await asyncio.to_thread(_to_sticker, canvas)

        await client.send_file(
            chat_id,
            file=sticker,
            attributes=[tl_types.DocumentAttributeSticker(
                alt="💬", stickerset=tl_types.InputStickerSetEmpty())],
            reply_to=topic_id or reply.id,
            force_document=False,
        )
        await message.delete()
    except Exception as e:
        logs.error(f"quote: 生成失败 {type(e).__name__}: {e}")
        with contextlib.suppress(Exception):
            await message.edit(f"❌ 生成失败：`{html.escape(repr(e))}`")
