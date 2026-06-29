import logging
import secrets
from html import escape

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import settings
from settings import Captcha

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
)
logger = logging.getLogger(__name__)


def resolve_captcha(topic_id: int | None) -> Captcha | None:
    """Return the most specific captcha for the topic, falling back to chat-wide."""
    for captcha in settings.CAPTCHAS:
        if captcha.topic_id == topic_id:
            return captcha
    for captcha in settings.CAPTCHAS:
        if captcha.topic_id is None:
            return captcha
    return None


async def fetch_club_user(telegram_id: int) -> dict | None:
    url = f"{settings.CLUB_API_BASE.rstrip('/')}/user/by_telegram_id/{telegram_id}.json"
    headers = {"X-Service-Token": settings.CLUB_SERVICE_TOKEN}
    logger.debug("Fetching club user for telegram_id=%s from %s", telegram_id, url)
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url, headers=headers)
    logger.debug("Club API response for telegram_id=%s: status=%s", telegram_id, response.status_code)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json().get("user")


async def non_member_notice_timeout(context: ContextTypes.DEFAULT_TYPE) -> None:
    data = context.job.data
    await delete_messages(context, data["chat_id"], data["message_id"])


async def notify_non_member(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user,
    message_thread_id: int | None,
) -> None:
    mention = f"@{user.username}" if user.username else user.full_name
    text = (
        f"{mention} в этом топике могут писать только люди с активной подпиской в Клубе. "
        "Проверьте, что у вас она есть и не истекла ☝️"
    )
    send_kwargs: dict = {"chat_id": chat_id, "text": text}
    if message_thread_id is not None:
        send_kwargs["message_thread_id"] = message_thread_id

    try:
        notification = await context.bot.send_message(**send_kwargs)
    except Exception:
        logger.exception("Failed to send non-member notice in chat %s", chat_id)
        return

    logger.debug(
        "Non-member notice %s sent, will delete in %ss",
        notification.message_id,
        settings.NON_MEMBER_NOTICE_TIMEOUT_SECONDS,
    )
    if context.job_queue is None:
        logger.warning(
            "JobQueue is not available, non-member notice %s will not be auto-deleted",
            notification.message_id,
        )
        return

    context.job_queue.run_once(
        non_member_notice_timeout,
        when=settings.NON_MEMBER_NOTICE_TIMEOUT_SECONDS,
        data={"chat_id": chat_id, "message_id": notification.message_id},
        name=f"non_member_notice:{notification.message_id}",
    )


