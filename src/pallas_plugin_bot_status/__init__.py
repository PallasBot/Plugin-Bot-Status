import asyncio
import random
from datetime import datetime

from nonebot import (
    get_bots,
    get_driver,
    logger,
    on_command,
    on_notice,
)
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    NoticeEvent,
)
from nonebot.params import CommandArg
from nonebot.plugin import PluginMetadata
from pallas.api.limits import (
    is_command_cooldown_ready,
    refresh_command_cooldown,
)
from pallas.api.logging import format_plugin_event
from pallas.api.metadata import (
    PLUGIN_EXTRA_VERSION,
    PLUGIN_HOMEPAGE,
    PLUGIN_MENU_TEMPLATE,
    SCENE_BOTH,
    SCENE_GROUP,
    SCENE_PRIVATE,
    join_usage,
    usage_line,
)
from pallas.api.perm import permission_for_command
from pallas.api.platform import llm_command_tool_row
from pallas.core.platform.shard import context as shard_ctx
from pallas.product.llm.knowledge.declare import knowledge_source_row

from .bot_monitor import (
    get_bot_nickname,
    get_bot_status_info,
    handle_bot_connect,
    handle_bot_disconnect,
    list_connected_bots_in_group,
    offline_bots,
)
from .list_mode import (
    format_federate_status_rosters,
    format_local_status,
    should_show_federate_status,
)
from .mail_notifier import (
    handle_offline_mail_command,
    handle_test_mail_command,
    notify_bot_offline,
)

