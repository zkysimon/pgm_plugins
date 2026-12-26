# -*- coding: utf-8 -*-
import contextlib
import html
from datetime import datetime
from typing import Optional, List

from pagermaid.services import scheduler, sqlite, bot
from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command


_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


class SendTask:
    """代表一个独立的定时发送任务"""
    task_id: Optional[int]
    chat_id: int
    msg: str
    cron: str
    pause: bool

    def __init__(self, task_id: int, chat_id: int = 0, msg: str = "", cron: str = "", pause: bool = False):
        self.task_id = task_id
        self.chat_id = chat_id
        self.msg = msg
        self.cron = cron
        self.pause = pause

    def export(self):
        return {"task_id": self.task_id, "chat_id": self.chat_id, "msg": self.msg, "cron": self.cron,
                "pause": self.pause}

    def get_job(self):
        return scheduler.get_job(f"send_cron|{self.chat_id}|{self.task_id}")

    def remove_job(self):
        if self.get_job():
            scheduler.remove_job(f"send_cron|{self.chat_id}|{self.task_id}")

    def export_str(self, show_all: bool = False):
        text = f"任务 <code>{self.task_id}</code> · <code>{html.escape(self.cron)}</code> · "
        if job := self.get_job():
            time: datetime = job.next_run_time
            text += f"<code>{time.strftime('%Y-%m-%d %H:%M:%S')}</code> · "
        else:
            text += "<code>已暂停</code> · "
        if show_all:
            text += f"<code>{self.chat_id}</code> · "
        text += html.escape(self.msg[:50] + "..." if len(self.msg) > 50 else self.msg)
        return text

    @staticmethod
    def parse_cron_kwargs(text: str):
        data = text.split(" ")
        return {"second": data[0], "minute": data[1], "hour": data[2], "day": data[3], "month": data[4],
                "day_of_week": data[5]}

    @property
    def cron_kwargs(self):
        return self.parse_cron_kwargs(self.cron)

    def parse_task(self, text: str):
        parts = text.split("|")
        if len(parts) < 2:
            raise ValueError("请用竖线分隔 Cron 表达式与消息。")
        self.msg = "|".join(parts[1:]).strip()
        cron_text = parts[0].strip()
        if len(cron_text.split(" ")) != 6:
            raise ValueError("Cron 表达式需要 6 个字段。")
        try:
            # 尝试验证 cron 表达式
            scheduler._create_trigger("cron", self.parse_cron_kwargs(cron_text))
        except Exception as e:
            raise ValueError(f"Cron 表达式无效：{e}") from e
        self.cron = cron_text


class SendTasks:
    """管理所有定时任务的集合"""
    tasks: List[SendTask]

    def __init__(self):
        self.tasks = []

    def add(self, task: SendTask):
        if not any(i.task_id == task.task_id for i in self.tasks):
            self.tasks.append(task)

    def remove(self, task_id: int):
        for task in self.tasks:
            if task.task_id == task_id:
                task.remove_job()
                self.tasks.remove(task)
                return True
        return False

    def get(self, task_id: int) -> Optional[SendTask]:
        return next((task for task in self.tasks if task.task_id == task_id), None)

    def print_all_tasks(self, show_all: bool = False, chat_id: int = 0) -> str:
        tasks_in_chat = [task for task in self.tasks if task.chat_id == chat_id]
        if show_all:
            return "\n".join(task.export_str(True) for task in self.tasks) if self.tasks else "当前没有任何任务。"
        return "\n".join(task.export_str() for task in tasks_in_chat) if tasks_in_chat else "当前聊天没有任何任务。"

    def save_to_db(self):
        sqlite["send_cron_tasks"] = [task.export() for task in self.tasks]

    def load_from_db(self):
        self.tasks = [SendTask(**i) for i in sqlite.get("send_cron_tasks", [])]

    def pause_task(self, task_id):
        if task := self.get(task_id):
            task.pause = True
            task.remove_job()
            self.save_to_db()
            return True
        return False

    @staticmethod
    async def send_message_job(task: SendTask):
        with contextlib.suppress(Exception):
            await bot.send_message(task.chat_id, task.msg)

    def register_task(self, task: SendTask):
        if task.pause:
            return
        scheduler.add_job(
            self.send_message_job, "cron",
            id=f"send_cron|{task.chat_id}|{task.task_id}",
            name=f"send_cron|{task.chat_id}|{task.task_id}",
            args=[task], **task.cron_kwargs
        )

    def resume_task(self, task_id: int):
        if task := self.get(task_id):
            task.pause = False
            self.register_task(task)
            self.save_to_db()
            return True
        return False

    def register_all_tasks(self):
        for task in self.tasks:
            self.register_task(task)

    def get_next_task_id(self):
        return max(task.task_id for task in self.tasks) + 1 if self.tasks else 1


