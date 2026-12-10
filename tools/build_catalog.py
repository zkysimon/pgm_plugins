"""Build or verify the PagerMaid-Modify source without importing any plugin."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAINTAINER = "zkysimon"

# PagerMaid compares versions as floats. Increment only the changed plugin's
# version deliberately; for example, 1.01 -> 1.02, not 1.9 -> 1.10.
PLUGINS = {
    "aban": (1.02, "admin", "跨群封禁、解封与禁言管理"),
    "antisticker": (1.01, "chat", "按规则处理贴纸回复"),
    "atadmin": (1.01, "admin", "在群里一键提醒管理员"),
    "autocaption": (1.0, "media", "为转发媒体补充说明"),
    "bin": (1.01, "utility", "查询银行卡 BIN 的公开发行信息"),
    "dd": (1.02, "chat", "删除指定区间内自己发送的消息"),
    "ddg": (1.02, "utility", "DuckDuckGo 邮箱别名工具"),
    "dme": (1.02, "chat", "快速删除自己发送的消息"),
    "emoji_kitchen": (1.02, "media", "将两个 Emoji 融合成贴纸"),
    "fy": (1.02, "chat", "基于 OpenAI 兼容接口的自动翻译"),
    "getdel": (1.02, "admin", "统计群内已注销账号"),
    "grptime": (1.01, "admin", "查询群成员的入群时间"),
    "info": (1.01, "utility", "查询 Telegram 群组或用户信息"),
    "lottery": (1.01, "chat", "发起群内抽奖"),
    "mitts": (1.02, "media", "小米 MiMo 文本转语音"),
    "msginfo": (1.01, "utility", "查看消息字段用于调试"),
    "mtts": (1.02, "media", "微软 Edge 文本转语音"),
    "music": (1.02, "media", "音乐搜索工具"),
    "newspaper": (1.03, "media", "生成群聊复古报纸"),
    "note": (1.01, "utility", "保存、删除和读取笔记"),
    "pgmdb": (1.05, "utility", "查看并管理 PagerMaid SQLite 键值"),
    "pgm_openai": (1.02, "utility", "OpenAI 兼容对话与生图"),
    "pmcaptcha": (1.02, "admin", "私聊入群验证管理"),
    "qr": (1.02, "utility", "生成或解码二维码"),
    "quote": (1.02, "media", "把对话渲染成贴纸"),
    "rate": (1.02, "utility", "查询汇率"),
    "speedtest_cn": (1.02, "utility", "使用 Speedtest CLI 测速"),
    "sticker": (1.02, "media", "贴纸包与贴纸转换工具"),
    "yum": (1.02, "utility", "频道插件管理器"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅检查，不写入文件")
    args = parser.parse_args()
    output = {}
    entries = []
    for name, (version, section, description) in sorted(PLUGINS.items()):
        filename = f"{name}.py"
        content = (ROOT / filename).read_bytes()
        compile(content.decode("utf-8"), filename, "exec")
        output[ROOT / name / "main.py"] = content
        entries.append({
            "name": name,
            "version": version,
            "section": section,
            "maintainer": MAINTAINER,
            "size": f"{len(content)} B",
            "supported": True,
            "des": description,
            "des-short": description,
            "des_short": description,
        })

    output[ROOT / "list.json"] = (
        json.dumps({"list": entries}, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    if args.check:
        stale = [str(p.relative_to(ROOT)) for p, data in output.items()
                 if not p.is_file() or p.read_bytes() != data]
        if stale:
            raise SystemExit("插件源缺文件或未更新: " + ", ".join(stale))
    else:
        for path, data in output.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    print(f"插件源: {len(entries)} 项，{'检查通过' if args.check else '已生成'}")


if __name__ == "__main__":
    main()
