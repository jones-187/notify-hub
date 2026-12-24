# 按通道名称分流，并区分默认通道与专用通道

> 状态：路由部分已被 [ADR 0008](0008-route-by-channel-scope.md) 取代；下方“为什么企微不走 Apprise 插件”仍然有效。

调用方经常只需要把消息发给某一个通道（例如只发公司的企业微信），而默认情况下又希望走存量通道。
本决策把「发给谁」从“所有启用通道”扩展成“默认通道集合或指定名称通道”。

## 决定

- `channels` 表增加两列：
  - `name`：可选的稳定通道名称（如 `company`、`bark`），入口用它选择通道；
  - `is_default`：是否属于默认通道集合；存量通道在迁移时全部置为默认，新通道可设 `default=False`。
- 入口新增可选字段 `channels`（通道名称列表）：
  - 内网 `POST /notify`：请求体 `channels: ["company"]`；
  - MCP `send_message` / `schedule_message`：工具参数 `channels`。
- 省略 `channels` 时：
  1. 发给启用中的默认通道集合（存量 Bark/ntfy 等）；
  2. 没有任何默认通道时，保持旧行为发给所有启用中的通道（向后兼容）。
- 显式传 `channels` 时：
  - 只发列出的启用通道，顺序按调用方给的顺序去重；
  - 通道不存在、未启用、列表为空或类型不对 → 直接报错（HTTP 400 / MCP `ToolError`），
    不静默改发默认通道，也不写一条假消息记录。
- 排期消息在排期时把通道名称解析成编号写入 `messages.channels`，到点按编号投递；
  之后改默认通道不会改变已经排好的消息目标。
- 企业微信机器人通道支持 `wecombot://{webhook_key}` 和企微原生 webhook 地址：
  转发层直接调用企微 webhook，发送 markdown（标题写成 `## 标题`）并校验返回的 `errcode`，
  不依赖 Apprise 的 wecombot 插件。标题和正文里的反斜杠按 markdown 规则写成两个
  （`\` → `\\`），否则企微会把单个反斜杠当转义符吃掉，Windows 路径显示不完整。

## 为什么企微不走 Apprise 插件

实测 Apprise 2.0.1 的 `wecombot` 插件有两个问题：

1. `title_maxlen = 0`，消息标题会被丢掉；
2. 只检查 HTTP 状态码，HTTP 200 但 `errcode != 0` 时仍当作发送成功，错误 webhook key 会显示“已发”。

企业微信通道直接发请求并校验 `errcode`，才能把真实失败写进 `last_error` 和重试逻辑。
其他通道仍走 Apprise。

## Consequences

- 旧库启动时自动补 `name`、`is_default` 两列；已有通道的 `name` 为空，`is_default=1`（仍属于默认通道）。
- 部署时新增公司企微通道用 `add_channel(..., name="company", default=False)`，默认提醒仍走存量通道；
  要把它加入或移出默认集合，用 `set_channel_default("company", True/False)`。
- 通道名称没有匹配到启用通道时，调用方会收到明确错误，不会静默丢消息或改发别处。
- 已经排期的消息保存的是通道编号；排期后停用通道仍会在到点时按“没有启用中的通道”记失败。
