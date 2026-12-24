# notify-hub 部署步骤（Windows NAS）

照这份步骤做，你会在 NAS 上用**一个容器**把 notify-hub 跑起来：公网只开 MCP 一个
**入口**，内网另开普通 HTTP 接口，**排期**和**消息**都落在宿主机的一个数据目录里，
容器重建后还在。

术语见 [GLOSSARY.md](../GLOSSARY.md)。端口边界的决策见
[docs/adr/0002](../docs/adr/0002-expose-only-the-ingress.md)。

## 你会得到什么

| 端口 | 路径 | 谁用 | 是否经内网穿透 |
| --- | --- | --- | --- |
| 8080 | `/mcp` | AI（pi），对公网 | 是，**只映射这一条** |
| 8081 | `/notify`、`/healthz`、`/messages`、`/scopes` | 监控工具与脚本，只在内网 | 否 |

- **入口**（8080）只挂 MCP，每次请求都要 `Authorization: Bearer <令牌>`。
- **内网端口**（8081）挂立刻发送、健康检查、只读消息列表、只读推送范围查询；除 `/healthz` 外都要令牌。

> 表里的 8080 / 8081 是**宿主机端口默认值**。这两个端口若已被别的服务占用，在 `.env`
> 里用 `MCP_HOST_PORT` / `INTERNAL_HOST_PORT` 覆盖（见步骤 3）。下文出现 8080 / 8081
> 的地方，换成你实际设的值。容器内部永远是 8080 / 8081，服务代码不用改。

表里的路径是**默认值**。想让所有路径整体前移、给以后的反向代理预留位置，在 `.env`
里设 `PATH_PREFIX=/notify-hub`，路径就变成 `/notify-hub/mcp`、`/notify-hub/notify`……
（见步骤 3 与“要不要现在就加反向代理”一节）。
- 数据库是单个文件，落在挂载卷里：宿主机 `./data/notify.db`，容器内 `/data/notify.db`。
- 令牌只从环境变量 `NOTIFY_TOKEN` 传入，不写进镜像、不入库、不进 git。

## 前置条件

- NAS 上装了 Docker，且带 Docker Compose v2（命令是 `docker compose`，不是老的
  `docker-compose`）。
