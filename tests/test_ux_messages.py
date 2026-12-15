from __future__ import annotations

from types import SimpleNamespace

import nonebot

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from nonebot.adapters.onebot.v11 import Message

from pallas_plugin_bot_status import mail_notifier
from pallas_plugin_bot_status.list_mode import format_local_status


def test_local_status_empty_falls_back_to_short_message() -> None:
    assert format_local_status({}, {}) == "当前没有可查询的牛牛状态。"
    assert "在线的牛牛" in format_local_status({1: "牛牛"}, {})


def test_offline_mail_target_requires_strict_positive_integer() -> None:
    assert mail_notifier.parse_offline_mail_target(Message("12345")) == 12345
    assert mail_notifier.parse_offline_mail_target(Message("")) is None
    assert mail_notifier.parse_offline_mail_target(Message("abc")) is None
    assert mail_notifier.parse_offline_mail_target(Message("123 abc")) is None
    assert mail_notifier.parse_offline_mail_target(Message("0")) is None


def test_missing_mail_settings_uses_user_labels(monkeypatch) -> None:
    smtp = SimpleNamespace(smtp_user="", smtp_password="", smtp_server="", smtp_port=0)
    monkeypatch.setattr(mail_notifier, "get_smtp_config", lambda: smtp)
    assert mail_notifier.missing_mail_settings("") == [
        "发信账号",
        "密码或授权码",
        "SMTP 服务器",
        "SMTP 端口",
        "通知邮箱",
    ]
