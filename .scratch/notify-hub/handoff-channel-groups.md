# notify-hub 工作/生活分组：交接状态（下次继续）

日期：2026-12-23

> **临时文档**：这是为了让新会话不依赖历史聊天记录也能继续开发而写的交接单。等本需求（工作/生活分组分流）实现完成、测试和文档都更新并提交后，**删除本文件**，并确认仓库里没有指向它的残留引用。

## 一句话状态

- 需求与设计已定稿；代码、测试、大部分面向用户的文档**尚未**按新设计实现。
- 之前提交的 `7cf1ecc`、`7c02621` 是已废弃的“通道名称 + `is_default` + `channels` 列表”实现，**不要部署，需在新实现中替换掉**。
- 本次提交只包含设计定稿、规范更新与这份交接单；代码已恢复到 `7c02621` 的干净状态，现有测试（98 passed, 1 skipped）保持通过。
- 下一次开始时请先读仓库根 `AGENTS.md` 和 `.scratch/notify-hub/spec.md`（要求源是 spec）；本交接单记录本轮用户确认的设计与实现路线。

## 仓库与环境

- 仓库：`notify-hub`（本机克隆位置见私有运维记录，不写进仓库）
- 分支：`master`；远程：`git@github.com:jones-187/notify-hub.git`（公开仓库）
- 当前 HEAD：`7c02621`（随后应多出一个本轮的设计交提交）
- 测试命令：`uv run --quiet --frozen pytest -q`
- 本仓库只放通用内容：示例一律用占位符，**禁止把真实 webhook key、真实通道地址、公网域名、内网地址、NAS 部署记录写进来**。真实运维记录写机主私有记录。
- 提交前有 pre-commit 钩子，会跑测试和公开仓库秘密检查；Pi 环境禁止执行 `git push`，本地提交后由用户在 Pi 外推送。
- 尚未部署到 NAS；公司企微真实 webhook 还未配置。

## 背景（为什么会有这次改动）

用户希望通知可以区分“工作”和“生活”两个用途，同时兼容现有行为：

1. 现有 `notify-hub` 的模型：
   - `channels` 表一行是一条具体送达地址（`apprise_url`，例如 Bark、ntfy），带 `enabled`。
   - 之前没有分组、没有名称、没有默认标记；发送固定发给所有启用通道。
   - `messages.channels` 记录一条消息实际投递的通道编号。
2. 之前第一版改动（`7cf1ecc` + `7c02621`）做成“通道名称 `name` + 默认集合 `is_default` + API `channels` 列表”。用户觉得乱了，要求先设计，因此这版废弃。
3. 最终用户确认的模型：
   - 在具体通道之上新增抽象的**分组 `group`**。
   - `life` = 默认分组 = 现状的存量通道。
   - `work` = 新增分组，放公司企业微信通道。
   - 一个具体通道可以同时属于多个分组（多对多）。
   - 不传 `group` 时视为 `life`；传入后解析该分组关联的具体通道，再逐个推送。

## 已定稿需求与决策（用户确认）

- **分组层**：上层是抽象分组 `group`，下层是现有 `channels` 表里的具体通道。
- **分组值**：稳定英文 `work` / `life`，不引入中文别名、不保留之前的 `channels` 列表参数。
- **多对多**：同一个具体通道可以加入多个分组；不能假设一个通道只属于一个分组。
- **默认行为**：不传 `group` 时使用 `life` 分组；旧库升级后所有存量通道自动归入 `life`，所以默认发送范围与旧版一致。
- **调用参数**：
  - 内网 `POST /notify` 请求体增加可选字段 `group`（字符串）；
  - MCP 的 `send_message` / `schedule_message` 增加可选参数 `group: str | None`；
  - 只支持单值 `group`（一次发一个分组）；要同时发工作和生活就调用两次。
- **解析与投递**：传入 `group` 后，找出该分组下所有 `enabled=1` 的具体通道，逐个投递（沿用现有逐通道重试/失败汇总）。
- **非法情况**：`group` 不存在、分组下没有启用通道、空字符串、非字符串类型时明确报错：
  - 内网返回 HTTP 400 `{"error": "..."}`；
  - MCP 返回 `ToolError`；
  - 不写消息记录，不静默改发 `life`，不静默丢消息。