# --- 初始化 ---
send_cron_tasks = SendTasks()
send_cron_tasks.load_from_db()
send_cron_tasks.register_all_tasks()


def command_example(suffix):
    return "<code>" + html.escape(f"{_HELP_PREFIX}{alias_command('send_cron')}{suffix}") + "</code>"


def _help_text(html_mode=False):
    summary = "按计划向当前聊天发送消息。Cron 的 6 个字段依次是秒、分、时、日、月、周。"
    rows = [
        (" <Cron> | <消息>", "添加任务"),
        (" 0 0 9 * * * | 早上好", "示例：每天 09:00 发送消息"),
        (" list", "查看当前聊天的任务"),
        (" list all", "查看所有聊天的任务"),
        (" pause <ID>", "暂停任务"),
        (" resume <ID>", "恢复任务"),
        (" rm <ID>", "删除任务"),
        (" h", "查看用法"),
    ]
    command = f"{_HELP_PREFIX}{alias_command('send_cron')}"
    if html_mode:
        return "ℹ️ 定时发送消息\n" + summary + "\n\n" + "\n".join(
            f"<code>{html.escape(command + suffix)}</code>：{action}" for suffix, action in rows
        )
    return summary + "\n\n" + "\n".join(f"`{command}{suffix}`：{action}" for suffix, action in rows)


async def show(message, text):
    return await message.edit(text, parse_mode="html", link_preview=False)


@listener(command="send_cron", parameters="[子命令或 Cron 表达式]", need_admin=True, description=_help_text())
async def send_cron(message: Message):
    if not message.parameter or message.parameter[0] == "h":
        return await show(message, _help_text(html_mode=True))

    cmd = message.parameter[0]
    if cmd == "list":
        show_all = len(message.parameter) > 1 and message.parameter[1] == "all"
        header = "ℹ️ 所有聊天的定时任务" if show_all else "ℹ️ 当前聊天的定时任务"
        tasks = send_cron_tasks.print_all_tasks(show_all=show_all, chat_id=message.chat_id)
        return await show(message, f"{header}\n{tasks}")

    if cmd in {"rm", "pause", "resume"}:
        usage = command_example(f" {cmd} <ID>")
        if len(message.parameter) < 2:
            return await show(message, f"❌ 缺少任务 ID。\n用法：{usage}")
        try:
            task_id = int(message.parameter[1])
        except ValueError:
            return await show(message, f"❌ 任务 ID 必须是整数。\n用法：{usage}")
        if not send_cron_tasks.get(task_id):
            return await show(message, f"❌ 找不到任务 <code>{task_id}</code>。\n查看列表：" + command_example(" list"))
        if cmd == "rm":
            send_cron_tasks.remove(task_id)
            send_cron_tasks.save_to_db()
            return await show(message, f"✅ 已删除任务 <code>{task_id}</code>。")
        if cmd == "pause":
            send_cron_tasks.pause_task(task_id)
            return await show(message, f"✅ 已暂停任务 <code>{task_id}</code>。")
        send_cron_tasks.resume_task(task_id)
        return await show(message, f"✅ 已恢复任务 <code>{task_id}</code>。")

    task = SendTask(send_cron_tasks.get_next_task_id(), chat_id=message.chat_id)
    try:
        task.parse_task(" ".join(message.parameter))
    except ValueError as error:
        return await show(message, f"❌ {html.escape(str(error))}\n用法：" + command_example(" <Cron> | <消息>"))

    send_cron_tasks.add(task)
    send_cron_tasks.register_task(task)
    send_cron_tasks.save_to_db()
    await show(message, f"✅ 已添加定时任务，ID：<code>{task.task_id}</code>。")
