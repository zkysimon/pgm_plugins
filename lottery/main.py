# -*- coding: utf-8 -*-
import asyncio
import contextlib
import secrets
import json
import html

from pagermaid.enums import Message
from pagermaid.services import bot, sqlite
from pagermaid.utils import alias_command, logs
from pagermaid.listener import listener

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


# --- 数据库辅助函数 ---

_chat_locks = {}


def _topic_id(message: Message) -> int | None:
    """返回消息所在话题 ID；普通群或 General 话题返回 None。"""
    reply = getattr(message, "reply_to", None)
    if reply is not None and getattr(reply, "forum_topic", False):
        topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
            reply, "reply_to_msg_id", None
        )
        return topic_id if topic_id and topic_id != 1 else None
    return None


def get_chat_lock(chat_id: int, topic_id: int | None = None) -> asyncio.Lock:
    """获取群组/话题级锁，避免并发参与/开奖导致状态错乱"""
    key = (chat_id, topic_id or 0)
    if key not in _chat_locks:
        _chat_locks[key] = asyncio.Lock()
    return _chat_locks[key]


def get_lottery_key(chat_id: int, field: str, topic_id: int | None = None) -> str:
    # 非话题群和 General 继续沿用旧 key，老数据不受影响
    scope = f"{chat_id}.{topic_id}" if topic_id else str(chat_id)
    return f"lottery.{scope}.{field}"


# 群消息 hook 很热：先用内存集合过滤，避免每条消息都读 6 个 sqlite key。
# 重启后每个群/话题第一次收到消息时会回查一次数据库。
_checked_chats: set[tuple[int, int]] = set()
_active_chats: set[tuple[int, int]] = set()


def _scope_key(chat_id: int, topic_id: int | None = None) -> tuple[int, int]:
    return chat_id, topic_id or 0


def is_lottery_active(chat_id: int, topic_id: int | None = None) -> bool:
    key = _scope_key(chat_id, topic_id)
    if key not in _checked_chats:
        _checked_chats.add(key)
        if sqlite.get(get_lottery_key(chat_id, "start", topic_id), False):
            _active_chats.add(key)
    return key in _active_chats


def mark_lottery_active(chat_id: int, topic_id: int | None = None) -> None:
    key = _scope_key(chat_id, topic_id)
    _checked_chats.add(key)
    _active_chats.add(key)


def mark_lottery_inactive(chat_id: int, topic_id: int | None = None) -> None:
    _active_chats.discard(_scope_key(chat_id, topic_id))


def get_state(chat_id: int, topic_id: int | None = None):
    """从数据库获取抽奖状态"""
    return {
        "start": sqlite.get(get_lottery_key(chat_id, "start", topic_id), False),
        "chat_id": chat_id,
        "topic_id": topic_id,
        "num": sqlite.get(get_lottery_key(chat_id, "num", topic_id), 0),
        "win": sqlite.get(get_lottery_key(chat_id, "win", topic_id), 0),
        "title": sqlite.get(get_lottery_key(chat_id, "title", topic_id), ""),
        "keyword": sqlite.get(get_lottery_key(chat_id, "keyword", topic_id), ""),
    }


def get_participants(chat_id: int, topic_id: int | None = None) -> list:
    """从数据库获取参与者列表"""
    try:
        return json.loads(
            sqlite.get(get_lottery_key(chat_id, "participants", topic_id), "[]")
        )
    except json.JSONDecodeError:
        return []


def add_participant(chat_id: int, user_id: int, topic_id: int | None = None):
    """添加参与者到数据库"""
    participants = get_participants(chat_id, topic_id)
    if user_id not in participants:
        participants.append(user_id)
        sqlite[get_lottery_key(chat_id, "participants", topic_id)] = json.dumps(
            participants
        )
    return len(participants)


def is_participant(chat_id: int, user_id: int, topic_id: int | None = None) -> bool:
    """检查用户是否已参与"""
    return user_id in get_participants(chat_id, topic_id)


def clear_lottery_data(chat_id: int, topic_id: int | None = None):
    """彻底清空所有抽奖数据"""
    keys_to_delete = [
        get_lottery_key(chat_id, "start", topic_id),
        get_lottery_key(chat_id, "participants", topic_id),
        get_lottery_key(chat_id, "num", topic_id),
        get_lottery_key(chat_id, "win", topic_id),
        get_lottery_key(chat_id, "title", topic_id),
        get_lottery_key(chat_id, "keyword", topic_id),
        get_lottery_key(chat_id, "pending_result", topic_id),
    ]
    for key in keys_to_delete:
        if key in sqlite:
            del sqlite[key]
    mark_lottery_inactive(chat_id, topic_id)