__plugin_meta__ = PluginMetadata(
    name="牛牛状态",
    description="查询牛牛在线状态、群内报数与离线邮件通知。",
    usage=join_usage(
        usage_line("牛牛在吗", "查看在线和离线情况"),
        usage_line("牛牛报数 / 牛牛出列", "群内在线牛牛依次报到"),
        usage_line("测试邮件", "超管测试 SMTP"),
        usage_line("离线邮件", "超管向离线牛牛号主发送提醒"),
        usage_line("离线邮件 <QQ>", "仅向指定离线牛牛号主发送"),
    ),
    type="application",
    homepage=PLUGIN_HOMEPAGE,
    supported_adapters={"~onebot.v11"},
    extra={
        "help_tag": "tool",
        "version": PLUGIN_EXTRA_VERSION,
        "menu_template": PLUGIN_MENU_TEMPLATE,
        "exact_plaintexts": [
            "牛牛在吗",
            "我的牛牛",
            "测试邮件",
            "离线邮件",
            "牛牛报数",
            "牛牛出列",
        ],
        "command_permissions": [
            {
                "id": "bot_status.status",
                "label": "牛牛在吗",
                "default": "bot_moderator",
            },
            {"id": "bot_status.test_mail", "label": "测试邮件", "default": "superuser"},
            {
                "id": "bot_status.offline_mail",
                "label": "离线邮件",
                "default": "superuser",
            },
            {
                "id": "bot_status.count",
                "label": "牛牛报数 / 牛牛出列",
                "default": "everyone",
            },
        ],
        "command_limits": [
            {"id": "bot_status.status", "cd_sec": 10},
            {"id": "bot_status.count", "cd_sec": 10},
            {"id": "bot_status.test_mail", "cd_sec": 10},
            {"id": "bot_status.offline_mail", "cd_sec": 30},
        ],
        "llm_tools": [
            llm_command_tool_row(
                name="bot_status.count",
                command_id="bot_status.count",
                description="让群内在线牛牛依次报数。用户说报数、出列时使用。",
                parameters={"type": "object", "properties": {}},
                command_template="牛牛报数",
                hints=["报数", "出列", "在线牛牛报数"],
            ),
        ],
        "ingress_fanout": {
            "scope": "shard_only",
            "plaintexts": ["牛牛报数", "牛牛出列"],
            "normalize_trailing_punct": True,
        },
        "ingress_fanout_additional": [
            {
                "scope": "always",
                "plaintexts": ["我的牛牛"],
                "normalize_trailing_punct": True,
            },
        ],
        "menu_data": [
            {
                "func": "牛牛在吗",
                "group": "在线状态",
                "trigger_method": "on_cmd",
                "trigger_scene": SCENE_BOTH,
                "trigger_condition": "牛牛在吗",
                "command_permission": "bot_status.status",
                "brief_des": "查看在线情况",
                "detail_des": (
                    "列出当前在线和离线的牛牛；名册范围可按配置决定是看本机、协议端登记还是更大范围。"
                    "如果离线太久，还会按配置触发邮件提醒。"
                ),
            },
            {
                "func": "我的牛牛",
                "group": "在线状态",
                "trigger_method": "on_cmd",
                "trigger_scene": SCENE_BOTH,
                "trigger_condition": "我的牛牛",
                "command_permission": "bot_status.status",
                "brief_des": "查看本机在线情况",
                "detail_des": "只列出当前部署的牛牛；同一部署由一只牛牛统一回复。",
            },
            {
                "func": "发送测试邮件",
                "group": "通知与报数",
                "trigger_method": "on_cmd",
                "trigger_scene": SCENE_PRIVATE,
                "trigger_condition": "测试邮件",
                "command_permission": "bot_status.test_mail",
                "brief_des": "发送测试邮件",
                "detail_des": "向当前配置的通知邮箱发送一封测试邮件，确认 SMTP 是否可用。",
            },
            {
                "func": "离线邮件",
                "group": "通知与报数",
                "trigger_method": "on_cmd",
                "trigger_scene": SCENE_BOTH,
                "trigger_condition": "离线邮件",
                "command_permission": "bot_status.offline_mail",
                "brief_des": "向离线牛牛号主发信",
                "detail_des": ("根据当前离线名册，向各离线牛牛号主的 QQ 邮箱发送提醒；可带 QQ 号仅通知指定牛牛。"),
            },
            {
                "func": "牛牛依次报数",
                "group": "通知与报数",
                "trigger_method": "on_cmd",
                "trigger_scene": SCENE_GROUP,
                "trigger_condition": "牛牛报数 / 牛牛出列",
                "command_permission": "bot_status.count",
                "brief_des": "在线牛牛依次报数",
                "detail_des": "只让当前群里在线的牛牛参与，按顺序在群内轮流报数或出列。",
            },
        ],
        "knowledge_sources": [
            knowledge_source_row(
                source_id="bot_status.faq",
                title="牛牛状态说明",
                description="在线查询、报数与离线通知",
                chunks=[
                    {
                        "title": "查看在线情况",
                        "content": ("发送「牛牛在吗」可查看当前在线与离线的牛牛列表；具体可见范围取决于实例配置。"),
                        "keywords": "在吗,在线,离线,状态,活着",
                    },
                    {
                        "title": "群内报数",
                        "content": ("群内发送「牛牛报数」或「牛牛出列」，当前群里在线的牛牛会依次报到。"),
                        "keywords": "报数,出列,报到,依次",
                    },
                    {
                        "title": "离线邮件",
                        "content": (
                            "超管可发送「离线邮件」，向当前离线牛牛的号主 QQ 邮箱发送提醒；"
                            "也可发送「离线邮件 <QQ>」仅通知指定离线牛牛。"
                        ),
                        "keywords": "离线邮件,号主,提醒,手动",
                    },
                    {
                        "title": "自动离线通知",
                        "content": (
                            "若牛牛离线过久且已配置 SMTP，系统可能自动向号主发信；私聊「测试邮件」可验证 SMTP。"
                        ),
                        "keywords": "邮件,离线,通知,测试邮件",
                    },
                ],
            ),
        ],
    },
)


STATUS_COOLDOWN_KEY: str = "bot_status"
COUNT_COOLDOWN_KEY: str = "bot_count"
offline_notice = on_notice(priority=5, block=False)
bot_status_cmd = on_command(
    "牛牛在吗",
    permission=permission_for_command("bot_status.status"),
    priority=5,
    block=True,
)
local_bot_status_cmd = on_command(
    "我的牛牛",
    permission=permission_for_command("bot_status.status"),
    priority=5,
    block=True,
)
bot_count_cmd = on_command(
    "牛牛报数",
    aliases={"牛牛出列"},
    priority=5,
    block=True,
    permission=permission_for_command("bot_status.count"),
)
test_mail_cmd = on_command(
    "测试邮件",
    permission=permission_for_command("bot_status.test_mail"),
    priority=5,
    block=True,
)
offline_mail_cmd = on_command(
    "离线邮件",
    permission=permission_for_command("bot_status.offline_mail"),
    priority=5,
    block=True,
)

