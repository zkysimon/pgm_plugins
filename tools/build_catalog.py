"""Build or verify the PagerMaid-Modify source without importing any plugin."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAINTAINER = "zkysimon"

# PagerMaid compares versions as floats. Increment only the changed plugin's
# version deliberately; for example, 1.01 -> 1.02, not 1.9 -> 1.10.
PLUGINS = {
    "aban": (1.04, "admin", "跨群封禁、解封与禁言管理"),
    "addy": (1.0, "utility", "管理 addy.io 邮箱别名"),
    "antisticker": (1.01, "chat", "按规则处理贴纸回复"),
    "atadmin": (1.02, "admin", "在群里一键提醒管理员"),
    "auto_del_cmd_execute": (1.0, "chat", "自动删除自己发出的斜杠消息"),
    "autocaption": (1.0, "media", "为转发媒体补充说明"),
    "bin": (1.02, "utility", "查询银行卡 BIN 的公开发行信息"),
    "dc": (1.0, "utility", "查询 Telegram 头像所在的数据中心"),
    "dd": (1.05, "chat", "删除指定区间内自己发送的消息"),
    "ddg": (1.03, "utility", "DuckDuckGo 邮箱别名工具"),
    "dme": (1.05, "chat", "快速删除自己发送的消息"),
    "emoji_kitchen": (1.03, "media", "将两个 Emoji 融合成贴纸"),
    "fy": (1.05, "chat", "基于 OpenAI 兼容接口的自动翻译"),
    "getdel": (1.04, "admin", "统计群内已注销账号"),
    "grptime": (1.02, "admin", "查询群成员的入群时间"),
    "info": (1.02, "utility", "查询 Telegram 群组或用户信息"),
    "lottery": (1.03, "chat", "发起群内抽奖"),
    "mitts": (1.04, "media", "小米 MiMo 文本转语音"),
    "msginfo": (1.02, "utility", "查看消息字段用于调试"),
    "mtts": (1.05, "media", "微软 Edge 文本转语音"),
    "music": (1.06, "media", "音乐搜索工具"),
    "newspaper": (1.08, "media", "生成群聊复古报纸"),
    "note": (1.03, "utility", "保存、删除和读取笔记"),
    "pgmdb": (1.06, "utility", "查看并管理 PagerMaid SQLite 键值"),
    "pgm_openai": (1.05, "utility", "OpenAI 兼容对话与生图"),
    "pmcaptcha": (1.05, "admin", "私聊入群验证管理"),
    "qr": (1.04, "utility", "生成或解码二维码"),
    "quote": (1.04, "media", "把对话渲染成贴纸"),
    "rate": (1.03, "utility", "查询汇率"),
    "relay": (1.0, "utility", "管理 Firefox Relay 邮箱别名"),
    "send_cron": (1.0, "chat", "按 Cron 计划定时发送消息"),
    "speedtest": (1.06, "utility", "使用 Speedtest CLI 测速"),
    "sticker": (1.04, "media", "贴纸包与贴纸转换工具"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅检查，不写入文件")
    args = parser.parse_args()
    entries = []
    for name, (version, section, description) in sorted(PLUGINS.items()):
        source = ROOT / name / "main.py"
        filename = source.relative_to(ROOT).as_posix()
        if not source.is_file():
            raise SystemExit(f"缺少插件源码: {filename}")
        content = source.read_bytes()
        compile(content.decode("utf-8"), filename, "exec")
        entries.append({
            "name": name,
            "version": version,
            "section": section,
            "maintainer": MAINTAINER,
            "size": f"{len(content) / 1000} kb",
            "supported": True,
            "des": description,
            # RustMaid treats des-short as an alias of des_short and rejects
            # an entry containing both. Historical Modify/Pyro use des_short.
            "des_short": description,
        })

    catalog = ROOT / "list.json"
    content = (json.dumps({"list": entries}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if args.check:
        if not catalog.is_file() or catalog.read_bytes() != content:
            raise SystemExit("插件源缺文件或未更新: list.json")
    else:
        catalog.write_bytes(content)
    print(f"插件源: {len(entries)} 项，{'检查通过' if args.check else '已生成'}")


if __name__ == "__main__":
    main()