# --- 抽奖核心逻辑 ---

def get_user_display_name(user, user_id: int) -> str:
    """获取用户展示名，取不到资料时回退到用户 ID"""
    first_name = getattr(user, "first_name", None)
    last_name = getattr(user, "last_name", None)
    name = " ".join(part for part in (first_name, last_name) if part)
    if name:
        return name

    username = getattr(user, "username", None)
    if username:
        return f"@{username}"

    return f"用户 {user_id}"


async def format_user_mention(user_id: int) -> str:
    """生成带展示名的用户提及"""
    user = None
    with contextlib.suppress(Exception):
        user = await bot.get_entity(user_id)

    name = html.escape(get_user_display_name(user, user_id))
    return f'<a href="tg://user?id={user_id}">{name}</a>'


async def build_lottery_end_text(chat_id: int, topic_id: int | None = None) -> str | None:
    """计算并保存唯一一份待发送结果；调用者必须持有话题锁。"""
    key = get_lottery_key(chat_id, "pending_result", topic_id)
    if end_text := sqlite.get(key):
        return end_text
    state = get_state(chat_id, topic_id)
    if not state["start"]:
        return None

    all_users = get_participants(chat_id, topic_id)
    eligible_users = all_users[: state["num"]]

    secret_generator = secrets.SystemRandom()
    win_users = []
    win_user_num = min(state["win"], len(eligible_users))

    if eligible_users and win_user_num > 0:
        win_users = secret_generator.sample(eligible_users, win_user_num)

    if win_users:
        win_user_mentions = await asyncio.gather(*(format_user_mention(uid) for uid in win_users))
        win_users_text = '\n'.join(f'• {mention}' for mention in win_user_mentions)
        end_text = (
            f"<b>{html.escape(state['title'])}</b> 已开奖，中奖用户：\n\n"
            f"{win_users_text}\n\n"
            "请私聊发起者领奖，感谢其他用户的参与。"
        )
    else:
        end_text = f"<b>{html.escape(state['title'])}</b> 已开奖，但没有用户中奖。"

    sqlite[key] = end_text
    return end_text


async def lottery_end(
    chat_id: int, topic_id: int | None = None, *, expected_result: str | None = None
) -> bool | None:
    """发送待发结果，成功后才清理。失败保留同一组中奖者，供手动重发。"""
    async with get_chat_lock(chat_id, topic_id):
        if expected_result is not None:
            # 延迟的入场回复不能触发下一轮开奖。
            if sqlite.get(get_lottery_key(chat_id, "pending_result", topic_id)) != expected_result:
                return None
        end_text = await build_lottery_end_text(chat_id, topic_id)
        if not end_text:
            return None
        try:
            await bot.send_message(chat_id, end_text, parse_mode="html", reply_to=topic_id)
        except Exception as exc:
            logs.warning(f"lottery: 结果未确认发送（{type(exc).__name__}），已保留待发结果")
            return False
        clear_lottery_data(chat_id, topic_id)
        return True


@listener(incoming=True, outgoing=True, groups_only=True)
async def handle_lottery_join(message: Message):
    """处理用户发送关键词参与抽奖"""
    # 先做最便宜的判断，避免每条群消息都读 sqlite
    if not message.text or not message.sender_id:
        return
    topic_id = _topic_id(message)
    if not is_lottery_active(message.chat_id, topic_id):
        return

    state = get_state(message.chat_id, topic_id)
    if not state["start"] or message.text != state["keyword"]:
        return

    sender = await message.get_sender()
    if not sender or sender.bot:
        return

    end_text = None
    async with get_chat_lock(message.chat_id, topic_id):
        state = get_state(message.chat_id, topic_id)
        if not state["start"] or message.text != state["keyword"]:
            return
        if sqlite.get(get_lottery_key(message.chat_id, "pending_result", topic_id)):
            return
        if is_participant(message.chat_id, sender.id, topic_id):
            return

        current_participants_count = add_participant(
            message.chat_id, sender.id, topic_id
        )

        join_text = (
            f"感谢参与 <b>{html.escape(state['title'])}</b> 抽奖活动\n"
            f"奖品数量：<b>{state['win']}</b>\n"
            f"参与人数达到 <b>{state['num']}</b> 人，即可开奖\n"
            f"当前参与人数：<b>{current_participants_count}</b> 人"
        )

        if current_participants_count >= state["num"]:
            end_text = await build_lottery_end_text(message.chat_id, topic_id)

    try:
        await message.reply(join_text, parse_mode='html')
    except Exception:
        pass

    if end_text:
        await lottery_end(message.chat_id, topic_id, expected_result=end_text)


