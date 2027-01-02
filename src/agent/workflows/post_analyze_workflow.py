# -*- coding: utf-8 -*-
"""
PostAnalyzeWorkflow-后处理分析 Workflow

总结对话，更新用户 / 角色记忆

V2 重构：
- 新增 FutureResponse 处理：未来消息规划，从 ChatWorkflow 移入
- 基于完整对话结果（包括角色回复）进行分析，数据更准确

V2.5 更新：
- 新增 character_info 更新：CharacterPurpose → shortterm_purpose, CharacterAttitude → attitude
- 新增 user_info 更新：UserRealName → realname, UserHobbyName → hobbyname, UserDescription → description
- 更新关系描述：RelationDescription → description
- 修复了 PostAnalyze 输出字段与 relation 存储字段之间的映射缺失问题

V2.8 更新：
- 新增 RelationDescription 压缩机制：当描述超过阈值时，调用 LLM 进行摘要压缩

V2.11 更新：
- 解耦 FutureResponse：当本轮已创建定时提醒时，跳过 FutureResponse 的 prompt 和处理
- 新增 get_post_analyze_prompt 动态生成 prompt，减少不必要的 token 消耗

Requirements: 5.3
"""

import asyncio
import logging
from typing import Any, Dict, Optional

from agent.agents import post_analyze_agent
from agent.model_config import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_EXTRA_BODY,
    DEEPSEEK_MODEL_ID,
)
from agent.services.fact_envelope import reminder_write_failed
from agent.utils.usage_tracker import usage_tracker
from agent.prompt.chat_contextprompt import (
    CONTEXTPROMPT_人物资料,
    CONTEXTPROMPT_当前的人物关系,
    CONTEXTPROMPT_时间,
    CONTEXTPROMPT_最新聊天消息_双方,
    CONTEXTPROMPT_用户资料,
)
from agent.prompt.chat_taskprompt import (
    TASKPROMPT_总结,
    get_post_analyze_prompt,
)
from util.embedding_util import upsert_one
from util.time_util import str2timestamp

logger = logging.getLogger(__name__)


