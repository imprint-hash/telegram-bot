"""
Telegram Task Reminder Bot — Full Version
-----------------------------------------
Reminder modes:
  1. 🌅 Morning summary          — 8:00 AM daily
  2. 🔔 Deadline alerts          — fires 15 min before each task's deadline
  3. ⏰ Periodic nudges           — every 2 hrs (10,12,14,16,18,20) if tasks pending
  4. 🌙 Evening wrap-up          — 9:00 PM daily

Commands:
  /start                — welcome + shows your chat ID
  /addtask <n> [HH:MM]  — add a task (HH:MM = deadline time today)
  /tasks                — list today's tasks
  /done <n>             — mark task #n as done
  /snooze <n> <mins>    — push task #n's deadline by X minutes
  /clear                — wipe today's tasks
  /help                 — show help
"""

import os
import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

# ── CONFIG ────────────────────────────────────────────────────────────────────
BOT_TOKEN  = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
CHAT_ID    = os.getenv("TELEGRAM_CHAT_ID",   "YOUR_CHAT_ID_HERE")
TIMEZONE   = os.getenv("TIMEZONE", "Africa/Lagos")   # e.g. "Europe/London", "America/New_York"
TASKS_FILE = "tasks.json"

# How many minutes before a deadline to fire the alert
DEADLINE_WARN_MINUTES = 15

# Hours (24h) for periodic nudges — only fires if tasks are still pending
NUDGE_HOURS = [10, 12, 14, 16, 18, 20]

TZ = ZoneInfo(TIMEZONE)

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Global scheduler (set in main)
scheduler: AsyncIOScheduler = None


# ── TASK STORAGE ──────────────────────────────────────────────────────────────

def load_tasks() -> list[dict]:
    """Return today's tasks; auto-resets if the date has changed."""
    today = datetime.now(TZ).date().isoformat()
    if os.path.exists(TASKS_FILE):
        with open(TASKS_FILE) as f:
            data = json.load(f)
        if data.get("date") == today:
            return data.get("tasks", [])
    save_tasks([], today)
    return []


def save_tasks(tasks: list[dict], date: str | None = None):
    today = date or datetime.now(TZ).date().isoformat()
    with open(TASKS_FILE, "w") as f:
        json.dump({"date": today, "tasks": tasks}, f, indent=2)


# ── HELPERS ───────────────────────────────────────────────────────────────────

def pending_tasks(tasks: list[dict]) -> list[dict]:
    return [t for t in tasks if not t["done"]]


def format_task_list(tasks: list[dict], title: str = "📋 Your Tasks") -> str:
    if not tasks:
        return f"*{title}*\n\n✅ No tasks — you're all clear!"
    lines = [f"*{title}*\n"]
    for i, t in enumerate(tasks, 1):
        icon = "✅" if t["done"] else "⏳"
        dl   = f"  _(by {t['deadline']})_" if t.get("deadline") else ""
        lines.append(f"{icon} {i}. {t['name']}{dl}")
    pending = sum(1 for t in tasks if not t["done"])
    lines.append(f"\n_{pending} pending · {len(tasks)} total_")
    return "\n".join(lines)


def schedule_deadline_job(app: Application, task_index: int, task_name: str, deadline_str: str):
    """Schedule a one-shot alert DEADLINE_WARN_MINUTES before the task deadline."""
    try:
        now    = datetime.now(TZ)
        dl     = datetime.strptime(deadline_str, "%H:%M").replace(
            year=now.year, month=now.month, day=now.day, tzinfo=TZ
        )
        fire_at = dl - timedelta(minutes=DEADLINE_WARN_MINUTES)

        if fire_at <= now:
            logger.info(f"Deadline for '{task_name}' already passed — skipping alert.")
            return

        job_id = f"deadline_{task_index}_{deadline_str.replace(':', '')}"
        scheduler.add_job(
            send_deadline_alert,
            trigger=DateTrigger(run_date=fire_at, timezone=TZ),
            args=[app, task_index, task_name, deadline_str],
            id=job_id,
            replace_existing=True,
        )
        logger.info(f"Deadline alert scheduled for '{task_name}' at {fire_at.strftime('%H:%M')}")
    except Exception as e:
        logger.error(f"Failed to schedule deadline job: {e}")


# ── SCHEDULED REMINDER FUNCTIONS ──────────────────────────────────────────────

