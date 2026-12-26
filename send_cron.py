# -*- coding: utf-8 -*-
import contextlib
import html
from datetime import datetime
from typing import Optional, List

from pagermaid.services import scheduler, sqlite, bot
from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command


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
        text = f"<code>{self.task_id}</code> - <code>{self.cron}</code> - "
        if job := self.get_job():
            time: datetime = job.next_run_time
            text += f"<code>{time.strftime('%Y-%m-%d %H:%M:%S')}</code> - "
        else:
            text += "<code>已暂停</code> - "
        if show_all:
            text += f"<code>{self.chat_id}</code> - "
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
            raise ValueError("消息内容不能为空，请用 `|` 分隔。")
        self.msg = "|".join(parts[1:]).strip()
        cron_text = parts[0].strip()
        if len(cron_text.split(" ")) != 6:
            raise ValueError("Cron 表达式格式错误（需要6个字段）。")
        try:
            # 尝试验证 cron 表达式
            scheduler._create_trigger("cron", self.parse_cron_kwargs(cron_text))
        except Exception as e:
            raise ValueError(f"Cron 表达式无效: {e}") from e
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

send_help_msg = f"""
<b>定时发送消息插件</b>

• <b>添加任务:</b>
  <code>-send_cron &lt;crontab&gt; | &lt;消息&gt;</code>
  <i>Crontab 表达式有6个字段，分别代表：秒 分 时 日 月 周</i>

  <u>示例:</u>
  <code>-send_cron 59 59 23 * * * | 又是无所事事的一天呢。</code>
  (每天 23:59:59 发送)
  <code>-send_cron 0 */5 * * * * | 每5分钟提醒一次。</code>
  (每5分钟的第0秒发送)

• <b>查看任务:</b>
  <code>-send_cron list</code> (查看本群任务)
  <code>-send_cron list all</code> (查看所有任务)

• <b>管理任务:</b>
  <code>-send_cron rm &lt;ID&gt;</code>
  <code>-send_cron pause &lt;ID&gt;</code>
  <code>-send_cron resume &lt;ID&gt;</code>
"""


# --- 监听器 ---
@listener(command="send_cron", parameters="<子命令> [参数]", need_admin=True, description="定时发送消息")
async def send_cron(message: Message):
    if not message.parameter or message.parameter[0] == "h":
        return await message.edit(send_help_msg, parse_mode='html', link_preview=False)

    cmd = message.parameter[0]

    if cmd == "list":
        show_all = len(message.parameter) > 1 and message.parameter[1] == "all"
        header = "<b>所有已注册的任务:</b>" if show_all else "<b>当前聊天已注册的任务:</b>"
        tasks_str = send_cron_tasks.print_all_tasks(show_all=show_all, chat_id=message.chat_id)
        return await message.edit(f"{header}\n\n{tasks_str}", parse_mode='html')

    # --- 管理命令 ---
    if cmd in ["rm", "pause", "resume"]:
        if len(message.parameter) < 2:
            return await message.edit("❌ 缺少任务 ID。")
        try:
            task_id = int(message.parameter[1])
            if not send_cron_tasks.get(task_id):
                return await message.edit(f"❌ 任务 ID <code>{task_id}</code> 不存在。")
        except ValueError:
            return await message.edit("❌ 任务 ID 必须是数字。")

        if cmd == "rm":
            send_cron_tasks.remove(task_id)
            send_cron_tasks.save_to_db()
            await message.edit(f"✅ 已删除任务 <code>{task_id}</code>。", parse_mode='html')
        elif cmd == "pause":
            send_cron_tasks.pause_task(task_id)
            await message.edit(f"⏸️ 已暂停任务 <code>{task_id}</code>。", parse_mode='html')
        elif cmd == "resume":
            send_cron_tasks.resume_task(task_id)
            await message.edit(f"▶️ 已恢复任务 <code>{task_id}</code>。", parse_mode='html')
        return

    # --- 添加任务 ---
    task = SendTask(send_cron_tasks.get_next_task_id(), chat_id=message.chat_id)
    try:
        # 使用 ' '.join 来获取完整的参数字符串
        task.parse_task(' '.join(message.parameter))
    except ValueError as e:
        return await message.edit(f"❌ <b>参数错误:</b> {html.escape(str(e))}", parse_mode='html')

    send_cron_tasks.add(task)
    send_cron_tasks.register_task(task)
    send_cron_tasks.save_to_db()
    await message.edit(f"✅ 已添加新任务，ID 为 <code>{task.task_id}</code>。", parse_mode='html')