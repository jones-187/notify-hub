"""公网入口的 ASGI 应用：只挂 MCP。

令牌由 SDK 自带的 token_verifier 校验；内网接口不在这里注册。
"""

import secrets
from typing import Annotated

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from notify_hub.messaging import send_now
from notify_hub.paths import normalize_prefix
from notify_hub.store import (
    format_shanghai,
    message_summary,
    parse_scheduled_at,
    utc_now,
)

# 工具与字段说明一律**中英双语、英文在前**。理由：客户端的工具检索索引不切分中文，只写中文时
# 这个服务在 agent 侧完全搜不到（实测 pi 的 searchTools：中文查询 0 命中，说明正文里的英文词能命中）。
# 见 docs/adr/0006-bilingual-tool-descriptions.md。
TITLE = Annotated[str, Field(description="Notification title, plain text. 消息标题，纯文本。")]
BODY = Annotated[str, Field(description="Notification body, plain text. 消息正文，纯文本。")]
SCHEDULED_AT = Annotated[
    str,
    Field(
        description=(
            "发送时间，必须带时区的 RFC3339 字符串，例如 "
            '\"2026-10-13T08:00:00+08:00\"（即 2026 年 10 月 13 日 上午 8 点）。'
            "时区固定按 Asia/Shanghai（UTC+8）理解，也接受其它偏移量，"
            '例如 "2026-10-13T00:00:00Z" 或 "2026-10-12T16:00:00-08:00"。'
            "不能省略时区，不能写“明天早上八点”这类自然语言。"
            "发送时间落在过去时本工具返回错误，不会改成立刻发送。"
        )
    ),
]

MESSAGE_ID = Annotated[
    int,
    Field(
        description=(
            "消息编号，来自 send_message / schedule_message 的返回，"
            "或 list_messages 里某条消息的 id。"
        )
    ),
]

PUSH_SCOPE = Annotated[
    str | None,
    Field(
        description=(
            "Optional push scope, for example \"work\" to send only to the "
            "work scope channels. If omitted, uses the MCP client's configured "
            "default scope from request header X-Notify-Default-Scope, or the "
            "default \"life\" scope when that header is not set. "
            "可选推送范围，例如 \"work\" 只发 work 范围的通道；省略时优先用请求头 "
            "X-Notify-Default-Scope 配置的默认范围，没配时发默认的 life 范围。"
            "范围不存在、为空、类型不对或范围内没有启用通道时返回错误，不写消息记录。"
        )
    ),
]

# 每个终端在自己的 MCP 客户端配置里加这个请求头，就能设置该终端的默认 scope。
DEFAULT_SCOPE_HEADER = "x-notify-default-scope"

# 静态共享令牌没有 OAuth 授权服务器；issuer_url 是 SDK 必填，这里给占位值。
# resource_server_url 固定为 None：一旦给它非空值，SDK 就会自动注册一个免令牌的
# OAuth 发现端点 /.well-known/oauth-protected-resource/mcp，多出规格没要求的公网暴露面。
ISSUER_URL = "https://notify-hub.invalid"
SCOPE = "notify"


class StaticTokenVerifier:
    """整服务共用一个 bearer 令牌。"""

    def __init__(self, token):
        self._token = token

    async def verify_token(self, token):
        if not secrets.compare_digest(token, self._token):
            return None
        return AccessToken(token=token, client_id="notify-hub", scopes=[SCOPE])


def _parse_or_tool_error(scheduled_at):
    """时间写得不对时，把错误原文交给调用方，不猜测、不改写成“现在”。"""
    try:
        return parse_scheduled_at(scheduled_at)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _effective_scope(ctx, explicit_scope):
    """显式传的 scope 优先；否则读本终端配置的默认 scope 请求头。

    没配请求头返回 None，走原来的 life 兜底；配了但为空直接报错，绝不静默退回 life。
    """
    if explicit_scope is not None:
        return explicit_scope
    headers = ctx.headers
    if headers is None:
        return None
    raw = headers.get(DEFAULT_SCOPE_HEADER)
    if raw is None:
        return None
    target = raw.strip()
    if not target:
        raise ToolError("X-Notify-Default-Scope 不能为空")
    return target