driver = get_driver()


@driver.on_bot_connect
async def _(bot: Bot) -> None:
    await handle_bot_connect(bot)


@driver.on_bot_disconnect
async def _(bot: Bot) -> None:
    await handle_bot_disconnect(bot)


@offline_notice.handle()
async def handle_bot_offline_events(event: NoticeEvent):
    """协议端离线事件"""
    from .bot_monitor import shutdown_in_progress

    if shutdown_in_progress():
        return
    if event.notice_type == "group_msg_emoji_like":
        return

    bot_id = 0
    offline_message = ""
    source = ""

    if event.notice_type == "bot_offline":  # NapCat
        bot_id = event.user_id
        offline_message = getattr(event, "message", "")
        source = "napcat_event"
        logger.warning(
            format_plugin_event(
                "bot_offline",
                f"Bot [{bot_id}] went offline, source [napcat], message {offline_message!r}",
            )
        )

    elif hasattr(event, "sub_type") and event.sub_type == "BotOfflineEvent":  # Lagrange
        bot_id = getattr(event, "self_id", getattr(event, "user_id", 0))
        offline_message = "Bot Offline"
        source = "lagrange_event"
        logger.warning(format_plugin_event("bot_offline", f"Bot [{bot_id}] went offline, source [lagrange]"))

    if bot_id and source:
        from .bot_monitor import get_bot_nickname

        # 先尝试获取昵称，如果获取不到再检查offline_bots
        try:
            nickname = await get_bot_nickname(bot_id)
        except Exception:
            # 如果无法获取昵称，检查offline_bots中是否已有信息
            if bot_id in offline_bots and "nickname" in offline_bots[bot_id]:
                nickname = offline_bots[bot_id]["nickname"]
            else:
                nickname = "Unknown Nickname"

        # 标记离线事件防止重复处理
        offline_bots[bot_id] = {
            "nickname": nickname,
            "offline_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": source,
        }

        qq = int(bot_id)
        from pallas.api.platform import (
            close_local_bot_connection,
            mark_protocol_bot_offline,
        )

        await mark_protocol_bot_offline(qq)
        asyncio.create_task(close_local_bot_connection(qq), name=f"protocol_offline_close_ws:{qq}")

        # 发送离线通知
        await notify_bot_offline(bot_id, nickname, offline_message)


@test_mail_cmd.handle()
async def _(bot: Bot, event: MessageEvent) -> None:
    """测试邮件"""
    await handle_test_mail_command(bot, event)


@offline_mail_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()) -> None:  # noqa: B008
    """离线邮件"""
    await handle_offline_mail_command(bot, event, args)


@bot_status_cmd.handle()
async def handle_bot_status(bot: Bot, event: MessageEvent) -> None:
    """处理状态查询命令"""
    import time

    logger.info(
        f"Bot [{bot.self_id}] received a bot status query from user [{event.get_user_id()}] "
        f"in group [{getattr(event, 'group_id', None)}]"
    )
    started = time.monotonic()

    def _log_done(mode: str) -> None:
        logger.info(
            format_plugin_event(
                "status_answered",
                (
                    f"Bot status answered via [{mode}] for user [{event.get_user_id()}] "
                    f"in group [{getattr(event, 'group_id', None)}], took {(time.monotonic() - started) * 1000:.0f}ms"
                ),
            )
        )

    if isinstance(event, GroupMessageEvent):
        if not await is_command_cooldown_ready(event, "bot_status.status"):
            return
        await refresh_command_cooldown(event, "bot_status.status")

    from pallas.api.platform import (
        federate_ingress_active,
        get_federate_bot_rosters,
    )

    if should_show_federate_status(federate_active=federate_ingress_active()):
        rosters = await get_federate_bot_rosters()
        message = format_federate_status_rosters(rosters)
        _log_done("federate")
        await bot_status_cmd.finish(message or "暂无在线牛牛")

    online_bots, offline_bots_filtered = await get_bot_status_info()
    _log_done("local")
    await bot_status_cmd.finish(format_local_status(online_bots, offline_bots_filtered))


