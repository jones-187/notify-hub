"""内网入口的 ASGI 应用。"""

import secrets

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from notify_hub.messaging import send_now
from notify_hub.paths import normalize_prefix
from notify_hub.channel_params import normalize_group, normalize_priority
from notify_hub.forwarder import channel_type
from notify_hub.store import DEFAULT_SCOPE, message_to_dict


class BearerAuthMiddleware:
    """校验 bearer 令牌；健康检查免令牌。"""

    def __init__(self, app, token, healthz_path="/healthz"):
        self.app = app
        self.token = token
        self.healthz_path = healthz_path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["path"] == self.healthz_path:
            return await self.app(scope, receive, send)

        headers = dict(scope["headers"])
        auth = headers.get(b"authorization", b"").decode()
        if not (auth.startswith("Bearer ") and secrets.compare_digest(auth[7:], self.token)):
            response = PlainTextResponse("unauthorized", status_code=401)
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)


def create_app(*, store, forwarder, token, path_prefix=""):
    """构建内网端口的应用。

    store：排期层的数据存储。
    forwarder：转发层出口。
    token：bearer 令牌。
    prefix：路径前缀（见 paths.normalize_prefix）。空则路径就是 /notify 等。

    请求体除 title / body 外可以带这些可选字段：

    - priority：low / normal / high / urgent（默认 normal），见 channel_params 模块；
    - scope：推送范围（默认 life，例如 work / life），决定发给哪些具体通道；
      范围不存在、为空或类型不对返回 400，不写消息记录；
    - group：Bark 通知分组，只对认这个参数的通道（Bark）生效，其它通道地址原样送出。

    响应体除了消息编号，还带 status（中文状态）与 delivered（机器判定的「发出去没有」）。
    通道失败仍然是 200：改 HTTP 语义会让现有调用方（只看状态码）误判，
    所以让调用方按 delivered 判断。
    """
    prefix = normalize_prefix(path_prefix)
    healthz_path = f"{prefix}/healthz"

    async def healthz(request):
        return PlainTextResponse("ok")

    async def messages(request):
        return JSONResponse(
            {"messages": [message_to_dict(m) for m in store.list_messages()]}
        )

    async def scopes(request):
        return JSONResponse(
            {
                "default_scope": DEFAULT_SCOPE,
                "scopes": {
                    name: [
                        {
                            "id": channel.id,
                            "type": channel_type(channel.apprise_url),
                            "enabled": channel.enabled,
                        }
                        for channel in channels
                    ]
                    for name, channels in store.list_scopes().items()
                },
            }
        )

    async def notify(request):
        data = await request.json()
        try:
            priority = normalize_priority(data.get("priority"))
            group = normalize_group(data.get("group"))
            sent = await send_now(
                store,
                forwarder,
                data["title"],
                data["body"],
                priority=priority,
                group=group,
                scope=data.get("scope"),
            )
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=400)
        result = {
            "id": sent.id,
            "status": sent.status,
            "delivered": sent.delivered,
        }
        if sent.last_error:
            result["last_error"] = sent.last_error
        return JSONResponse(result)

    routes = [
        Route(healthz_path, healthz, methods=["GET"]),
        Route(f"{prefix}/notify", notify, methods=["POST"]),
        Route(f"{prefix}/messages", messages, methods=["GET"]),
        Route(f"{prefix}/scopes", scopes, methods=["GET"]),
    ]
    return Starlette(
        routes=routes,
        middleware=[
            Middleware(
                BearerAuthMiddleware, token=token, healthz_path=healthz_path
            )
        ],
    )