async def create_lottery(
    chat_id: int, topic_id: int | None, num: int, win: int, title: str, keyword: str
):
    """创建新的抽奖活动"""
    async with get_chat_lock(chat_id, topic_id):
        if get_state(chat_id, topic_id)["start"]:
            raise FileExistsError("当前话题已有正在进行的抽奖活动。")

        clear_lottery_data(chat_id, topic_id)

        sqlite[get_lottery_key(chat_id, "start", topic_id)] = True
        sqlite[get_lottery_key(chat_id, "num", topic_id)] = num
        sqlite[get_lottery_key(chat_id, "win", topic_id)] = win
        sqlite[get_lottery_key(chat_id, "title", topic_id)] = title
        sqlite[get_lottery_key(chat_id, "keyword", topic_id)] = keyword
        sqlite[get_lottery_key(chat_id, "participants", topic_id)] = "[]"
        mark_lottery_active(chat_id, topic_id)

    create_text = (
        f"抽奖活动 <b>{html.escape(title)}</b> 已经创建\n"
        f"奖品数量：<b>{win}</b>\n"
        f"参与人数达到 <b>{num}</b> 人，即可开奖\n\n"
        f"发送 <code>{html.escape(keyword)}</code> 即可参与抽奖"
    )
    await bot.send_message(
        chat_id, create_text, parse_mode='html', reply_to=topic_id
    )


@listener(
    command="lottery",
    groups_only=True,
    need_admin=True,
    parameters="<奖品数/总人数> <关键词> <标题> | 强制开奖",
    description=(
        "管理员可在当前群组或话题内发起抽奖，成员发送关键词参加。\n\n"
        f"`{_HELP_PREFIX}{alias_command('lottery')} <奖品数/总人数> <关键词> <标题>`：发起抽奖，人满开奖\n"
        f"`{_HELP_PREFIX}{alias_command('lottery')} 1/10 参加 读书会`：示例：10 人参加后抽出 1 名\n"
        f"`{_HELP_PREFIX}{alias_command('lottery')} 强制开奖`：提前开奖；若结果未成功发出，可重发已保存的结果"
    ),
)
async def lottery_command(message: Message):
    """处理抽奖控制命令"""
    args = message.parameter
    args_str = ' '.join(args)
    topic_id = _topic_id(message)

    if not args_str:
        cmd = html.escape(alias_command("lottery"))
        await message.edit(f"ℹ️ <b>群内抽奖</b>\n"
                           f"<code>-{cmd} 1/10 口令 抽奖标题</code>：发起抽奖\n"
                           f"<code>-{cmd} 强制开奖</code>：立即开奖，或重发待发送的结果", parse_mode='html')
        return

    if args_str == "强制开奖":
        sent = await lottery_end(message.chat_id, topic_id)
        if sent is None:
            return await message.edit("ℹ️ 当前没有进行中的抽奖。")
        if not sent:
            cmd = html.escape(alias_command("lottery"))
            return await message.edit(
                "⚠️ 未能确认结果已发送，中奖名单已保留。\n"
                f"确认群内没有结果后，可用 <code>-{cmd} 强制开奖</code> 重发。",
                parse_mode="html",
            )
        return await message.edit("✅ 开奖结果已发送。")

    if len(args) < 3:
        return await message.edit(
            f"❌ 缺少抽奖参数。\n用法：<code>-{html.escape(alias_command('lottery'))} "
            "&lt;奖品数/总人数&gt; &lt;关键词&gt; &lt;标题&gt;</code>",
            parse_mode="html",
        )

    num_list = args[0].split("/")
    if len(num_list) != 2:
        return await message.edit("❌ 人数格式错误，应为 `奖品数/总人数`，例如 `1/10`。")

    try:
        win = int(num_list[0])
        num = int(num_list[1])
        if win > num or win < 1 or num < 1:
            return await message.edit("❌ 奖品数或总人数无效（奖品数不能大于总人数，且都不能小于1）。")
    except ValueError:
        return await message.edit("❌ 奖品数和总人数必须是整数。")

    keyword = args[1]
    title = ' '.join(args[2:])

    try:
        await create_lottery(message.chat_id, topic_id, num, win, title, keyword)
        await message.delete()
    except FileExistsError as e:
        return await message.edit(f"❌ {e}")
    except Exception as e:
        return await message.edit(f"❌ 创建抽奖时发生未知错误: {html.escape(str(e))}", parse_mode='html')
