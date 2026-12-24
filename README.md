# notify-hub

自建的提醒与通知服务。目标：让 AI 在指定的时间，把一条消息发到我的所有设备。

状态：**代码已实现，已在 NAS 上部署运行（2026-12-24 更新）**。部署步骤见 [docs/deploy.md](./docs/deploy.md)。

规格见 [.scratch/notify-hub/spec.md](./.scratch/notify-hub/spec.md)，工单见 [.scratch/notify-hub/issues/](./.scratch/notify-hub/issues/)。

分支：`master`。

术语见 [GLOSSARY.md](./GLOSSARY.md)。已定的决策见 [docs/adr/](./docs/adr/)。

## 已定

- 只做通知。不做去重、不做静默，这两件事交给监控工具（[ADR 0004](./docs/adr/0004-delivery-only-no-dedup.md)）。
- 通道要能扩展。现在有 Bark、ntfy 和企业微信机器人，以后还能继续加。
- 通道按**推送范围**选择：`life` 是默认范围（存量通道），`work` 放公司企微通道，一个具体通道可以同时属于多个范围。
  内网 `POST /notify` 与 MCP 的 `send_message` / `schedule_message` 可以传可选字段 `scope`
  （例如 `"work"`）；不传按 `life` 处理。范围不存在或没有启用通道时明确报错，不静默改发
  （见 [ADR 0008](./docs/adr/0008-route-by-channel-scope.md)）。内网 `GET /scopes` 可查有哪些范围、
  每个范围推给哪些通道（只回编号、类型、是否启用，不回含密钥的地址）。MCP 终端可以在本地客户端配置里加
  请求头 `X-Notify-Default-Scope` 设置该终端的默认范围；显式传入的 `scope` 优先，没配则按 `life` 兜底。
- iPhone 继续用 Bark。
- 部署在 Windows NAS 上，用 Docker。
- 时间由 AI 换算成绝对时间，再交给服务。
- 排期的跨度要长。
- 入口用远程 MCP（streamable HTTP），不用本地 stdio（[ADR 0003](./docs/adr/0003-schedule-in-remote-service.md)）。
- 转发层用 Apprise，排期层和入口自己写（[ADR 0001](./docs/adr/0001-use-apprise-for-fanout-own-scheduler.md)）。
- 对公网只暴露入口一个地址，并且每次请求都要带令牌（[ADR 0002](./docs/adr/0002-expose-only-the-ingress.md)）。
- 内网穿透用节点小宝。已确认：有 HTTPS，带宽 2 Mbps。
- 入口给 AI 4 个工具：`send_message`、`schedule_message`、`list_messages`、`cancel_message`。不做“修改”，改一条等于取消旧的加新建一条。`list_messages` 每条返回编号、发送时间、标题、正文和状态（失败的另带 `last_error`），以便确认排了什么内容。
- 内网端口另开一个普通 HTTP 接口（`POST /notify`），给监控工具和脚本用。它回的不只是消息编号，还有**发出去没有**（`status` / `delivered`）——调用方需要靠它决定要不要重发（[ADR 0009](./docs/adr/0009-bark-group-and-delivery-result.md)）。
- 一条消息可以带一个可选的 Bark 通知分组（`group`，保持原有字段兼容既有调用方），只对认 `group` 查询参数的通道（Bark）生效，在手机上把通知折叠成一组；不认的通道地址原样送出、消息照发。服务只负责带，不负责定，也不做归并或路由（[ADR 0009](./docs/adr/0009-bark-group-and-delivery-result.md)）。`group` 与推送范围 `scope` 是两回事，可以同时传。
- 每条消息可以带一个优先级（`low` / `normal` / `high` / `urgent`）。服务只负责把它**带到通道上**，级别由调用方定；仍然不做抑制与静默（[ADR 0005](./docs/adr/0005-carry-priority-in-channel-address.md)）。
- 每条通道只投一次，**服务不替调用方重试**：重发是调用方的策略（[ADR 0010](./docs/adr/0010-deliver-once-no-retry.md)）。通道之间并发发送。失败就记一条日志，不改走别的通道。
- 时区固定 `Asia/Shanghai`。时间落在过去就直接报错，不静默改成“现在发”。
- 排期跨度不设上限。
- 反向代理不做，只预留路径。
- 转发层用 Apprise 库（在自己进程里 import），不用 Apprise API 容器。一个容器。企业微信机器人不走 Apprise 插件，直接发 markdown 并校验 `errcode`；标题和正文里的反斜杠按 markdown 规则转义（`\` → `\\`），避免 Windows 路径被企微吃掉。
- 已发消息的保留：数据库文件超过 10 MB 时，删最旧的已发、已取消、失败消息，降到 8 MB 以下。未发消息永不删（所以可删的都删完仍超限时，就以现状为止）。
- 没有启用中的通道时，消息算“失败”，不算“已发”（失败原因写进记录）。
- 公网端口上不提供 OAuth 发现端点，只支持静态 bearer 令牌。

## 还没定

- 暂无。

## 参考

- Apprise（转发层，仍在维护）：https://github.com/caronc/apprise
- MIND（已否决的候选，Docker 镜像最后更新 2024-11-23）：https://github.com/Casvt/MIND
- ntfy（通道之一，自带排期能力，但到不了 Bark 和企业微信）：https://github.com/binwiederhier/ntfy
- pi 支持 stdio 与 streamable HTTP 两种 MCP 传输，不支持旧式 SSE。
- 节点小宝：内网穿透按域名访问，例如 `xxx.iepose.cn`。