- **排期语义**：`schedule_message` 在排期时就解析分组并保存解析后的通道编号到 `messages.channels`；到点由 scheduler 按编号投递。之后调整通道所属分组不影响已排期消息。
- **企业微信**：新增公司企微通道用 `wecombot://{webhook_key}`（或企微原生 webhook 地址），由 `forwarder.py` 直连并校验 `errcode`；**保留**这部分已有实现与测试，不走 Apprise 的 `wecombot` 插件（原因见 ADR 0007）。不引入真实 key。
- **兼容细节（重要）**：
  - 保留旧行为：完全没有任何启用通道且未传 `group` 时，`resolve_group(None)` 返回 `[]`，发送路径记录一条失败消息，`last_error` 为 `没有启用中的通道`（现有测试覆盖，不要改成直接 400）。
  - 显式传了 `group` 但该分组不存在/无启用通道时，按上面的非法情况报错。
  - 旧库可能没有任何分组列：迁移后存量行自动属于 `life`；新库建表直接带分组存储。
- **明确删除的上一版产物**：
  - `channels.name`、`channels.is_default` 两列及其迁移逻辑；
  - `add_channel(..., name=..., default=...)`、`set_channel_default(...)`；
  - `list_default_channels`、`get_channels_by_names`、`resolve_channels`；
  - 接口字段 `channels`、MCP 注解 `CHANNELS`；
  - 文档里 `name="company"`、`default=False`、`channels: ["company"]` 等旧示例。

## 行为示例（便于实现后自测）

假设数据库里：

| 通道 | 地址占位符 | 分组 |
| --- | --- | --- |
| c1 | `fake://bark` | `life` |
| c2 | `fake://ntfy` | `life` |
| c3 | `wecombot://{webhook_key}` | `work` |
| c4 | `fake://both` | `life`, `work` |

- 不传 `group`（或传 `"life"`）→ 投递 c1、c2、c4（按 id 顺序）。
- 传 `"work"` → 投递 c3、c4。
- 传 `"missing"` → 400 / `ToolError`，不写消息记录。
- 某个分组下只有禁用通道 → 也按“没有启用通道”报错（显式传分组时）。
- 排期 `group="work"` → `messages.channels` 保存 `[3, 4]`（对应 c3/c4 的编号），到点只发这些编号。

## 建议实现路径（尚未写代码）

上一轮曾写了一半草稿后恢复，下面是可直接采用/调整的方案：

### 1. `src/notify_hub/store.py`

- `Channel` dataclass 改为：
  - `id: int`
  - `apprise_url: str`
  - `groups: tuple[str, ...] = ("life",)`
- `channels` 表：
  - 新库建表包含 `channel_groups TEXT NOT NULL DEFAULT '["life"]'`（用 JSON 数组存分组名，支持一个通道多分组；此形式是草稿选择，不强制测试具体 SQL，若改用关联表也符合需求，但注意 `docs/deploy.md` 说数据库是两张表，若新增表需同步文档）。
  - `_migrate()` 检测 `PRAGMA table_info(channels)` 中缺少 `channel_groups` 时 `ALTER TABLE ... ADD COLUMN ... DEFAULT '["life"]'`，让旧库存量行自动归入 `life`。
  - 不再添加/使用 `name`、`is_default`；若中间版本数据库里留有多余旧列可忽略（中间版本未部署）。
- 方法：
  - `_normalize_groups(groups)`：`None` → `["life"]`；拒绝字符串/字节串；逐个 strip、拒绝空、去重、空列表报错。
  - `add_channel(self, apprise_url, enabled=True, *, groups=None)`：默认 `life`；写入 JSON 数组。
  - `_channel_from_row`：解析 `channel_groups`，坏数据兜底 `["life"]`。
  - `list_enabled_channels()` / `list_channels()` / `get_channels()`：查询 `id, apprise_url, channel_groups`。
  - `resolve_group(self, group=None)`：
    - `None` → target `"life"`；否则要求非空字符串（strip）；
    - 过滤启用通道中 `target in channel.groups`；
    - 有匹配按 id 返回；
    - `group is None and not enabled` → 返回 `[]`（兼容旧失败消息行为）；
    - 其余无匹配 → `raise ValueError(f"分组不存在或没有启用中的通道：{target}")`。
  - `set_channel_groups(self, channel_id, groups)`：可选的覆盖某通道分组方法（部署/私有脚本可用）。
  - 删除旧方法：`list_default_channels` / `get_channels_by_names` / `resolve_channels` / `set_channel_default`。

### 2. `src/notify_hub/messaging.py`

- `send_now(..., group=None, ...)`：用 `store.resolve_group(group)` 得到通道，再走现有 `deliver`/`summarize_deliveries`/`add_message`。
- 更新 docstring，删掉 `channel_names`。

### 3. `src/notify_hub/app.py`