@local_bot_status_cmd.handle()
async def handle_local_bot_status(bot: Bot, event: MessageEvent) -> None:
    """处理仅本部署展示的牛牛状态。"""
    import time

    logger.info(
        f"Bot [{bot.self_id}] received a local bot status query from user [{event.get_user_id()}] "
        f"in group [{getattr(event, 'group_id', None)}]"
    )
    started = time.monotonic()
    if isinstance(event, GroupMessageEvent):
        from pallas.api.platform import claim_group_handler

        try:
            from pallas.api.platform import local_deployment_claim_plugin
        except ImportError:
            from pallas.product.community_stats.store import load_or_create_deployment_id

            claim_plugin = f"bot_status:deployment:{load_or_create_deployment_id()}"
        else:
            claim_plugin = local_deployment_claim_plugin("bot_status")
        if not await claim_group_handler(claim_plugin, event, int(bot.self_id)):
            return
        if not await is_command_cooldown_ready(event, "bot_status.status"):
            return
        await refresh_command_cooldown(event, "bot_status.status")

    online_bots, offline_bots_filtered = await get_bot_status_info()
    logger.info(
        format_plugin_event(
            "status_answered",
            (
                f"Local bot status answered for user [{event.get_user_id()}] "
                f"in group [{getattr(event, 'group_id', None)}], took {(time.monotonic() - started) * 1000:.0f}ms"
            ),
        )
    )
    await local_bot_status_cmd.finish(format_local_status(online_bots, offline_bots_filtered))


@bot_count_cmd.handle()
async def handle_bot_count(bot: Bot, event: MessageEvent) -> None:
    """处理牛牛报数命令"""
    if not isinstance(event, GroupMessageEvent):
        await bot_count_cmd.finish("牛牛报数仅支持群聊中使用")

    from pallas.api.platform import federate_ingress_active

    if shard_ctx.sharding_active() or federate_ingress_active():
        from .shard_count import handle_shard_bot_count

        await handle_shard_bot_count(bot, event)
        return

    from .shard_count import start_background_bot_count

    start_background_bot_count(event.group_id, lambda: run_local_bot_count(bot, event))


async def run_local_bot_count(bot: Bot, event: GroupMessageEvent) -> None:
    """本机模式的后台报数，完成语由最后成功报数的牛牛发送。"""
    group_bot_ids = await list_connected_bots_in_group(event.group_id)
    if not group_bot_ids:
        return

    if not await is_command_cooldown_ready(event, "bot_status.count"):
        return
    await refresh_command_cooldown(event, "bot_status.count")
    logger.info(
        format_plugin_event(
            "count_started",
            f"Bot count requested in group [{event.group_id}] by [{event.user_id}], "
            f"{len(group_bot_ids)} bots participate",
        )
    )

    seed_text = f"{datetime.now().strftime('%Y-%m-%d')}:{event.group_id}"
    random.Random(seed_text).shuffle(group_bot_ids)
    failed_bots: list[int] = []
    last_reporting_bot: Bot | None = None
    current_bots = get_bots()

    for index, bot_id in enumerate(group_bot_ids, start=1):
        bot_instance = current_bots[str(bot_id)]
        try:
            await bot_instance.send_group_msg(group_id=event.group_id, message=str(f"牛牛{index}号报到！"))
            last_reporting_bot = bot_instance
            await asyncio.sleep(0.3)
        except Exception as e:
            logger.warning(
                format_plugin_event(
                    "count_send_failed",
                    f"Bot [{bot_id}] failed to send the count report in group [{event.group_id}]: {e}",
                )
            )
            failed_bots.append(bot_id)

    if failed_bots:
        online_bots, _ = await get_bot_status_info()
        failed_text = "、".join(online_bots.get(bot_id, str(bot_id)) for bot_id in failed_bots)
        completion = f"报数完成，以下牛牛没能报数：{failed_text}"
    else:
        completion = "牛牛们报数完毕！"

    sender = last_reporting_bot or bot
    try:
        await sender.send_group_msg(group_id=event.group_id, message=completion)
    except Exception as e:
        logger.warning(
            format_plugin_event(
                "count_done_send_failed",
                f"Bot count completion send failed in group [{event.group_id}]: {e}",
            )
        )
    logger.info(
        format_plugin_event(
            "count_done",
            f"Bot count finished in group [{event.group_id}]",
        )
    )