async def send_morning_summary(app: Application):
    tasks  = load_tasks()
    header = "🌅 *Good morning! Here's your day:*\n\n"
    body   = format_task_list(tasks, title="Today's Tasks")
    footer = "\n\nTip: `/addtask Submit report 15:00` sets a deadline alert too!"
    await app.bot.send_message(
        chat_id=CHAT_ID, text=header + body + footer, parse_mode="Markdown"
    )
    # Re-register deadline jobs for any existing tasks
    for i, t in enumerate(tasks):
        if t.get("deadline") and not t["done"]:
            schedule_deadline_job(app, i, t["name"], t["deadline"])


async def send_deadline_alert(app: Application, task_index: int, task_name: str, deadline_str: str):
    """Fires DEADLINE_WARN_MINUTES before the task's deadline."""
    tasks = load_tasks()
    if task_index < len(tasks) and tasks[task_index]["done"]:
        return  # Already done — no need to alert

    msg = (
        f"🔔 *Deadline approaching!*\n\n"
        f"⏳ *{task_name}* is due at *{deadline_str}*\n"
        f"_{DEADLINE_WARN_MINUTES} minutes left — get on it!_\n\n"
        f"✅ `/done {task_index + 1}` when finished\n"
        f"😴 `/snooze {task_index + 1} 15` for 15 more minutes"
    )
    await app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown")


async def send_nudge(app: Application):
    """Periodic nudge — only fires if there are pending tasks."""
    tasks   = load_tasks()
    pending = pending_tasks(tasks)
    if not pending:
        return

    now = datetime.now(TZ).strftime("%H:%M")
    msg = f"⏰ *Check-in [{now}]* — {len(pending)} task(s) still pending:\n\n"
    for i, t in enumerate(tasks, 1):
        if not t["done"]:
            dl   = f" _(due {t['deadline']})_" if t.get("deadline") else ""
            msg += f"• {i}. {t['name']}{dl}\n"
    msg += "\nUse `/done <n>` to check them off!"
    await app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown")


async def send_evening_summary(app: Application):
    tasks      = load_tasks()
    pending    = pending_tasks(tasks)
    done_count = len(tasks) - len(pending)

    if not tasks:
        msg = "🌙 *Evening check-in*\n\nNo tasks today. Plan tomorrow with `/addtask`!"
    elif not pending:
        msg = f"🌙 *Evening check-in*\n\n🏆 You crushed it! All {len(tasks)} tasks done today!"
    else:
        msg = (
            f"🌙 *Evening check-in*\n\n"
            f"✅ Done: {done_count}  |  ⏳ Missed: {len(pending)}\n\n"
        )
        for t in pending:
            msg += f"• _{t['name']}_\n"
        msg += "\nTomorrow is a fresh start. 💪"

    await app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown")


# ── COMMAND HANDLERS ──────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await update.message.reply_text(
        f"👋 *Task Reminder Bot*\n\n"
        f"Your Chat ID: `{chat_id}`\n\n"
        "*Commands:*\n"
        "• `/addtask Buy groceries` — add a task\n"
        "• `/addtask Call dentist 14:30` — add with deadline\n"
        "• `/tasks` — see today's list\n"
        "• `/done 1` — mark task 1 as done\n"
        "• `/snooze 1 30` — push task 1's deadline by 30 mins\n"
        "• `/clear` — wipe today's tasks\n\n"
        "*Auto-reminders:*\n"
        "🌅 8:00 AM — morning summary\n"
        "🔔 15 min before each deadline\n"
        "⏰ Every 2 hrs — nudge if tasks pending\n"
        "🌙 9:00 PM — evening wrap-up",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, ctx)


