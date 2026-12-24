"""转发层：把一条消息送到多个通道。

真正的发送通过 Apprise 库完成（企业微信机器人走直连校验）；测试注入假的转发层出口。
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

import anyio
import apprise

from notify_hub.channel_params import (
    DEFAULT_LEVEL,
    apply_group,
    apply_priority,
)

WECOM_WEBHOOK_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={key}"
WECOM_MARKDOWN_LIMIT_BYTES = 4096
WECOM_TRUNCATE_MARKER = "\n\n> ...(截断)"


@dataclass(frozen=True)
class DeliveryResult:
    """一个通道一次发送的结果。"""

    success: bool
    error: str | None = None


@dataclass(frozen=True)
class ChannelDelivery:
    """一个通道发送的最终结果，连同通道编号与尝试次数。"""

    channel_id: int
    success: bool
    error: str | None = None
    attempts: int = 1


class Forwarder(Protocol):
    """转发层出口。每个通道每次尝试调用一次。

    `group` 是**可选**的消息级参数，代表「这条消息想归到哪个 Bark 通知分组」。
    它不是所有通道都有的概念（Bark 有、ntfy 没有），所以实现方必须做到：不认这个参数
    的通道照常发送，只是不带上它——**绝不能因为某条通道没有通知分组就把消息丢掉或报错**。

    它和分流用的推送范围 `scope`（life / work）不是同一件事：推送范围在入口层已经
    解析成具体通道，不会传到转发层。
    """

    def send(
        self,
        apprise_url: str,
        title: str,
        body: str,
        priority: str,
        group: str | None = None,
    ) -> DeliveryResult: ...


def _is_wecom_bot_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "wecombot":
        return True
    return parts.hostname == "qyapi.weixin.qq.com" and "/cgi-bin/webhook/send" in parts.path


def channel_type(apprise_url):
    """给查询结果用的通道类型名，不暴露地址本身。"""
    if _is_wecom_bot_url(apprise_url):
        return "wecom"
    scheme = urllib.parse.urlsplit(apprise_url).scheme.lower()
    if scheme in ("bark", "barks"):
        return "bark"
    if scheme in ("ntfy", "ntfys"):
        return "ntfy"
    return scheme or "unknown"


def _wecom_key(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "wecombot":
        return parts.netloc or (
            urllib.parse.parse_qs(parts.query).get("key") or [""]
        )[0]
    return (urllib.parse.parse_qs(parts.query).get("key") or [""])[0]


def _escape_markdown_backslashes(text):
    """企微 markdown 把单个反斜杠当转义符吃掉，正文里要写两遍才能显示。"""
    return text.replace("\\", "\\\\")


def _wecom_content(title, body):
    clean_title = " ".join(_escape_markdown_backslashes(title or "").splitlines()).strip()
    clean_body = _escape_markdown_backslashes(body or "").rstrip("\n")
    if clean_title and clean_body:
        content = f"## {clean_title}\n\n{clean_body}"
    else:
        content = f"## {clean_title}" if clean_title else clean_body
    raw = content.encode("utf-8")
    if len(raw) <= WECOM_MARKDOWN_LIMIT_BYTES:
        return content
    marker = WECOM_TRUNCATE_MARKER
    cut = max(0, WECOM_MARKDOWN_LIMIT_BYTES - len(marker.encode("utf-8")))
    return raw[:cut].decode("utf-8", "ignore") + marker


class AppriseForwarder:
    """真实的转发层出口：普通通道用 Apprise 库发送，企微机器人走直连校验。

    Apprise 的 wecombot 插件会丢掉标题，且 HTTP 200 时不检查企微 errcode；
    所以 wecombot:// 与企微原生 webhook 地址由本类直接发 markdown 并校验 errcode。
    同步阻塞，由调用方放到线程池里执行。
    """

    def __init__(self, timeout=5, opener=None):
        self._timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def send(self, apprise_url, title, body, priority=DEFAULT_LEVEL, group=None):
        if _is_wecom_bot_url(apprise_url):
            return self._send_wecom(apprise_url, title, body)
        # 两个参数都先翻译进通道地址：Apprise 没有消息级参数，见 channel_params 模块。
        # apply_group 自己处理「这条通道不认分组」和「调用方没给分组」两种情况，
        # 都是原样返回地址（消息照发），所以这里不需要分支。
        url = apply_group(apply_priority(apprise_url, priority), group)
        apprise_obj = apprise.Apprise()
        if not apprise_obj.add(url):
            # 错误信息只回带原始地址：拼过参数的地址里可能有调用方给的通知分组值。
            return DeliveryResult(success=False, error=f"通道地址无效：{apprise_url}")
        with apprise_obj.notify(
            title=title, body=body, timeout=self._timeout
        ) as result:
            if result.status == apprise.AppriseResultStatus.SUCCESS:
                return DeliveryResult(success=True)
            return DeliveryResult(success=False, error=self._failure_text(result))

    def _send_wecom(self, apprise_url, title, body):
        key = _wecom_key(apprise_url)
        if not key:
            return DeliveryResult(success=False, error="企微通道地址无效")
        payload = {
            "msgtype": "markdown",
            "markdown": {"content": _wecom_content(title, body)},
        }
        request = urllib.request.Request(
            WECOM_WEBHOOK_URL.format(key=key),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                raw = response.read()
            data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as error:
            return DeliveryResult(False, f"企微 HTTP {error.code}")
        except Exception as error:
            detail = str(error).replace(key, "***")
            return DeliveryResult(False, f"企微请求失败：{detail}")
        if not isinstance(data, dict):
            return DeliveryResult(False, "企微返回的数据格式不正确")
        errcode = data.get("errcode")
        errmsg = str(data.get("errmsg") or "")
        if errcode != 0:
            return DeliveryResult(
                False, f"企微返回错误：errcode={errcode}，errmsg={errmsg}"
            )
        return DeliveryResult(success=True)

    @staticmethod
    def _failure_text(result):
        messages = [str(entry.message) for entry in result.logs()]
        return "; ".join(messages) or "发送失败"


async def deliver(
    forwarder: Forwarder,
    channels,
    title,
    body,
    *,
    priority=DEFAULT_LEVEL,
    group=None,
):
    """把一条消息发给每个通道，返回每个通道的结果（顺序与 channels 一致）。

    **每条通道只尝试一次，绝不重试。** 重发是调用方的策略：只有调用方知道重发的
    后果（某个监控 30 分钟一轮、路由器从不重发、AI 的提醒是一次性的）。服务替它
    重试等于拿走这个判断，还会让「请求多久返回」变成不可预测——同步重试曾让最坏
    等待拉到几十秒，调用方先超时、服务其实还在发，于是同一条消息被推两遍。

    **通道之间并发**：它们互不相干，串行等只让最坏耗时从「最慢的一条」变成「全部之和」。
    发送放到线程池里执行，不阻塞事件循环。
    """
    if not channels:
        return []
    results = [None] * len(channels)

    async def send_one(index, channel):
        try:
            result = await anyio.to_thread.run_sync(
                forwarder.send,
                channel.apprise_url,
                title,
                body,
                priority,
                group,
            )
            succeeded, error = result.success, result.error
        except Exception as raised:
            # 一条通道炸了不该带走别的通道：就地转成这条通道的失败结果。
            succeeded, error = False, str(raised)
        results[index] = ChannelDelivery(
            channel_id=channel.id, success=succeeded, error=error, attempts=1
        )

    async with anyio.create_task_group() as task_group:
        for index, channel in enumerate(channels):
            task_group.start_soon(send_one, index, channel)
    return results
