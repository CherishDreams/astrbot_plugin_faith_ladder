"""
祷词触发。

实现体所在模块：`@filter.command` 装饰器与指令注册保留在 main.py。
AstrBot 只扫描插件类自身的方法来注册指令，装饰器放进 mixin 会被沿 MRO
重复扫到，导致重复注册并中断后续指令的注册（约定见 commands/__init__.py）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Tuple

if TYPE_CHECKING:
    from astrbot.api.event import AstrMessageEvent

from astrbot_plugin_faith_ladder import constants
from astrbot_plugin_faith_ladder.text_utils import PRAYER_NORMALIZE_RE
from astrbot_plugin_faith_ladder.message_formatter import format_prayer_trigger
from astrbot_plugin_faith_ladder.messages import CMD_NAMES, GOD_PRAISE
from astrbot_plugin_faith_ladder.models import VALID_CLASSES
from astrbot_plugin_faith_ladder.prayer_messages import PRAYER_TEXTS
try:
    from astrbot.api import logger
except ImportError:  # 无 AstrBot 环境（如跑测试）时退回标准库日志
    import logging
    logger = logging.getLogger(__name__)


class PrayerCommandsMixin:
    """祷词触发。"""

    async def _prayer_message_impl(self, event: "AstrMessageEvent"):
        """监听所有消息，检测祷词触发。（注册在 main.py）"""
        logger.debug(f"[PrayerTrigger] Message received: {event.message_str}")

        # 1. 快速过滤：必须是群消息（非私聊）
        if not hasattr(event.message_obj, 'group_id') or not event.message_obj.group_id:
            logger.debug("[PrayerTrigger] Not a group message")
            return

        group_id = self._get_group_id(event)
        logger.debug(f"[PrayerTrigger] Group: {group_id}")

        # 2. 快速过滤：群是否在配置列表中
        trigger_groups = self._cfg("prayer_trigger_groups")
        logger.debug(f"[PrayerTrigger] Trigger groups: {trigger_groups}")
        if group_id not in trigger_groups:
            logger.debug(f"[PrayerTrigger] Group {group_id} not in trigger list")
            return

        # 3. 获取消息纯文本
        text = event.message_str
        if not text:
            return

        # 4. 快速过滤：不是命令才处理（避免与命令冲突）
        if self._is_command_message(text):
            return

        # 5. 快速长度预过滤（含标点空格，祷词 8 字 + 最多 12 个标点 = 20）
        text_len = len(text)
        if text_len < 8 or text_len > 20:
            logger.debug(f"[PrayerTrigger] Length pre-filter: {text_len} chars, skipped")
            return

        # 6. 快速汉字计数（恰好 8 个汉字才继续）
        if self._quick_chinese_count(text) != 8:
            logger.debug("[PrayerTrigger] Chinese count != 8, skipped")
            return

        # 7. 现在才做完整归一化（仅对潜在祷词消息）
        normalized = self._normalize_prayer_text(text)
        if not normalized:
            return

        # 8. 快速匹配：是否匹配任何祷词（缓存查找，O(1)）
        matched_faith = self._prayer_cache.get(normalized)
        logger.debug(f"[PrayerTrigger] Matched faith: {matched_faith}, cache size: {len(self._prayer_cache)}")
        if not matched_faith:
            logger.debug("[PrayerTrigger] No prayer match")
            return

        # 8.5 过闸门（群访问控制/功能开关/状态阻断）。
        # 放在这里而不是函数开头：本实现体监听的是**所有**消息，闸门里的状态判定
        # 要查一次数据库，放在最前面会让每条闲聊都多打一次 DB；放在祷词命中之后，
        # 只有真正的祷词消息才会触发查询。
        blocked, gate_msg = await self._gate(event, "prayer")
        if blocked:
            if gate_msg:
                yield event.plain_result(gate_msg)
            return

        # 8.6 诸神（诸神列表成员）发送命中**自己信仰**的祷词：只回一句赞美。
        #
        # 位置：放在闸门之后（群访问控制/功能开关/状态阻断对诸神同样生效），
        # 放在身份解析之前——诸神按约定不是玩家（与玩家是不同的 QQ），走到第 9 步
        # 只会因为查不到玩家记录而被静默丢弃，这里顺带省下那次解析。
        # 口径：严格只认诸神列表（超管与群角色都不算），且只认自己的信仰——
        # 无信仰不触发，祈祷别的信仰也不触发。不计分、不写今日记录、不限次数
        # （与玩家「每天一次」无关；玩家流程一个字都没动）。
        sender_id = str(event.get_sender_id())
        if await self.db_manager.is_whitelisted(sender_id):
            god_faith = await self._get_god_faith(sender_id)
            if god_faith and god_faith == matched_faith:
                yield event.plain_result(GOD_PRAISE.format(faith=god_faith))
                event.stop_event()
                return

        # 9. 现在才解析玩家身份（昂贵操作，仅对潜在祷词消息执行）
        player = await self._resolve_self_player_lenient(event)
        logger.debug(f"[PrayerTrigger] Player resolved: {player.player_name if player else None}, specific_faith: {player.specific_faith if player else None}")
        if not player:
            logger.debug("[PrayerTrigger] Player not found")
            return

        # 10. 只在字段缺失时才获取名片补全
        card = ""
        if not player.specific_faith or not player.class_:
            try:
                member_info = await event.bot.get_group_member_info(group_id=int(group_id), user_id=int(sender_id))
                card = member_info.get("card", "") or member_info.get("nickname", "")
            except Exception as e:
                logger.debug(f"[PrayerTrigger] Failed to get member info: {e}")

        # 补全具体信仰
        if not player.specific_faith and card:
            sf = self._extract_specific_faith(card)
            if sf:
                await self.db_manager.set_player_specific_faith(group_id, player.player_id, sf)
                # 同步内存对象：下面马上要用它判断"有无具体信仰"，
                # 不同步的话本次祷词会被当成无信仰直接丢弃，只能等下一次触发
                player.specific_faith = sf
                logger.info(f"[PrayerTrigger] 补全信仰: {player.player_name} ← {sf}")

        # 补全职业（从名片中提取职业关键词）
        if not player.class_ and card:
            for word in self._extract_card_words(card):
                if word in VALID_CLASSES:
                    # 不要用 `player.faith or ""`：命途为空时会把空串写进命途列，
                    # 使玩家从"未设定命途"变成"命途为空字符串"
                    await self.db_manager.set_player_class(
                        group_id, player.player_id, word, player.faith
                    )
                    player.class_ = word
                    # 榜单会显示职业，回填后必须失效缓存（缓存默认 120 秒）
                    self.ladder_service.invalidate_leaderboard_cache(group_id)
                    logger.info(f"[PrayerTrigger] 补全职业: {player.player_name} ← {word}")
                    break
                # 检查具体职业（按长度降序匹配，避免短职业名抢先命中）
                for specific_name, (sf, sp, sc) in self._sorted_specific_classes:
                    if word == specific_name or word.startswith(specific_name):
                        await self.db_manager.set_player_class(group_id, player.player_id, sc, sp)
                        player.class_ = sc
                        # 同上：榜单会显示职业
                        self.ladder_service.invalidate_leaderboard_cache(group_id)
                        if not player.specific_faith:
                            await self.db_manager.set_player_specific_faith(group_id, player.player_id, sf)
                            # 同步内存对象，否则下面的"无具体信仰"判断会把本次触发丢掉
                            player.specific_faith = sf
                        logger.info(f"[PrayerTrigger] 补全职业: {player.player_name} ← {sc}（{sf}）")
                        break
                else:
                    continue
                break

        # 说明：这里刻意**不**自动绑定 QQ。
        # 身份可能来自"名片回退"（_resolve_self_player_lenient），而名片是玩家可自行
        # 修改的弱身份：若在回退路径上自动绑定，任何人把名片改成他人名字发一次祷词，
        # 就能永久抢占对方的 QQ 绑定，之后可用「赠送道具」取走其库存。
        # 绑定只能在强身份路径上进行（录入玩家 @用户 / 信仰注册 / 绑定QQ）。

        # 检查具体信仰是否补全成功
        if not player.specific_faith:
            logger.debug("[PrayerTrigger] Player has no specific faith, skipping")
            return

        # 11. 检查今日是否已触发（DB 查询）
        if await self.db_manager.has_prayer_hit_today(group_id, player.player_id):
            return

        # 12. 随机打分（区间来自配置，见 _resolve_prayer_delta_range）
        import random
        faith_matches = player.specific_faith == matched_faith
        score_min, score_max = self._resolve_prayer_delta_range(faith_matches)
        display_delta = random.randint(score_min, score_max)
        # 大成功：正好落在区间上限。区间退化成单个值（固定分值）时不算，那只是"每次都一样"
        is_crit = faith_matches and score_max > score_min and display_delta == score_max

        # 打分开关：默认关闭时只做氛围互动，展示随机结果但不改动实际分数
        score_enabled = self._cfg("prayer_score_enabled")
        db_delta = display_delta if score_enabled else 0

        # 13. 记录今日已触发（DB 写入本次实际生效的分值）
        recorded = await self.db_manager.record_prayer_hit(group_id, player.player_id, db_delta)
        if not recorded:
            return  # 并发情况，已被其他请求抢先

        # 13.5 连续天数（含今天，今天这条刚写入）
        streak = await self.db_manager.get_prayer_streak(group_id, player.player_id)

        # 14. 加分（仅开关打开且分值非 0 时）
        if db_delta != 0:
            ok, _ = await self.ladder_service.add_score(
                group_id, player.player_id, player.player_name,
                ladder_delta=0, pilgrimage_delta=db_delta,
                operator_id="prayer_trigger",
                reason="祷词触发"
            )
            if not ok:
                return

        # 15. 回复群消息 + 阻止 AI 也响应祷词（显示随机结果）
        msg = format_prayer_trigger(
            player.player_name, player.specific_faith, matched_faith, display_delta, self.config,
            crit=is_crit, streak=streak,
        )
        yield event.plain_result(msg)
        event.stop_event()

    def _build_prayer_cache(self):
        """构建祷词缓存：{归一化祷词: 具体信仰名} 与指令前缀集合。

        3.10.1 起祷词原文与指令名都是代码常量，初始化时构建一次即可；
        不再随 WebUI 配置变化重建。
        """
        self._prayer_cache = {}
        for faith, prayers in PRAYER_TEXTS.items():
            if not prayers:
                logger.warning(f"[PrayerTrigger] {faith} 的祷词为空，该信仰无法触发")
            for prayer in prayers:
                normalized = self._normalize_prayer_text(prayer)
                if not normalized:
                    continue
                previous = self._prayer_cache.get(normalized)
                if previous and previous != faith:
                    # 归一化后撞车时后写者覆盖前者，只在这里告警一次。
                    logger.warning(
                        f"[PrayerTrigger] 祷词「{normalized}」同时配给了 {previous} 与 {faith}，"
                        f"{faith} 生效，{previous} 将无法触发"
                    )
                self._prayer_cache[normalized] = faith

        self._command_prefixes = {name for name in CMD_NAMES.values() if name}

    def _normalize_prayer_text(self, text: str) -> str:
        """去除所有标点和空格，仅保留中文字符和字母数字。"""
        return PRAYER_NORMALIZE_RE.sub('', text).strip()

    def _resolve_prayer_delta_range(self, faith_matches: bool) -> Tuple[int, int]:
        """祷词的分值区间（闭区间）：命中自己信仰与渎神各一对，固定为代码常量。"""
        if faith_matches:
            lo, hi = constants.PRAYER_SCORE_MIN, constants.PRAYER_SCORE_MAX
        else:
            lo, hi = constants.PRAYER_BLASPHEMY_SCORE_MIN, constants.PRAYER_BLASPHEMY_SCORE_MAX
        return (hi, lo) if lo > hi else (lo, hi)

    def _is_command_message(self, text: str) -> bool:
        """检查消息是否以已注册的命令前缀开头。"""
        text_stripped = text.strip()
        return any(text_stripped.startswith(prefix) for prefix in self._command_prefixes if prefix)

    def _quick_chinese_count(self, text: str) -> int:
        """快速统计汉字数量（不做完整归一化）。"""
        return sum(1 for c in text if '一' <= c <= '鿿')