async def cmd_addtask(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    args = list(ctx.args)
    if not args:
        await update.message.reply_text(
            "Usage: `/addtask <task name> [HH:MM]`\n"
            "Example: `/addtask Submit report 15:00`",
            parse_mode="Markdown",
        )
        return

    # Detect optional HH:MM at the end
    deadline = None
    if len(args) >= 2 and ":" in args[-1]:
        try:
            datetime.strptime(args[-1], "%H:%M")
            deadline = args.pop()
        except ValueError:
            pass

    name  = " ".join(args)
    tasks = load_tasks()
    idx   = len(tasks)
    tasks.append({"name": name, "deadline": deadline, "done": False})
    save_tasks(tasks)

    msg = f"✅ Added: *{name}*"
    if deadline:
        msg += f" _(deadline: {deadline})_\n🔔 I'll remind you at {_warn_time(deadline)}"
        schedule_deadline_job(ctx.application, idx, name, deadline)

    await update.message.reply_text(msg, parse_mode="Markdown")


def _warn_time(deadline_str: str) -> str:
    """Return the formatted time of the warning alert."""
    try:
        dl  = datetime.strptime(deadline_str, "%H:%M")
        wt  = dl - timedelta(minutes=DEADLINE_WARN_MINUTES)
        return wt.strftime("%H:%M")
    except Exception:
        return "?"


async def cmd_tasks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tasks = load_tasks()
    await update.message.reply_text(format_task_list(tasks), parse_mode="Markdown")


async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text("Usage: `/done <task number>`", parse_mode="Markdown")
        return

    idx   = int(ctx.args[0]) - 1
    tasks = load_tasks()

    if idx < 0 or idx >= len(tasks):
        await update.message.reply_text("❌ Invalid task number. Use `/tasks` to see the list.")
        return

    if tasks[idx]["done"]:
        await update.message.reply_text(f"✅ *{tasks[idx]['name']}* is already done!")
        return

    tasks[idx]["done"] = True
    save_tasks(tasks)

    # Cancel pending deadline job
    dl_str = (tasks[idx].get("deadline") or "").replace(":", "")
    try:
        scheduler.remove_job(f"deadline_{idx}_{dl_str}")
    except Exception:
        pass

    remaining = len(pending_tasks(tasks))
    msg = f"🎉 *{tasks[idx]['name']}* — done!"
    msg += "\n\n🏆 All tasks complete — you legend!" if remaining == 0 else f"\n_{remaining} task(s) still pending._"
    await update.message.reply_text(msg, parse_mode="Markdown")


async def cmd_snooze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if len(ctx.args) < 2 or not ctx.args[0].isdigit() or not ctx.args[1].isdigit():
        await update.message.reply_text(
            "Usage: `/snooze <task number> <minutes>`\n"
            "Example: `/snooze 2 30`",
            parse_mode="Markdown",
        )
        return

    idx  = int(ctx.args[0]) - 1
    mins = int(ctx.args[1])
    tasks = load_tasks()

    if idx < 0 or idx >= len(tasks):
        await update.message.reply_text("❌ Invalid task number.")
        return

    task = tasks[idx]
    if not task.get("deadline"):
        await update.message.reply_text("⚠️ That task has no deadline to snooze.")
        return

    now    = datetime.now(TZ)
    old_dl = datetime.strptime(task["deadline"], "%H:%M").replace(
        year=now.year, month=now.month, day=now.day, tzinfo=TZ
    )
    new_dl  = old_dl + timedelta(minutes=mins)
    new_str = new_dl.strftime("%H:%M")

    tasks[idx]["deadline"] = new_str
    save_tasks(tasks)
    schedule_deadline_job(ctx.application, idx, task["name"], new_str)

    await update.message.reply_text(
        f"😴 Snoozed! *{task['name']}* pushed to *{new_str}*.\n"
        f"🔔 New alert at {_warn_time(new_str)}.",
        parse_mode="Markdown",
    )


async def cmd_clear(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tasks = load_tasks()
    for i, t in enumerate(tasks):
        if t.get("deadline"):
            try:
                scheduler.remove_job(f"deadline_{i}_{t['deadline'].replace(':', '')}")
            except Exception:
                pass
    save_tasks([])
    await update.message.reply_text("🗑️ All tasks cleared for today.")


# ── MAIN ──────────────────────────────────────────────────────────────────────

def main():
    global scheduler

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("help",    cmd_help))
    app.add_handler(CommandHandler("addtask", cmd_addtask))
    app.add_handler(CommandHandler("tasks",   cmd_tasks))
    app.add_handler(CommandHandler("done",    cmd_done))
    app.add_handler(CommandHandler("snooze",  cmd_snooze))
    app.add_handler(CommandHandler("clear",   cmd_clear))

    scheduler = AsyncIOScheduler(timezone=TIMEZONE)

    # 1️⃣  Morning summary at 8:00 AM
    scheduler.add_job(send_morning_summary, "cron", hour=8, minute=0, args=[app], id="morning")

    # 2️⃣  Deadline alerts → scheduled dynamically via schedule_deadline_job()

    # 3️⃣  Periodic nudges
    for h in NUDGE_HOURS:
        scheduler.add_job(send_nudge, "cron", hour=h, minute=0, args=[app], id=f"nudge_{h}")

    # 4️⃣  Evening wrap-up at 9:00 PM
    scheduler.add_job(send_evening_summary, "cron", hour=21, minute=0, args=[app], id="evening")

    scheduler.start()
    logger.info(f"✅ Bot running | Timezone: {TIMEZONE}")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