- 本仓库的代码已经放到 NAS 上，见[步骤 0](#步骤-0把代码放到-nas-上)（下文用
  `<仓库目录>` 指这个目录）。
- 一台 iPhone（装 Bark）；平板或电脑可选装 ntfy，走内网。
- NAS 的时钟已开自动校时（NTP）。排期依赖绝对时间，时钟不准会让提醒提前或延后。

## 步骤 0：把代码放到 NAS 上

容器是在 NAS 上现构建的，所以代码得先到 NAS。三种办法，按推荐排序。

**办法 A（推荐）：用你 NAS 上已有的 git 服务器**

如果 NAS 上已经跑着 git 服务器（例如 `<NAS上的git服务器目录>`），把本仓库也放进去。

在**开发机**上执行：

```
ssh <NAS主机别名> "git init --bare <NAS上的git服务器目录>\notify-hub.git"
git remote add lan <NAS主机别名>@<NAS内网地址>:<NAS上的git服务器目录>/notify-hub.git
git push lan master
```

（Windows 的路径在 ssh 远端里要写成正斜杠，所以上面两句的写法不一样。）

然后在 **NAS** 上克隆：

```
git clone <NAS上的git服务器目录>\notify-hub.git <仓库目录>
```

好处：以后升级只要 `git pull`（见步骤 9），不依赖 NAS 能不能上 GitHub。

**办法 B：在 NAS 上直接从 GitHub 克隆**

```
git clone https://github.com/<你的账号>/notify-hub.git <仓库目录>
```

注意：国内网络访问 GitHub 常常不稳定，NAS 上未必拉得动。拉不动就用办法 A。

**办法 C：直接拷贝目录**

把整个仓库目录复制到 NAS 上（网络共享、U 盘都行）。能用，但以后升级要手动覆盖，
不推荐。

克隆完确认一下：`git -C <仓库目录> log --oneline -1` 能看到提交。

## 步骤 1：生成令牌

生成一个 32 字节的十六进制令牌：

```
# Linux / macOS
openssl rand -hex 32

# Windows（PowerShell 或 cmd，只要有 Python）
python -c "import secrets; print(secrets.token_hex(32))"
```

把输出抄下来，下一步填进 `.env`。生成后不要提交到 git。

## 步骤 2：准备通道地址

一个**通道**就是一条 Apprise URL（企业微信机器人也支持企微原生 webhook 地址）。现在支持三种：

- **Bark（iPhone）**：`bark://{host}/{device_key}`
  - `{host}`：Bark 服务器地址。用官方服务就填 `api.day.app`；自建就填自己的域名或
    IP。
  - `{device_key}`：Bark App 里那串设备 key。
  - 例：`bark://api.day.app/abcdEFG123`
- **ntfy（平板、电脑；也可给手机用）**：`ntfy://{user}:{password}@{host}:{port}/{topic}`
  - `{port}`：官方服务是 `443`（走 `ntfys://` 时端口可省），自建常见 `2586`。
  - 例：`ntfy://myuser:mypass@ntfy.sh:443/mytopic`
  - 自建例：`ntfy://myuser:mypass@192.168.1.10:2586/notify`
- **企业微信机器人（公司通道）**：`wecombot://{webhook_key}`
  - `{webhook_key}`：企微群机器人 webhook 地址里 `?key=` 后面的那串 key。
  - 也可以直接填完整地址 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={webhook_key}`。
  - 例：`wecombot://REPLACE_ME`
  - 服务会直接发 markdown（标题写成 `## 标题`），并校验企微返回的 `errcode`。
- **ntfy 就跟本服务跑在同一台机器上时，要特别小心**：容器**连不到宿主机的局域网 IP**
  （Docker Desktop 在 Windows / macOS 上的既有行为）。直接用
  `ntfy://192.168.1.10:2586/topic` 会超时。要改成：
  1. 把 ntfy 的端口映射改成绑所有接口（`8444:80`，而不是 `<宿主机内网IP>:8444:80`）；
  2. 地址里的主机名换成 `host.docker.internal`，例如
     `ntfy://host.docker.internal:8444/mytopic`。
  自己判断的方法：在容器里连宿主机 LAN IP 的任意已发布端口，**超时**就是这个原因；
  而绑 `0.0.0.0` 的服务用 `host.docker.internal` 能连上。

通道按推送范围选择：不加 `scopes` 时默认属于 `life` 范围（存量通道都是 `life`）；
公司企微这类专用通道放进 `work` 范围（`scopes=['work']`），需要时可以同时属于多个范围
（`scopes=['life', 'work']`）。不传 `scope` 时发给 `life` 范围的启用通道；传 `scope="work"` 只发
`work` 范围的启用通道。以后加通道就是往通道表里插一行，不改代码、不重建镜像。

> **自建通道与“人在外面”**：本服务是**寄件人**——它把消息交给通道服务端，再由通道
> 服务端转给设备。所以自建的 Bark / ntfy 只在**内网可达**，设备一旦离开内网就收不到。
> 要在外网也收到，要么用公开可达的服务（例如官方 Bark），要么给自建服务端也开一条
> 内网穿透。**注意：不要把自建的 ntfy 直接暴露到公网**——它默认没有任何认证，谁连上
> 都能读写所有 topic。

## 步骤 3：填 `.env`

复制模板（Windows 用 `copy`，Linux / macOS 用 `cp`）：

```
copy .env.example .env      # Windows，cmd 与 PowerShell 都可用
cp .env.example .env        # Linux / macOS
```

用编辑器打开 `.env`，把 `NOTIFY_TOKEN=` 后面填上步骤 1 生成的令牌。`.env` 已在
`.gitignore` 里，也不会进镜像。**不要在 `.env` 里留空令牌**：compose 会直接报错，
不会用空令牌把服务起起来。

**路径前缀（可选）**：想让所有路径整体前移、给以后的反向代理预留位置，加上
`PATH_PREFIX=/notify-hub`。不设则路径就是 `/mcp`、`/notify` 等。详见
“要不要现在就加反向代理”一节。

> **换行符陷阱（Windows 上很容易踩）**：`.env` 必须存成 **LF** 换行，不能是 CRLF。
> 存成 CRLF 时令牌末尾会多一个看不见的 `\r`，结果是**每次请求都 401，而且极难查**。
> 用编辑器确认换行符是 LF。

**端口冲突**：如果 NAS 上 8080 或 8081 已被别的服务占用（用 `netstat -ano | findstr
":8080"` 查），在 `.env` 里加上空闲端口：

```
MCP_HOST_PORT=18080
INTERNAL_HOST_PORT=18081
```

这两个是**宿主机**端口，容器内部始终是 8080 / 8081。步骤 7 配内网穿透时映射的是
`MCP_HOST_PORT`。

## 步骤 4：起容器

```
cd <仓库目录>
docker compose up -d --build
```

第一次会构建镜像：基础镜像是 `python:3.12-slim`，用镜像里的 `uv` 按仓库里的
`uv.lock` 装依赖（`uv sync --frozen`），再装本项目。依赖版本由锁文件钉死。

**只能跑一个副本。** 排期存在单个 SQLite 文件里，`docker compose up --scale 2`
会让两个进程抢同一个库，**不要这样做**。

## 步骤 5：把通道地址填进通道表

服务没有加通道的 HTTP 接口，用一条一次性命令在容器里写库：

```
docker compose exec notify-hub python -c "
from notify_hub.store import Store
s = Store('/data/notify.db')
s.add_channel('bark://api.day.app/你的device_key')
s.add_channel('ntfy://myuser:mypass@ntfy.sh:443/mytopic')
s.add_channel('wecombot://你的webhook_key', scopes=['work'])
print('已添加，当前通道：')
for c in s.list_enabled_channels():
    print(c.id, c.scopes, c.enabled)
"
```

- 地址里有 `$`、`!` 等 shell 特殊字符时，注意引号；整条 `-c` 用双引号包住时，
  内部字符串用单引号。
- 这条命令是追加，重复执行会重复加同一行；先查后加。打印只给编号、范围和启用状态，
  **不要把含密钥的 `apprise_url` 打到日志或聊天里**；要查通道清单用内网 `GET /scopes`（更安全）。
- 不写 `scopes` 的通道默认属于 `life` 范围；公司企微用 `scopes=['work']`，
  默认提醒（`life`）不会发给它。同一个通道可属于多个范围，例如 `scopes=['life', 'work']`。
- 存量通道（旧库里的行）升级后自动属于 `life`，默认发送行为不变。
- 需要改某个通道的推送范围，用 `s.set_channel_scopes(<通道编号>, ['life', 'work'])`。
- 想临时关掉某个通道（例如换了手机），把它的 `enabled` 置 0 即可，不用重建容器。

按推送范围发送（内网 `POST /notify` 或 MCP 的 `send_message` / `schedule_message`，可选参数 `scope`）：

```
# 不传 scope：发 life 范围（存量 Bark/ntfy）；只属于 work 的公司企微不会收到
curl -X POST http://127.0.0.1:8081/notify ^
  -H "Authorization: Bearer <令牌>" ^
  -H "Content-Type: application/json" ^
  -d "{\"title\":\"测试\",\"body\":\"来自 NAS\"}"

# 传 scope="work"：只发 work 范围（例如只发企微公司通道）
curl -X POST http://127.0.0.1:8081/notify ^
  -H "Authorization: Bearer <令牌>" ^
  -H "Content-Type: application/json" ^
  -d "{\"title\":\"测试\",\"body\":\"只发企微\",\"scope\":\"work\"}"
```

范围不存在、为空、类型不对或范围内没有启用通道时返回 400（不写消息记录）；
MCP 对应工具返回错误，不会静默改发 `life`。

### 每个终端设置自己的默认 scope（MCP 可选）

不想每次调用 MCP 都显式传 `scope`，可以在**每个终端自己的** MCP 客户端配置里加请求头
`X-Notify-Default-Scope`。例如 pi 的用户级 `~/.pi/agent/mcp.json`，或某个项目的 `.pi/mcp.json`：

```json
{
  "mcpServers": {
    "notify-hub": {
      "url": "https://<你的域名><PATH_PREFIX>/mcp",
      "headers": {
        "Authorization": "Bearer ${NOTIFY_TOKEN}",
        "X-Notify-Default-Scope": "work"
      }
    }
  }
}
```

- 配置一次后，这个终端调用 `send_message` / `schedule_message` 不传 `scope` 时就用 `work`。
- 调用时显式传 `scope` 仍以显式值为准。
- 没加这个请求头的终端继续按原来的 `life` 兜底。
- 请求头配了但为空、范围不存在或该范围没有启用通道时直接报错，不静默改发 `life`，也不写消息记录；
  显式传了 `scope`（或请求头配了默认值）时，不走「没有任何启用通道就记一条失败消息」的旧兼容路径。
- 改完配置要让客户端重新连接 MCP（pi 里 `/reload` 或新开会话）。
- 内网 `POST /notify` 不读这个请求头，那里仍然用请求体的 `scope` 字段。

## 步骤 6：看日志与健康检查

```
docker compose logs -f          # 日志全部走标准输出，一处看
docker compose ps               # 看 State 与健康状态
curl http://127.0.0.1:8081/healthz    # 回一行 ok，免令牌
```

日志已经配了轮转（单个文件 10 MB、最多 3 份，见 `compose.yaml` 的 `logging`），
不用另外管磁盘。

从内网立刻发一条消息，验证端到端（**这一步会真的发到手机**）：

```
curl -X POST http://127.0.0.1:8081/notify ^
  -H "Authorization: Bearer <令牌>" ^
  -H "Content-Type: application/json" ^
  -d "{\"title\":\"测试\",\"body\":\"来自 NAS\"}"
```

Linux/macOS 上把续行符 `^` 换成 `\`。返回 `{"id": 1, "status": "已发", "delivered": true}` 说明所有启用的通道都发出去了。

**不要只看 HTTP 状态码。** 通道失败时这里仍然是 200，但 `delivered` 是 `false`、`status` 是 `失败`，
`last_error` 带上最后一次失败的原因（Apprise 的原文，不一定包含是哪个通道——要逐通道结果就查 `/messages`
的 `channel_results`）。给脚本用的时候：`delivered: false` 就该重发（或至少告警）。

⚠️ **这个请求是同步的，要等所有通道发完才回**（通道之间并发，所以耗时 ≈ 最慢那条通道的一次尝试）。
Apprise 单次超时 5 秒，但那不是硬上界：DNS 解析不在这个 timeout 里，走公网的通道可能更慢。
**调用方超时不要低于 10 秒**，否则会先超时、服务其实还在发，于是你以为没送达又重发一遍。

⚠️ **服务不替你重试。** 一条通道一次尝试，失败就是失败（`delivered: false`）。
要重发几次、隔多久，由你按自己的语义决定——只有你知道这条通知晚到还有没有意义。

要发给指定推送范围：在请求体里加 `"scope": "work"`（不传默认 `life`）。

查看有哪些推送范围、每个范围推给哪些通道（只返回编号、类型、是否启用，不返回含密钥的通道地址）：

```powershell
curl.exe -H "Authorization: Bearer <令牌>" http://127.0.0.1:8081/scopes
```

返回形如 `{"default_scope": "life", "scopes": {"life": [{"id": 1, "type": "bark", "enabled": true}], "work": [{"id": 3, "type": "wecom", "enabled": true}]}}`。默认范围 `life` 即使没有通道也会出现；未启用的通道也会列出，但 `enabled` 为 `false`。

要让 Bark 在手机上把通知折叠成一组，在请求体里加可选字段 `"group": "某个名字"`（保持原有字段）。
它和推送范围 `scope` 是两回事：`group` 不改发给谁，只翻译进 Bark 地址的 `group` 查询参数。
两个字段可以同时传。

`group` 是**可选的，而且只有部分通道认它**（目前只有 Bark；ntfy、企业微信没有这个概念）。
不填就不折叠；填了也不会影响不认它的通道——那些通道照常收到消息，只是不带通知分组。
**缺这个字段绝不会导致消息发不出去。**

查最近的消息：

```
curl -H "Authorization: Bearer <令牌>" http://127.0.0.1:8081/messages
```

每条消息带 `status`、`channel_results`、`last_error`，可以据此确认到底哪个通道失败。

**先确认容器能出网**。排期发消息靠的是**出站**连接，不是入站。在容器里打一下通道的
主机：

```
docker compose exec notify-hub python -c "
import urllib.request, urllib.error
for url in ['https://api.day.app', 'https://ntfy.sh']:
    try:
        urllib.request.urlopen(url, timeout=5)
        print(url, 'OK')
    except urllib.error.HTTPError as exc:
        print(url, '能连上（HTTP', exc.code, '）')
    except Exception as exc:
        print(url, '连不上:', exc)
"
```

自建通道就换成自己的地址。这里连不上，消息会记成“失败”，原因是连接错误。

## 步骤 7：配内网穿透（只映射 MCP 端口）

- 在节点小宝里，把内网穿透映射到**宿主机的 MCP 端口**（`MCP_HOST_PORT`，默认 8080）。
  TLS 由穿透提供。最终地址 = `https://<你的域名>` **+ `PATH_PREFIX` + `/mcp`**：
  - 没设前缀：`https://xxx.iepose.cn/mcp`
  - 设了 `PATH_PREFIX=/notify-hub`：`https://xxx.iepose.cn/notify-hub/mcp`
  - **整个域名都转给这一个端口**，所以穿透里不用（也无法）按路径分流，前缀是在
    `.env` 里设的。
- **不要映射内网端口**（`INTERNAL_HOST_PORT`，默认 8081）。它只给局域网里的监控工具用。
- 在 pi 侧这样接（pi 不支持旧式 SSE，这里用的是 streamable HTTP）：

  ```
  pi mcp add notify-hub --url https://<你的域名><PATH_PREFIX>/mcp --bearer-token-env-var NOTIFY_TOKEN
  pi mcp list      # 确认连得上、工具是 4 个
  ```

  `NOTIFY_TOKEN` 这个环境变量要设在**跑 pi 的那台电脑**上（不是 NAS 上）。加完在 pi
  里 `/reload`。如果这台终端想有自己的默认推送范围，按上文「每个终端设置自己的默认 scope（MCP 可选）」
  在 `~/.pi/agent/mcp.json`（或项目的 `.pi/mcp.json`）里给这个服务加上
  `X-Notify-Default-Scope` 请求头即可；没加就按 `life` 兜底。

## 步骤 8（可选）：手动备份，平时不用做

**这个服务不备份也没什么损失。** 先看它到底存了什么：整个数据库就是单个文件
`./data/notify.db`，里面只有两张表——`channels`（通道地址，通常就几行）和
`messages`（发过的消息记录）。

丢了会怎样：

- 丢 `channels`：把几条通道地址重新填一遍，两分钟的事。
- 丢 `messages`：只是历史记录，没它服务照常跑。

所以**平时不做备份，也不要配定时任务**——为一个能两分钟重建的配置文件养一个
定时任务，还要顺带管它的日志和失败告警，不划算。真正值钱的是“怎么从零重建”，
那就是这份文档前面的步骤。

只有一种情况值得手动备一份：你打算大改通道表、或者升级前心里没底。那就：

```
docker compose stop
cp data/notify.db data/notify.db.bak-$(date +%Y%m%d)
docker compose start
```

Windows PowerShell：

```
docker compose stop
Copy-Item data\notify.db "data\notify.db.bak-$(Get-Date -Format yyyyMMdd)"
docker compose start
```

备份完把 `data\notify.db.bak-*` 留着还是删掉都行，它只是一个副本，不影响正在跑的
服务。

恢复：把备份文件改名为 `data/notify.db`（盖掉现的）再 `docker compose up -d`。

## 步骤 9：升级镜像

```
cd <仓库目录>
git pull
docker compose build --pull
docker compose up -d
```

数据在挂载卷 `./data` 里，重建容器不会丢。要能回滚，就在构建新镜像前给旧的打个
标签（例如 `docker tag notify-hub:latest notify-hub:prev`），出问题就切回去。

## 令牌轮换（怀疑泄露时）

令牌一换，所有调用方都要跟着换：

1. 生成新令牌（步骤 1）。
2. 改 NAS 上 `<仓库目录>\.env` 里的 `NOTIFY_TOKEN=`。
3. `docker compose up -d`（要重建容器才会读到新环境变量）。
4. 改**跑 pi 那台电脑**上的 `NOTIFY_TOKEN` 环境变量，然后在 pi 里 `/reload`。
5. 有内网脚本调 `/notify` 的，同步改。

漏掉第 4 步的表现是：pi 那边一直 401。

## 要不要现在就加反向代理

**不需要现在装反代。** 只暴露一个端口，域名和 HTTPS 都由内网穿透提供，**没有东西需要
分流**，所以不装 nginx / Caddy。

但**位置是预留好的**：所有路径都支持一个统一前缀，由 `PATH_PREFIX` 控制。

| `PATH_PREFIX` | 实际路径 |
| --- | --- |
| *（空，默认）* | `/mcp`、`/notify`、`/healthz`、`/messages`、`/scopes` |
| `/notify-hub` | `/notify-hub/mcp`、`/notify-hub/notify`、…… |

为什么这件事重要：以后在一个域名下同时挂多个服务时，反向代理有两种做法——
“**剥前缀**”或“**原样转发**”。剥前缀是经典坑（重定向、`Location` 头很容易出错）。
有了 `PATH_PREFIX`，反向代理只需要**原样转发** `/notify-hub/*`，不必剥任何东西，
服务端代码一行不用改。

本服务在反代后面也是安全的（已实测）：

- **不依赖 Host 头，也不对外发任何绝对 URL**：401 响应里只有
  `www-authenticate: Bearer error=...`（**没有** `resource_metadata` 绝对地址）、
  尾斜杠重定向用的是相对路径、OAuth 发现端点被故意关闭。
- 所以放在任何反代后面都不会被带歪，换域名也不用改配置。

> 加反代时：把穿透的目标改成反代的端口，给反代配一条
> `/notify-hub/*` → 本服务 MCP 端口的**原样转发**规则就行。

## 本机验证不了的部分（重要）

> 2026-12-24 更新：服务已在 NAS 上部署运行。下面保留开发机无法自动验证、需按实际部署逐项确认的清单；实际部署与验收记录放在私有运维记录里，不写进本仓库。

这台开发机**没有 Docker**，所以下面几件事我在本机**没有验证过**，不假装验证过。
到 NAS 上按“怎么确认成功”一栏自己确认。

1. **构建镜像**：没跑过 `docker compose build`，所以不保证镜像一定构建成功。
   - 到 NAS 上确认：`docker compose build` 正常结束且无报错；
     `docker compose images` 能看到 `notify-hub`。
   - 已知风险：`Dockerfile` 里的 uv 镜像已固定版本号（`ghcr.io/astral-sh/uv:0.12.21`），
     构建可复现；但它终究要从外网拉这个镜像，NAS 若拉不动，可改用 `pip install uv`
     或换一个能拉动的来源。
2. **起容器**：没起过，所以没验证过进程真的监听两个端口。
   - 到 NAS 上确认：`docker compose ps` 里 State 是 `Up`、健康状态是 `healthy`；
     `docker compose logs` 里能看到 `notify-hub 已启动：公网端口 8080（/mcp），内网端口 8081…`
     （设了 `PATH_PREFIX` 的话，日志里会直接打上真实路径，以日志为准）。
3. **真发一条通知**：从没真发到手机（本机的测试用假的转发层，绝不真发）。
   - 到 NAS 上确认：步骤 6 的 `curl` 返回 `{"id": …, "status": "已发", "delivered": true}`，手机真的收到。
4. **重启后补发未发的消息**：只能在 NAS 上测（规格里也把这条列为部署后要实测的点）。
   - 测法：排一条一两分钟后的**消息**，到点前 `docker compose restart`，等过了发送时间
     看是否补发。预期会补发，因为排期存在数据库里，不在内存里。
5. **端口边界与穿透**：只映射 8080 是否真的对外、8081 是否只在内网，只能在配好穿透后
   从外部实际打一下确认。
6. **优雅关机**：容器收到 `SIGTERM` 时两个端口是否都干净退出，本机没验证。

## 本机验证了什么

- 新增的部署产物检查测试通过（`tests/test_deploy_artifacts.py`）：Dockerfile 基础镜像
  与锁文件、compose 的两个端口映射、数据卷与 `NOTIFY_DB`、免令牌健康检查、令牌只从
  环境变量来、`.env.example` 无真令牌、`.env` 进了 `.gitignore` 与 `.dockerignore`、
  部署文档包含必需步骤。
- 全部单元与集成测试继续通过（2026-10-12 复核：61 个，全绿）。

## 故障排查

- `docker compose` 报 `NOTIFY_TOKEN 未设置`：`.env` 没填或没从 `.env.example` 复制。
- 容器起不来：`docker compose logs` 看是不是端口 8080/8081 被占用。
- 健康检查 `unhealthy`：内网端口没起来，看日志。
- 手机收不到：`GET /messages` 看该消息的 `last_error`。Apprise 地址写错会记成
  “通道地址无效”，网络问题会记成连接错误。
- **一直 401**：先怀疑 `.env` 存成了 CRLF（见步骤 3），令牌末尾多了个 `\r`；再确认
  调用方用的令牌和 `.env` 里的一致。
- **消息状态是“失败”，`last_error` 是连接错误**：容器出不了网，按步骤 6 的连通性
  自检查。
- **只有自建 ntfy 收不到，其它通道正常**：ntfy 和本服务在同一台机器时，容器回不到
  宿主机 LAN IP。见步骤 2 里的说明：ntfy 绑 `0.0.0.0`，地址用 `host.docker.internal`。
- **Bark 偶尔失败**：Bark 走公网，网络抖动时会失败。**服务不重试**（见 ADR 0010），
  所以一次抖动就是这条消息失败。偶尔一次不用管，频繁出现就要查那台机器的网络或代理。
  需要兜住抖动的是**调用方**：自己决定重试几次。
- **pi 连不上 MCP**：依次确认穿透映射的是 8080、URL 里的路径是
  `PATH_PREFIX + /mcp`（例如 `https://域名/notify-hub/mcp`）、跑 pi 那台电脑上的
  `NOTIFY_TOKEN` 已设好、且已经 `/reload`。
- **改了 `PATH_PREFIX` 后 pi 报 404**：pi 里的 URL 没跟着改；或者改了 `.env` 但没
  `docker compose up -d` 重建容器（不重建读不到新环境变量）。
- **服务没反应、`docker compose ps` 显示 unhealthy**：看 `docker compose logs`，
  多半是 8081 没起来或 `/data` 目录不可写。