class PostAnalyzeWorkflow:
    """
     后处理 Workflow：总结对话，更新记忆

     注意：这是自定义 Workflow 类，不继承 Agno Workflow.

     执行流程：
     1. 渲染 user prompt（包含最新聊天消息和回复）
     2. 调用 PostAnalyzeAgent 进行后处理分析
     3. 返回分析结果（用于更新用户/角色记忆）

     输入：
    -session_state["MultiModalResponses"]-来自 ChatWorkflow 的回复
    -session_state["context_retrieve"]-来自 PrepareWorkflow

     输出：
    -CharacterPublicSettings-角色公开设定更新
    -CharacterPrivateSettings-角色私有设定更新
    -UserSettings-用户资料更新
    -UserRealName-用户真名
    -RelationDescription-关系描述更新

     V2.11 更新：
    -支持动态跳过 FutureResponse（当 reminder_created_with_time=True 时）
    """

    userp_template_prefix = (
        TASKPROMPT_总结
        + CONTEXTPROMPT_时间
        + CONTEXTPROMPT_人物资料
        + CONTEXTPROMPT_用户资料
        + CONTEXTPROMPT_当前的人物关系
        + CONTEXTPROMPT_最新聊天消息_双方
    )

    @staticmethod
    def _skip_future_response(state: Dict[str, Any]) -> bool:
        tool = state.get("tool_execution_context") or {}
        details = tool.get("details") or {}
        results = details.get("batch_facts") or [details.get("facts")]
        return bool(
            state.get("reminder_created_with_time")
            or reminder_write_failed(state)
            or any(
                facts
                and facts.get("action") == "create"
                and (
                    facts.get("status") == "ok"
                    or facts.get("noop_kind") == "duplicate"
                )
                and any(
                    item.get("when") is not None for item in facts.get("items") or []
                )
                for facts in results
            )
        )

    def _build_userp_template(self, session_state: Dict[str, Any]) -> str:
        """
        V2.11 新增：动态构建 user prompt 模板

        根据 session_state 中的标志决定是否包含 FutureResponse 部分

        Args:
            session_state: 会话状态

        Returns:
            组装后的 prompt 模板
        """
        return self.userp_template_prefix + get_post_analyze_prompt(
            self._skip_future_response(session_state)
        )

    async def run(
        self, session_state: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        异步执行后处理分析

        V2 重构：新增 FutureResponse 处理
        V2.11 更新：支持动态跳过 FutureResponse prompt

        Args:
            session_state: 上下文状态（需包含 MultiModalResponses）

        Returns:
            分析结果字典
        """
        session_state = session_state or {}

        if "MultiModalResponses" not in session_state:
            session_state["MultiModalResponses"] = []

        multimodal_str = self._format_multimodal_responses(
            session_state.get("MultiModalResponses", [])
        )
        session_state["MultiModalResponses"] = multimodal_str

        dynamic_template = self._build_userp_template(session_state)

        try:
            rendered_userp = self._render_template(dynamic_template, session_state)
        except Exception as e:
            logger.warning(f"User prompt 渲染失败: {e}")
            rendered_userp = "请分析本次对话"

        logger.debug(
            f"[PostAnalyzeWorkflow] PostAnalyzeAgent LLM INPUT (len={len(rendered_userp)}):\n{'='*50}\n{rendered_userp}\n{'='*50}"
        )

        try:
            response = await post_analyze_agent.arun(
                input=rendered_userp, session_state=session_state
            )

            if response and hasattr(response, "metrics"):
                usage_tracker.record_from_metrics(
                    agent_name="PostAnalyzeAgent",
                    metrics=response.metrics,
                    user_id=str(session_state.get("user", {}).get("_id", "")),
                    session_id=session_state.get("conversation_id"),
                    workflow_name="PostAnalyzeWorkflow",
                )

            content = self._extract_content(response)
            logger.info("PostAnalyzeAgent 执行完成")


            self._handle_future_response(content, session_state)

            self._handle_character_info_update(content, session_state)

            self._handle_user_info_update(content, session_state)

            self._handle_relationship_update(content, session_state)

            self._handle_style_directives(content, session_state)

            await asyncio.to_thread(self._handle_memory_update, content, session_state)

        except Exception as e:
            logger.error(f"PostAnalyzeAgent 执行失败: {e}")
            content = self._get_default_content()

        return content

    MAX_PROACTIVE_TIMES = 2

    def _handle_future_response(self, content: Dict, session_state: Dict) -> None:
        """
         处理未来消息规划（V2 新增，从 ChatWorkflow 移入）

         V2.11 更新：
        -新增 reminder_created_with_time 检查，避免与 reminder 系统重复设置定时提醒

         V2.12 更新：
        -新增 MAX_PROACTIVE_TIMES 检查，防止主动消息重复触发
        -当 message_source=future 且 proactive_times >= MAX_PROACTIVE_TIMES 时，跳过设置

         Args:
             content: PostAnalyze 返回的内容
             session_state: 会话状态
        """
        if self._skip_future_response(session_state):
            logger.info("[FutureResponse] 本轮提醒已有明确执行结果，跳过新规划")
            return

        conversation = session_state.get("conversation", {})
        conversation_info = conversation.get("conversation_info", {})
        future_info = conversation_info.get("future", {})

        if "proactive_times" not in future_info:
            future_info["proactive_times"] = 0

        message_source = session_state.get("message_source", "user")
        current_proactive_times = future_info.get("proactive_times", 0)

        if (
            message_source in ("future", "reminder")
            and current_proactive_times >= self.MAX_PROACTIVE_TIMES
        ):
            logger.info(
                f"[FutureResponse] 主动消息已达上限 ({current_proactive_times}/{self.MAX_PROACTIVE_TIMES})，设置为过期状态"
            )
            future_info["status"] = "expired"
            future_info["timestamp"] = None
            future_info["action"] = None
            if "future" not in conversation_info:
                conversation_info["future"] = {}
            conversation_info["future"] = future_info
            return

        future_resp = content.get("FutureResponse", {})
        if isinstance(future_resp, str):
            try:
                import json

                future_resp = json.loads(future_resp)
            except Exception:
                future_resp = {}

        future_time_str = future_resp.get("FutureResponseTime", "")
        future_action = future_resp.get("FutureResponseAction", "无")

        user_timezone = session_state.get("user", {}).get("timezone")
        if future_time_str and future_action and future_action != "无":
            parsed_ts = str2timestamp(future_time_str, tz=user_timezone)
            if parsed_ts is None:
                logger.warning(
                    f"[FutureResponse] 无法解析时间字符串，跳过僵尸写入: {future_time_str!r}"
                )
                future_info["timestamp"] = None
                future_info["action"] = None
                future_info["status"] = "expired"
                conversation_info["future"] = future_info
                return

            from datetime import datetime as _dt, timedelta as _td
            from util.timezone_util import resolve_tz as _resolve_tz

            zone = _resolve_tz(user_timezone)
            local_dt = _dt.fromtimestamp(parsed_ts, zone)
            if local_dt.hour >= 22:
                local_dt = (local_dt + _td(days=1)).replace(
                    hour=8, minute=0, second=0, microsecond=0
                )
                parsed_ts = int(local_dt.timestamp())
                logger.info(
                    f"[FutureResponse] 命中免打扰时段，顺延至次日 08:00: {local_dt.isoformat()}"
                )
            elif local_dt.hour < 8:
                local_dt = local_dt.replace(hour=8, minute=0, second=0, microsecond=0)
                parsed_ts = int(local_dt.timestamp())
                logger.info(
                    f"[FutureResponse] 命中免打扰时段，顺延至当日 08:00: {local_dt.isoformat()}"
                )

            future_info["timestamp"] = parsed_ts
            future_info["action"] = future_action

            if message_source == "user":
                future_info["proactive_times"] = 0
                future_info["status"] = "pending"
            else:
                new_proactive_times = current_proactive_times + 1
                future_info["proactive_times"] = new_proactive_times

                if new_proactive_times >= self.MAX_PROACTIVE_TIMES:
                    future_info["status"] = "expired"
                    future_info["timestamp"] = None
                    future_info["action"] = None
                    logger.info(
                        f"[FutureResponse] 主动消息达到上限 ({new_proactive_times}/{self.MAX_PROACTIVE_TIMES})，设置为过期状态"
                    )
                else:
                    logger.info(
                        f"设置未来消息规划: time={future_time_str}, action={future_action}, proactive_times={new_proactive_times}"
                    )
        else:
            future_info["timestamp"] = None
            future_info["action"] = None
            logger.info("未设置未来消息规划")

        if "future" not in conversation_info:
            conversation_info["future"] = {}
        conversation_info["future"] = future_info

    STYLE_DIRECTIVES_MAX = 5

    def _handle_style_directives(self, content: Dict, session_state: Dict) -> None:
        """把"用户要求你怎么说话"存进确定性槽位。

        与 UserDescription 的区别是主语：那条记的是"用户是个什么样的人"，
        这条记的是"用户命令角色改成什么样"。Z 那次两者被混成了一条，
        结果指令被记成了观察，attitude 里的"宠溺"一个字没动。
        """
        directive = str(content.get("UserStyleDirective", "无") or "无").strip()
        if not directive or directive == "无":
            return

        if (
            "relation" not in session_state
            or "character_info" not in session_state["relation"]
        ):
            return

        char_info = session_state["relation"]["character_info"]
        directives = list(char_info.get("style_directives") or [])

        if directive in directives:
            directives.remove(directive)

        directives.append(directive)
        char_info["style_directives"] = directives[-self.STYLE_DIRECTIVES_MAX :]
        logger.info(f"[风格要求] 记下：{directive}")

    MEMORY_FIELD_TYPES = (
        ("CharacterPublicSettings", "character_private"),
        ("CharacterPrivateSettings", "character_private"),
        ("UserSettings", "user"),
        ("CharacterKnowledges", "character_knowledge"),
    )

    @staticmethod
    def _split_memory_items(raw: str):
        """把一个字段里的多条信息拆开。prompt 教的是 '<换行>'，schema 写的是换行，
        两种都认。"""
        for chunk in str(raw).replace("<换行>", "\n").split("\n"):
            chunk = chunk.strip()
            if chunk:
                yield chunk

    def _handle_memory_update(self, content: Dict, session_state: Dict) -> None:
        """把设定类结论写回向量库（agno 迁移时漏端的那一半）。

        同步实现，调用方用线程跑——upsert_one 每条要发两次 embedding 请求，
        直接 await 会堵住事件循环上其他会话。
        """
        user_id = str((session_state.get("user") or {}).get("_id") or "")
        character_id = str((session_state.get("character") or {}).get("_id") or "")

        if not user_id or not character_id:
            logger.warning(
                f"[记忆更新] 缺少 uid/cid（uid={user_id!r} cid={character_id!r}），跳过写入"
            )
            return

        written = 0
        for field, memory_type in self.MEMORY_FIELD_TYPES:
            raw = content.get(field, "无")
            if not raw or raw == "无":
                continue

            for item in self._split_memory_items(raw):
                key, sep, value = item.partition("：")
                if not sep:
                    key, sep, value = item.partition(":")
                key = key.strip()
                value = value.strip()
                if not key or not value:
                    logger.debug(
                        f"[记忆更新] {field} 的一条不是 key：value，跳过：{item[:40]}"
                    )
                    continue

                try:
                    upsert_one(
                        key,
                        value,
                        {
                            "type": memory_type,
                            "cid": character_id,
                            "uid": user_id,
                            "url": None,
                            "file": None,
                        },
                    )
                    written += 1
                except Exception as e:
                    logger.warning(f"[记忆更新] 写入失败（{memory_type}/{key}）：{e}")

        if written:
            logger.info(f"[记忆更新] 写入 {written} 条设定记忆")

    def _handle_character_info_update(self, content: Dict, session_state: Dict) -> None:
        """
         处理角色信息更新（V2.5 新增）

         将 PostAnalyze 输出的字段映射到 relation.character_info：
        -CharacterLongtermPurpose → longterm_purpose
        -CharacterPurpose → shortterm_purpose
        -CharacterAttitude → attitude

         Args:
             content: PostAnalyze 返回的内容
             session_state: 会话状态
        """
        if (
            "relation" not in session_state
            or "character_info" not in session_state["relation"]
        ):
            return

        char_info = session_state["relation"]["character_info"]

        character_longterm_purpose = content.get("CharacterLongtermPurpose", "")
        if character_longterm_purpose and character_longterm_purpose != "无":
            char_info["longterm_purpose"] = character_longterm_purpose
            logger.info(f"[角色信息更新] 长期目标: {character_longterm_purpose}")

        character_purpose = content.get("CharacterPurpose", "")
        if character_purpose and character_purpose != "无":
            char_info["shortterm_purpose"] = character_purpose
            logger.info(f"[角色信息更新] 短期目标: {character_purpose}")

        character_attitude = content.get("CharacterAttitude", "")
        if character_attitude and character_attitude != "无":
            char_info["attitude"] = character_attitude
            logger.info(f"[角色信息更新] 态度: {character_attitude}")

    def _handle_user_info_update(self, content: Dict, session_state: Dict) -> None:
        """
        处理用户信息更新（V2.5 新增）

        将 PostAnalyze 输出的 UserRealName、UserHobbyName、UserDescription
        映射到 relation.user_info

        Args:
            content: PostAnalyze 返回的内容
            session_state: 会话状态
        """
        if (
            "relation" not in session_state
            or "user_info" not in session_state["relation"]
        ):
            return

        user_info = session_state["relation"]["user_info"]

        user_realname = content.get("UserRealName", "")
        if user_realname and user_realname != "无":
            user_info["realname"] = user_realname
            logger.info(f"[用户信息更新] 真名: {user_realname}")

        user_hobbyname = content.get("UserHobbyName", "")
        if user_hobbyname and user_hobbyname != "无":
            user_info["hobbyname"] = user_hobbyname
            logger.info(f"[用户信息更新] 昵称: {user_hobbyname}")

        user_description = content.get("UserDescription", "")
        if user_description and user_description != "无":
            if len(user_description) > self.USER_DESC_COMPRESS_THRESHOLD:
                logger.info(
                    f"[用户信息更新] 描述过长({len(user_description)}字)，触发压缩"
                )
                user_description = self._compress_user_description(user_description)
            user_info["description"] = user_description
            logger.info(f"[用户信息更新] 描述: {user_description[:50]}...")

    RELATION_DESC_COMPRESS_THRESHOLD = 500
    RELATION_DESC_TARGET_LENGTH = 300

    USER_DESC_COMPRESS_THRESHOLD = 800
    USER_DESC_TARGET_LENGTH = 500

    def _handle_relationship_update(self, content: Dict, session_state: Dict) -> None:
        """
        处理关系描述更新（V2.5 新增，V2.8 增加压缩机制）

        将 PostAnalyze 输出的 RelationDescription
        映射到 relation.relationship

        V2.8 更新：当 RelationDescription 超过阈值时，调用 LLM 进行摘要压缩

        Args:
            content: PostAnalyze 返回的内容
            session_state: 会话状态
        """
        if (
            "relation" not in session_state
            or "relationship" not in session_state["relation"]
        ):
            return

        relationship = session_state["relation"]["relationship"]

        relation_description = content.get("RelationDescription", "")
        if relation_description and relation_description != "无":
            if len(relation_description) > self.RELATION_DESC_COMPRESS_THRESHOLD:
                logger.info(
                    f"[关系更新] 描述过长({len(relation_description)}字)，触发压缩"
                )
                relation_description = self._compress_relation_description(
                    relation_description
                )

            relationship["description"] = relation_description
            logger.info(f"[关系更新] 描述: {relation_description[:100]}...")

    def _compress_relation_description(self, description: str) -> str:
        """
        压缩过长的关系描述（V2.8 新增）

        使用 Agno DeepSeek 模型对超长的关系描述进行摘要压缩，保留关键信息.

        Args:
            description: 原始关系描述

        Returns:
            压缩后的关系描述
        """
        return self._compress_description(
            description, self.RELATION_DESC_TARGET_LENGTH, "关系描述"
        )

    def _compress_user_description(self, description: str) -> str:
        """
        压缩过长的用户印象描述（V2.13 新增）

        使用 Agno DeepSeek 模型对超长的用户印象描述进行摘要压缩，保留关键信息.

        Args:
            description: 原始用户印象描述

        Returns:
            压缩后的用户印象描述
        """
        return self._compress_description(
            description, self.USER_DESC_TARGET_LENGTH, "用户印象描述"
        )

    def _compress_description(
        self, description: str, target_length: int, desc_type: str
    ) -> str:
        """
        通用描述压缩方法（V2.13 重构）

        使用 Agno DeepSeek 模型对超长描述进行摘要压缩，保留关键信息.

        Args:
            description: 原始描述
            target_length: 压缩后的目标长度
            desc_type: 描述类型（用于日志）

        Returns:
            压缩后的描述
        """
        try:
            from agent.runtime import Agent, DeepSeekModel

            compress_agent = Agent(
                id="description-compress-agent",
                name="DescriptionCompressAgent",
                model=DeepSeekModel(
                    id=DEEPSEEK_MODEL_ID,
                    base_url=DEEPSEEK_BASE_URL,
                    max_retries=1,
                    max_tokens=8000,
                    extra_body=DEEPSEEK_EXTRA_BODY,
                ),
                markdown=False,
            )

            compress_prompt = f"""请将以下{desc_type}压缩为不超过{target_length}字的摘要.

要求：
1. 保留核心特征和关键信息
2. 保留最重要的变化节点
3. 删除重复的"没有明显变化"、"进一步强化了"等冗余信息
4. 保留最新的状态
5. 直接输出压缩后的描述，不要添加任何解释

原始描述：
{description}"""

            response = compress_agent.run(compress_prompt)

            if response and response.content:
                compressed = str(response.content).strip()
                logger.info(
                    f"[{desc_type}压缩] {len(description)}字 -> {len(compressed)}字"
                )
                return compressed
            else:
                raise ValueError("压缩响应为空")

        except Exception as e:
            logger.warning(f"[{desc_type}压缩] 压缩失败: {e}，使用截断方式")
            return description[-target_length:]

    def _render_template(self, template: str, context: Dict[str, Any]) -> str:
        """
        渲染模板字符串

        Args:
            template: 模板字符串
            context: 上下文数据

        Returns:
            渲染后的字符串
        """
        try:
            return template.format(**context)
        except KeyError as e:
            logger.warning(f"模板渲染缺少字段: {e}")
            return template

    def _format_multimodal_responses(self, responses: list) -> str:
        """
        将 MultiModalResponses 列表格式化为字符串

        Args:
            responses: MultiModalResponses 列表

        Returns:
            格式化后的字符串
        """
        if not responses:
            return "（无回复）"

        lines = []
        for resp in responses:
            if isinstance(resp, dict):
                resp_type = resp.get("type", "text")
                content = resp.get("content", "")
                if resp_type == "text":
                    lines.append(content)
                elif resp_type == "photo":
                    lines.append(f"[发送了一张照片: {content}]")
                elif resp_type == "voice":
                    lines.append("[发送了一条语音]")
                else:
                    lines.append(str(content))
            else:
                lines.append(str(resp))

        return "\n".join(lines)

    def _extract_content(self, response) -> Dict[str, Any]:
        """
        从 Agent 响应中提取内容

        V2 重构：新增 FutureResponse 字段

        Args:
            response: Agent 响应对象

        Returns:
            提取的内容字典
        """
        if not response or not response.content:
            return self._get_default_content()

        content = response.content

        if hasattr(content, "model_dump"):
            content = content.model_dump()
        elif not isinstance(content, dict):
            return self._get_default_content()

        result = {
            "FutureResponse": content.get(
                "FutureResponse",
                {"FutureResponseTime": "", "FutureResponseAction": "无"},
            ),
            "CharacterPublicSettings": content.get("CharacterPublicSettings", "无"),
            "CharacterPrivateSettings": content.get("CharacterPrivateSettings", "无"),
            "UserSettings": content.get("UserSettings", "无"),
            "CharacterKnowledges": content.get("CharacterKnowledges", "无"),
            "UserRealName": content.get("UserRealName", "无"),
            "UserHobbyName": content.get("UserHobbyName", "无"),
            "UserDescription": content.get("UserDescription", ""),
            "UserStyleDirective": content.get("UserStyleDirective", "无"),
            "CharacterLongtermPurpose": content.get("CharacterLongtermPurpose", ""),
            "CharacterPurpose": content.get("CharacterPurpose", ""),
            "CharacterAttitude": content.get("CharacterAttitude", ""),
            "RelationDescription": content.get("RelationDescription", ""),
        }

        return result

    def _get_default_content(self) -> Dict[str, Any]:
        """获取默认的内容结构（V2：新增 FutureResponse；V2.5：新增 CharacterLongtermPurpose）"""
        return {
            "FutureResponse": {"FutureResponseTime": "", "FutureResponseAction": "无"},
            "CharacterPublicSettings": "无",
            "CharacterPrivateSettings": "无",
            "UserSettings": "无",
            "CharacterKnowledges": "无",
            "UserRealName": "无",
            "UserHobbyName": "无",
            "UserDescription": "",
            "UserStyleDirective": "无",
            "CharacterLongtermPurpose": "",
            "CharacterPurpose": "",
            "CharacterAttitude": "",
            "RelationDescription": "",
        }
