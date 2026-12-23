"""把消息交给转发层，并把结果汇总后记进排期层。"""

from dataclasses import dataclass

from notify_hub.forwarder import deliver
from notify_hub.channel_params import DEFAULT_LEVEL
from notify_hub.store import STATUS_FAILED, STATUS_SENT

# 一个启用中的通道都没有时，消息一条也发不出去，记这个原因。
NO_ENABLED_CHANNEL_ERROR = "没有启用中的通道"


@dataclass(frozen=True)
class Sent:
    """一条立即发送消息的结果。

    delivered 是给**机器**看的那个问题的答案：「发出去没有」。
    只有每条启用中的通道都成功才为真——宁可让调用方以为没发出去而重发一次，
    也不能让它以为发出去了而丢掉告警。status 是给人看的中文状态。
    """

    id: int
    status: str
    last_error: str | None = None

    @property
    def delivered(self):
        return self.status == STATUS_SENT


def summarize_deliveries(deliveries):
    """把逐通道结果汇总成消息级的状态、尝试次数与最后错误。

    没有任何通道（例如一个都没启用）时算失败：一条都没发出去，
    不能因为 all([]) 为真就把消息标成“已发”。
    """
    if not deliveries:
        return STATUS_FAILED, 0, NO_ENABLED_CHANNEL_ERROR
    status = STATUS_SENT if all(d.success for d in deliveries) else STATUS_FAILED
    attempts = max(d.attempts for d in deliveries)
    last_error = next((d.error for d in reversed(deliveries) if not d.success), None)
    return status, attempts, last_error


async def send_now(
    store,
    forwarder,
    title,
    body,
    *,
    priority=DEFAULT_LEVEL,
    group=None,
    bark_group=None,
):
    """把一条消息发给 `group` 分组解析出的通道，返回发送结果（含消息编号）。

    group 是通道分组（默认 life，例如 work），在 store.resolve_group 里解析成具体通道；
    分组不存在或没有启用通道时抛出 ValueError，由入口转成 400 / ToolError。

    bark_group 可选，是 Bark 的通知分组（手机端折叠用）；只影响认这个概念的通道
    （Bark），其余通道照常发送。不传就是什么都不做。
    """
    channels = store.resolve_group(group)
    deliveries = await deliver(
        forwarder,
        channels,
        title,
        body,
        priority=priority,
        bark_group=bark_group,
    )
    status, attempts, last_error = summarize_deliveries(deliveries)
    message_id = store.add_message(
        title,
        body,
        status,
        deliveries,
        attempts=attempts,
        last_error=last_error,
        priority=priority,
    )
    return Sent(id=message_id, status=status, last_error=last_error)