def create_public_app(
    *, store, forwarder, token, now=utc_now, path_prefix=""
):
    """构建公网端口的应用。

    store：排期层的数据存储。
    forwarder：转发层出口。
    token：bearer 令牌。
    now：取“现在”的函数，测试注入假的以判断时间是否落在过去。
    path_prefix：路径前缀（见 paths.normalize_prefix）。空则路径就是 /mcp。
    """
    mcp = MCPServer(
        "notify-hub",
        token_verifier=StaticTokenVerifier(token),
        auth=AuthSettings(
            issuer_url=ISSUER_URL,
            resource_server_url=None,
            required_scopes=[SCOPE],
            validate_token_resource=False,
        ),
    )

    @mcp.tool()
    async def send_message(
        title: TITLE, body: BODY, ctx: Context, scope: PUSH_SCOPE = None
    ) -> dict:
        """Send a notification or reminder now.

        立刻发送一条消息，不排期。不传 scope 时优先用本终端 MCP 请求头
        X-Notify-Default-Scope 配置的默认推送范围，没配时发默认 life（存量通道）；
        可传 scope 指定范围，例如 scope="work" 只发 work 范围的公司企微通道。
        范围不存在或没有启用通道时返回错误。

        返回 {"id": 消息编号}。
        """
        scope = _effective_scope(ctx, scope)
        try:
            sent = await send_now(store, forwarder, title, body, scope=scope)
        except ValueError as error:
            raise ToolError(str(error)) from None
        return {"id": sent.id}

    @mcp.tool()
    async def schedule_message(
        title: TITLE,
        body: BODY,
        scheduled_at: SCHEDULED_AT,
        ctx: Context,
        scope: PUSH_SCOPE = None,
    ) -> dict:
        """Schedule a notification or reminder to be sent at a later time.

        排期一条消息，到 scheduled_at 指定的绝对时间才发送。不传 scope 时优先用本终端
        MCP 请求头 X-Notify-Default-Scope 配置的默认推送范围，没配时发默认 life（存量通道）；
        可传 scope 指定范围，例如 scope="work" 只发 work 范围的公司企微通道。
        排期时就把范围解析成具体通道编号保存，之后调整范围不影响已排期的消息。

        排期跨度没有上限，服务重启后仍然有效。
        返回 {"id": 消息编号, "scheduled_at": 按 Asia/Shanghai 回显的发送时间}。
        """
        scheduled = _parse_or_tool_error(scheduled_at)
        current = now()
        if scheduled < current:
            raise ToolError(
                f"发送时间落在过去：{format_shanghai(scheduled)}"
                f"，当前时间：{format_shanghai(current)}"
            )
        scope = _effective_scope(ctx, scope)
        try:
            selected = store.resolve_scope(scope)
        except ValueError as error:
            raise ToolError(str(error)) from None
        message_id = store.schedule_message(
            title, body, [c.id for c in selected], scheduled
        )
        return {"id": message_id, "scheduled_at": format_shanghai(scheduled)}

    @mcp.tool()
    async def list_messages() -> dict:
        """List notifications that are still pending or were recently sent.

        列出还没发的消息和最近已发的消息，最多各 50 条。

        每条含编号 id、发送时间（按 Asia/Shanghai 呈现）、标题、正文 body、状态。
        失败的消息还带 last_error，写明失败原因（例如某个通道发送失败）。
        未发的消息在前（发送时间由早到晚），最近已发的在后（由新到旧）。
        用返回的 id 可以调 cancel_message 取消一条未发的消息。
        """
        return {
            "messages": [message_summary(m) for m in store.list_messages()]
        }

    @mcp.tool()
    async def cancel_message(message_id: MESSAGE_ID) -> dict:
        """Cancel a notification that has not been sent yet.

        取消一条还没发出去的消息（状态变成“已取消”），返回是否成功。

        message_id 来自 send_message / schedule_message 的返回或 list_messages 的 id。
        只有“未发”的消息能取消；编号不存在，或消息已经发出、已经取消、发送失败时
        本工具返回错误，不会静默成功。取消不删行，消息仍留在列表里。
        """
        message, cancelled = store.cancel_message(message_id)
        if message is None:
            raise ToolError(f"编号 {message_id} 的消息不存在")
        if not cancelled:
            raise ToolError(
                f"编号 {message_id} 的消息状态是“{message.status}”，"
                "只有“未发”的消息才能取消"
            )
        return {"id": message.id, "status": message.status}

    return mcp.streamable_http_app(
        streamable_http_path=f"{normalize_prefix(path_prefix)}/mcp", host="0.0.0.0"
    )
