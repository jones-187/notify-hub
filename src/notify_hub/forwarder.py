"""转发层：把一条消息送到多个通道。

真正的发送通过 Apprise 库完成；测试注入假的转发层出口。
"""

from dataclasses import dataclass
from typing import Protocol

import anyio
import apprise

from notify_hub.channel_params import DEFAULT_LEVEL, apply_group, apply_priority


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

    `group` 是**可选**的消息级参数，代表「这条消息想归到哪个通知分组」。它不是所有
    通道都有的概念（Bark 有、ntfy 没有），所以实现方必须做到：不认这个参数的通道
    照常发送，只是不带上它——**绝不能因为某条通道没有分组就把消息丢掉或报错**。
    """

    def send(
        self,
        apprise_url: str,
        title: str,
        body: str,
        priority: str,
        group: str | None = None,
    ) -> DeliveryResult: ...


class AppriseForwarder:
    """真实的转发层出口：用 Apprise 库发送。

    同步阻塞，由调用方放到线程池里执行。
    """

    def __init__(self, timeout=5):
        self._timeout = timeout

    def send(self, apprise_url, title, body, priority=DEFAULT_LEVEL, group=None):
        # 两个参数都先翻译进通道地址：Apprise 没有消息级参数，见 channel_params 模块。
        # apply_group 自己处理「这条通道不认分组」和「调用方没给分组」两种情况，
        # 都是原样返回地址（消息照发），所以这里不需要分支。
        url = apply_group(apply_priority(apprise_url, priority), group)
        apprise_obj = apprise.Apprise()
        if not apprise_obj.add(url):
            # 错误信息只回带原始地址：拼过参数的地址里可能有调用方给的分组值。
            return DeliveryResult(success=False, error=f"通道地址无效：{apprise_url}")
        with apprise_obj.notify(
            title=title, body=body, timeout=self._timeout
        ) as result:
            if result.status == apprise.AppriseResultStatus.SUCCESS:
                return DeliveryResult(success=True)
            return DeliveryResult(success=False, error=self._failure_text(result))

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
                forwarder.send, channel.apprise_url, title, body, priority, group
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
