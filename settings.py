import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


DEBUG = True

# Bot
BOT_TOKEN = _require_env("BOT_TOKEN")
TELEGRAM_CHAT_ID = int(_require_env("TELEGRAM_CHAT_ID"))

# Club API
CLUB_API_BASE = "https://vas3k.club"
CLUB_SERVICE_TOKEN = _require_env("CLUB_SERVICE_TOKEN")
MEMBER_REACTION = "👌"
NON_MEMBER_NOTICE_TIMEOUT_SECONDS = 30

# Webhook (not required in DEBUG mode)
WEBHOOK_URL = os.environ.get("WEBHOOK_URL") if not DEBUG else None
WEBHOOK_PORT = int(os.environ.get("WEBHOOK_PORT", "8443"))
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "/webhook")
WEBHOOK_LISTEN = os.environ.get("WEBHOOK_LISTEN", "0.0.0.0")
WEBHOOK_SECRET_TOKEN = os.environ.get("WEBHOOK_SECRET_TOKEN")

if not DEBUG and not WEBHOOK_URL:
    raise SystemExit("Missing required environment variable: WEBHOOK_URL")


@dataclass(frozen=True)
class Captcha:
    message: str
    approve_text: str
    reject_text: str
    timeout_seconds: int
    topic_id: int | None = None  # None means the captcha applies to the whole chat


# Captchas are matched by topic_id if set, or apply chat-wide if topic_id is None.
# The chat-wide captcha (topic_id=None) must be listed last as it is the fallback.
CAPTCHAS: list[Captcha] = [
    Captcha(
        topic_id=23135,
        message=(
            "Привет, <b>{name}</b>! Обмен крипты — очень рискованная операция. Даже в этом чате бывают случаи скама.\n\n"
            "- ВСЕГДА проверяйте кто вам пишет. Обязательно почитайте <a href=\"https://vas3k.club/post/31153/\">наш гайд по обмену</a>!\n"
            "- Никому не доверяйте. Скамеры могут притвориться другим человеком или угнать чей-то аккаунт. Сомневаетесь — откажитесь.\n"
            "- Если вы потеряете деньги — никто, ни Клуб, ни админы не несут за это никакой ответственности.\n"
            "- Админы не занимаются расследованиями и возвратами ваших денег, они только могут забанить обманщика по вашему репорту.\n\n"
            "<i>Соглашаясь с этим сообщением, вы принимаете эти условия, понимаете все риски и отказываетесь от любых претензий. "
            "Иначе ваше объявление будет удалено через 60 секунд...</i>"
        ),
        approve_text="✅ Я согласен",
        reject_text="❌ Я ухожу",
        timeout_seconds=60,
    ),
]
