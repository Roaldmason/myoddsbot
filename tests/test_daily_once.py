"""Network-free tests for the one-shot daily job used by GitHub Actions.
Run from the project folder: python tests/test_daily_once.py
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["TELEGRAM_BOT_TOKEN"] = "fake-token"

import main
import scheduler


def test_daily_once_registered_and_calls_daily_job():
    assert "daily-once" in main.COMMANDS
    with patch.object(scheduler, "daily_job") as job:
        main.cmd_daily_once()
    job.assert_called_once_with()


def test_push_targets_include_env_subscribers():
    os.environ["TELEGRAM_SUBSCRIBERS"] = "111, 222"
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    with patch("telegram.Bot", return_value=fake_bot), \
         patch.object(scheduler, "TELEGRAM_BOT_TOKEN", "fake-token"), \
         patch.object(scheduler, "TELEGRAM_CHANNEL_ID", "-100999"), \
         patch.object(scheduler, "load_subs", return_value=[333]):
        asyncio.run(scheduler._push(["hello"]))
    chats = {c.kwargs["chat_id"] for c in fake_bot.send_message.call_args_list}
    assert chats == {"111", "222", "333", "-100999"}, chats


def test_push_requires_token_and_target():
    os.environ.pop("TELEGRAM_SUBSCRIBERS", None)
    with patch.object(scheduler, "TELEGRAM_BOT_TOKEN", ""):
        try:
            asyncio.run(scheduler._push(["hello"]))
        except RuntimeError as e:
            assert "TELEGRAM_BOT_TOKEN" in str(e)
        else:
            raise AssertionError("missing token should fail loudly")
    with patch.object(scheduler, "TELEGRAM_BOT_TOKEN", "fake-token"), \
         patch.object(scheduler, "TELEGRAM_CHANNEL_ID", ""), \
         patch.object(scheduler, "load_subs", return_value=[]):
        try:
            asyncio.run(scheduler._push(["hello"]))
        except RuntimeError as e:
            assert "No Telegram target" in str(e)
        else:
            raise AssertionError("missing target should fail loudly")


if __name__ == "__main__":
    test_daily_once_registered_and_calls_daily_job()
    test_push_targets_include_env_subscribers()
    test_push_requires_token_and_target()
    print("daily-once tests passed")
