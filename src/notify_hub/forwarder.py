"""转发层：把一条消息送到多个通道。

真正的发送通过 Apprise 库完成；测试注入假的转发层出口。
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

import anyio
import apprise

from notify_hub.priority import DEFAULT_LEVEL, apply_priority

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
    """转发层出口。每个通道每次尝试调用一次。"""

    def send(
        self, apprise_url: str, title: str, body: str, priority: str
    ) -> DeliveryResult: ...


def _is_wecom_bot_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "wecombot":
        return True
    return parts.hostname == "qyapi.weixin.qq.com" and "/cgi-bin/webhook/send" in parts.path


def _wecom_key(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "wecombot":
        return parts.netloc or (
            urllib.parse.parse_qs(parts.query).get("key") or [""]
        )[0]
    return (urllib.parse.parse_qs(parts.query).get("key") or [""])[0]


def _wecom_content(title, body):
    clean_title = " ".join((title or "").splitlines()).strip()
    clean_body = (body or "").rstrip("\n")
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

    def send(self, apprise_url, title, body, priority=DEFAULT_LEVEL):
        if _is_wecom_bot_url(apprise_url):
            return self._send_wecom(apprise_url, title, body)
        apprise_obj = apprise.Apprise()
        if not apprise_obj.add(apply_priority(apprise_url, priority)):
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


# 失败后重试的间隔（秒），逐次递增；共重试 3 次。
DEFAULT_RETRY_DELAYS = (1.0, 2.0, 4.0)


async def deliver(
    forwarder: Forwarder,
    channels,
    title,
    body,
    *,
    priority=DEFAULT_LEVEL,
    retry_delays=DEFAULT_RETRY_DELAYS,
    wait=anyio.sleep,
):
    """逐通道发送一条消息，返回每个通道的最终结果。

    发送放到线程池里执行，不阻塞请求处理。
    只有失败的通道会重试：重试间隔取自 retry_delays（递增），
    成功的通道只发一次，绝不重发。等待函数可注入，测试不真等。
    """
    deliveries = []
    for channel in channels:
        result, attempts = await _deliver_with_retry(
            forwarder, channel, title, body, priority, retry_delays, wait
        )
        deliveries.append(
            ChannelDelivery(
                channel_id=channel.id,
                success=result.success,
                error=result.error,
                attempts=attempts,
            )
        )
    return deliveries


async def _deliver_with_retry(
    forwarder: Forwarder, channel, title, body, priority, retry_delays, wait
):
    attempt = 0
    while True:
        result = await anyio.to_thread.run_sync(
            forwarder.send, channel.apprise_url, title, body, priority
        )
        attempt += 1
        if result.success or attempt > len(retry_delays):
            return result, attempt
        await wait(retry_delays[attempt - 1])