- `POST /notify` 读取 `data.get("group")`；非 `None` 且非 `str` 时 `raise ValueError("group 必须是分组名称字符串")`；调用 `send_now(..., group=group)`；`ValueError` 统一返回 400。
- 更新模块 docstring（原来写 `channels`）。

### 4. `src/notify_hub/mcp_app.py`

- 把 `CHANNELS` 注解替换为 `GROUP`（`str | None`，中英双语、**英文在前**，符合 ADR 0006；说明不传默认 `life`，例如 `group="work"`）。
- `send_message(title, body, group: GROUP = None)`：调用 `send_now(..., group=group)`，`ValueError` 转 `ToolError`。
- `schedule_message(title, body, scheduled_at, group: GROUP = None)`：先校验时间（保持原来“过去时间优先报错”的行为），再 `store.resolve_group(group)`（`ValueError` 转 `ToolError`），把 `[c.id for c in selected]` 写入 `store.schedule_message`。
- 更新工具中文说明，删除 `channels`。

### 5. 测试

- 重写 `tests/test_channel_routing.py`（旧文件完全按废弃设计写的，必须替换）：
  - Store 层：默认分组 `life`、显式 `work`、同一通道属于多个分组（`groups=["life","work"]` 同时被两个分组选中）、禁用通道不投递、旧库缺 `channel_groups` 列迁移后存量自动 `life`、默认无启用通道返回 `[]`、显式未知/无启用分组的错误、`set_channel_groups`（若实现）。
  - 内网 HTTP：不传 `group` 发全部 `life`；传 `group="work"` 只发 `work`；`group` 不存在/空串/非字符串返回 400 且不写消息；一个通道在多个分组时被正确选中。
  - MCP：`send_message` / `schedule_message` 默认与显式 `group`；排期保存解析后的通道编号；未知分组返回错误且不写消息。
  - 行为断言走 HTTP/数据库/假转发层接缝，不断言内部 SQL/函数名（遵循 `AGENTS.md` 测试决策）。
- 更新 `tests/test_deploy_artifacts.py`：文档产物关键字从旧设计改为 `group`、`wecombot://` 等新断言。
- 保留 `tests/test_wecom_notify` 相关、`test_channel_routing` 之外的现有测试；重点确认“没有启用通道时消息记为失败”的既有测试不被破坏。

### 6. 文档

- `README.md`：功能说明改成 `group`（`life` 默认存量、`work` 新增企微、多对多）；链接 ADR 0008（ADR 0007 已标 superseded）。
- `GLOSSARY.md`：删除“通道名称”“默认通道”旧词条，新增/改写“具体通道”“分组/默认分组”等术语，描述 `life` / `work` 和默认规则。
- `docs/deploy.md`：
  - 部署配置示例改 `s.add_channel('...', groups=['work'])`（存量通道自动 `life`；需要多分组传 `groups=['life','work']`）；
  - 删除 `name`、`is_default`、`set_channel_default`、`channels` 参数示例；
  - curl/MCP 示例用 `"group": "work"`；说明未知分组返回 400、不静默改发；
  - 数据库表数量/备份说明与最终存储保持一致（JSON 列则仍是两张表）。
- `.scratch/notify-hub/spec.md`：第 34 条、实现决策、测试决策已按新设计更新；实现完成后按 `AGENTS.md` 逐条对账（每条要有代码+测试兜底或明确“不做”）。
- `docs/adr/0007-route-by-named-channel-and-default.md`：已标“路由部分被 ADR 0008 取代，企微直连部分仍有效”；
- `docs/adr/0008-route-by-channel-group.md`：最终决策，已写好。
- 实现完成后全局 `rg` 检查是否残留 `is_default`、`set_channel_default`、`name="company"`、`channels: [` 等旧设计。

### 7. 收尾与后续

- 跑 `uv run --quiet --frozen pytest -q`，确认全部通过。
- **删除本临时文档 `.scratch/notify-hub/handoff-channel-groups.md`**，并 `rg "handoff-channel-groups"` 确认无引用；更新 spec/ADR 等永久文档不依赖它。
- 本地提交（不要 `git push`，Pi 禁止）；用户手动推送。
- 用户后续部署（由用户在私有运维记录/环境中执行）：`git pull` → `docker compose build --pull` → `docker compose up -d`；在 NAS 的数据库中把公司企微地址以 `wecombot://{webhook_key}` 加入 `work` 分组（存量通道保持 `life`）。真实 webhook key 只存在私有环境，不提交。
- 相关但不在本仓库范围：`wecom-notify` 技能不受影响；Home 仓库 `AGENTS.md` 目前默认 `wecom-notify`、`notify-hub` 仅显式使用，等 notify-hub 部署后再决定是否调整。