async def enforce_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return True if the user has active membership and the message may stay."""
    message = update.effective_message
    user = message.from_user
    if not message or not user:
        return False

    logger.debug("Checking membership for user=%s (@%s)", user.id, user.username)

    try:
        club_user = await fetch_club_user(user.id)
    except Exception:
        logger.exception("Club API lookup failed for telegram_id=%s", user.id)
        return False

    if settings.DEBUG:
        logger.debug("Club user data for telegram_id=%s: %s", user.id, club_user)

    if not club_user or not club_user.get("is_active_member"):
        logger.info(
            "Deleting message %s from non-member telegram_id=%s (@%s)",
            message.message_id, user.id, user.username,
        )
        await delete_messages(context, message.chat_id, message.message_id)
        await notify_non_member(
            context,
            message.chat_id,
            user,
            message.message_thread_id,
        )
        return False

    logger.debug("User telegram_id=%s is an active member, setting reaction", user.id)
    try:
        await message.set_reaction([ReactionTypeEmoji(settings.MEMBER_REACTION)])
    except Exception:
        logger.exception("Failed to set reaction on message %s", message.message_id)

    return True


async def start_captcha(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = message.from_user
    if not message or not user:
        return

    topic_id = message.message_thread_id
    captcha = resolve_captcha(topic_id)
    if captcha is None:
        logger.debug("No captcha configured for chat_id=%s topic_id=%s, skipping", message.chat_id, topic_id)
        return

    captcha_id = secrets.token_hex(4)
    logger.info(
        "Starting captcha %s for user=%s (@%s) in chat=%s topic=%s",
        captcha_id, user.id, user.username, message.chat_id, topic_id,
    )

    context.application.bot_data["pending_captchas"][captcha_id] = {
        "chat_id": message.chat_id,
        "user_id": user.id,
        "user_message_id": message.message_id,
    }

    name = escape(f"@{user.username}" if user.username else user.full_name)
    captcha_text = captcha.message.format(name=name)

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    captcha.approve_text,
                    callback_data=f"captcha:approve:{captcha_id}",
                ),
                InlineKeyboardButton(
                    captcha.reject_text,
                    callback_data=f"captcha:reject:{captcha_id}",
                ),
            ]
        ]
    )
    captcha_message = await message.reply_text(
        captcha_text,
        reply_markup=keyboard,
        parse_mode="HTML",
        disable_web_page_preview=True,
        do_quote=True,
    )
    context.application.bot_data["pending_captchas"][captcha_id]["captcha_message_id"] = (
        captcha_message.message_id
    )
    logger.debug("Captcha message %s sent, timeout in %ss", captcha_message.message_id, captcha.timeout_seconds)

    if context.job_queue is None:
        logger.warning("JobQueue is not available, captcha %s will not time out", captcha_id)
    else:
        context.job_queue.run_once(
            captcha_timeout,
            when=captcha.timeout_seconds,
            data={"captcha_id": captcha_id},
            name=f"captcha:{captcha_id}",
        )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.from_user or message.from_user.is_bot:
        return

    logger.debug("Handling message %s from user=%s", message.message_id, message.from_user.id)

    if not await enforce_membership(update, context):
        return

    await start_captcha(update, context)


def get_pending(context: ContextTypes.DEFAULT_TYPE, captcha_id: str) -> dict | None:
    return context.application.bot_data["pending_captchas"].pop(captcha_id, None)


def cancel_captcha_job(context: ContextTypes.DEFAULT_TYPE, captcha_id: str) -> None:
    if context.job_queue is None:
        logger.warning("JobQueue is not available, cannot cancel captcha %s", captcha_id)
        return
    jobs = context.job_queue.get_jobs_by_name(f"captcha:{captcha_id}")
    logger.debug("Cancelling %d job(s) for captcha %s", len(jobs), captcha_id)
    for job in jobs:
        job.schedule_removal()


async def delete_messages(context: ContextTypes.DEFAULT_TYPE, chat_id: int, *message_ids: int) -> None:
    for message_id in message_ids:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
            logger.debug("Deleted message %s in chat %s", message_id, chat_id)
        except Exception:
            logger.exception("Failed to delete message %s in chat %s", message_id, chat_id)


async def captcha_timeout(context: ContextTypes.DEFAULT_TYPE) -> None:
    captcha_id = context.job.data["captcha_id"]
    logger.info("Captcha %s timed out", captcha_id)
    pending = get_pending(context, captcha_id)
    if not pending:
        return
    await delete_messages(
        context,
        pending["chat_id"],
        pending["user_message_id"],
        pending["captcha_message_id"],
    )


async def handle_captcha_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    try:
        _, action, captcha_id = query.data.split(":", 2)
    except ValueError:
        return

    logger.debug("Captcha callback: action=%s captcha_id=%s from user=%s", action, captcha_id, query.from_user.id)

    pending = context.application.bot_data["pending_captchas"].get(captcha_id)
    if not pending:
        logger.info("Captcha %s not found (expired or already resolved)", captcha_id)
        await query.answer("Время вышло.", show_alert=True)
        return

    if query.from_user.id != pending["user_id"]:
        logger.debug(
            "User=%s tried to answer captcha %s belonging to user=%s",
            query.from_user.id, captcha_id, pending["user_id"],
        )
        await query.answer("Это подтверждение не для вас.", show_alert=True)
        return

    await query.answer()
    get_pending(context, captcha_id)
    cancel_captcha_job(context, captcha_id)

    if action == "approve":
        logger.info("Captcha %s approved by user=%s", captcha_id, query.from_user.id)
        await delete_messages(context, pending["chat_id"], pending["captcha_message_id"])
        return

    if action == "reject":
        logger.info("Captcha %s rejected by user=%s, deleting original message", captcha_id, query.from_user.id)
        await delete_messages(
            context,
            pending["chat_id"],
            pending["user_message_id"],
            pending["captcha_message_id"],
        )


def main() -> None:
    if settings.DEBUG:
        logger.debug("Debug mode enabled — using polling")

    app = Application.builder().token(settings.BOT_TOKEN).build()
    app.bot_data["pending_captchas"] = {}

    chat_filter = (
        filters.Chat(settings.TELEGRAM_CHAT_ID) | filters.ChatType.PRIVATE
    ) & filters.UpdateType.MESSAGE
    app.add_handler(MessageHandler(chat_filter, handle_message))
    app.add_handler(CallbackQueryHandler(handle_captcha_callback, pattern=r"^captcha:"))

    if settings.DEBUG:
        app.run_polling()
    else:
        logger.info(
            "Starting webhook on %s:%s%s",
            settings.WEBHOOK_URL,
            settings.WEBHOOK_PORT,
            settings.WEBHOOK_PATH,
        )
        app.run_webhook(
            listen=settings.WEBHOOK_LISTEN,
            port=settings.WEBHOOK_PORT,
            url_path=settings.WEBHOOK_PATH,
            webhook_url=f"{settings.WEBHOOK_URL.rstrip('/')}{settings.WEBHOOK_PATH}",
            secret_token=settings.WEBHOOK_SECRET_TOKEN,
        )


if __name__ == "__main__":
    main()
