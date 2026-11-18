"""投递语义：每条通道只发一次（不重试），通道之间并发，失败原因入库。

重发是**调用方**的策略，不是服务的：只有调用方知道重发的后果
（Stable Pool 30 分钟一轮、路由器从不重发、AI 的提醒是一次性的）。
接缝是服务的 HTTP 边界；转发层出口由测试注入。
"""

import pytest

pytestmark = pytest.mark.anyio

AUTH = {"Authorization": "Bearer test-token"}


async def test_failed_channel_is_called_exactly_once(client, store, forwarder):
    """服务不替调用方重试：一条通道一次投递尝试，就一次。"""
    store.add_channel("fake://broken")
    forwarder.fail_urls = {"fake://broken"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    assert forwarder.call_counts() == {"fake://broken": 1}
    assert resp.json()["delivered"] is False


async def test_successful_channel_is_not_resent(client, store, forwarder):
    store.add_channel("fake://ok")
    store.add_channel("fake://broken")
    forwarder.fail_urls = {"fake://broken"}

    await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert forwarder.call_counts() == {"fake://ok": 1, "fake://broken": 1}


async def test_flaky_channel_is_not_saved_by_a_retry(client, store, forwarder):
    """一次抖动就是一次失败——这是去掉重试后必须接受的代价，写进测试免得被当成 bug。"""
    store.add_channel("fake://flaky")
    forwarder.fail_times = {"fake://flaky": 1}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert forwarder.call_counts() == {"fake://flaky": 1}
    assert resp.json()["delivered"] is False


async def test_attempts_is_always_one(client, store, forwarder):
    store.add_channel("fake://broken")
    forwarder.fail_urls = {"fake://broken"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    stored = store.get_message(resp.json()["id"])
    assert stored.status == "失败"
    assert stored.attempts == 1
    assert stored.last_error == "发送失败：fake://broken"
    assert stored.channel_results == [
        {"channel_id": 1, "success": False, "error": "发送失败：fake://broken", "attempts": 1}
    ]


async def test_channels_are_delivered_concurrently(client, store, forwarder):
    """两条通道互不相干，串行等只让最坏耗时翻倍。

    用屏障取证：两个通道必须同时在发送中才能配对放行；串行永远凑不齐，会超时报错。
    """
    import threading

    store.add_channel("fake://one")
    store.add_channel("fake://two")
    forwarder.barrier = threading.Barrier(2, timeout=2)

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    assert resp.json()["delivered"] is True
    assert sorted(forwarder.calls, key=lambda c: c["apprise_url"]) == [
        {"apprise_url": "fake://one", "title": "标题", "body": "正文", "priority": "normal"},
        {"apprise_url": "fake://two", "title": "标题", "body": "正文", "priority": "normal"},
    ]


async def test_channel_results_keep_the_channel_order(client, store, forwarder):
    """并发不等于乱序：写库的 channel_results 必须按通道表顺序，便于对照。"""
    store.add_channel("fake://first")
    store.add_channel("fake://second")

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    stored = store.get_message(resp.json()["id"])
    assert [r["channel_id"] for r in stored.channel_results] == [1, 2]


async def test_a_channel_that_raises_does_not_take_down_the_others(
    client, store, forwarder
):
    """并发会把「一条通道抛异常」从「只影响它自己」变成「能带走全部」。

    所以每条通道的异常必须就地转成它自己的失败结果——否则一条坏通道会让整条
    消息连另外几家的通知一起丢掉。
    """
    store.add_channel("fake://ok")
    store.add_channel("fake://boom")
    forwarder.raise_urls = {"fake://boom"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    body = resp.json()
    assert forwarder.call_counts()["fake://ok"] == 1
    assert body["delivered"] is False
    assert "假转发层炸了" in body["last_error"]


async def test_a_raising_channel_is_recorded_as_its_own_failure(
    client, store, forwarder
):
    store.add_channel("fake://ok")
    store.add_channel("fake://boom")
    forwarder.raise_urls = {"fake://boom"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    stored = store.get_message(resp.json()["id"])
    assert [(r["channel_id"], r["success"]) for r in stored.channel_results] == [
        (1, True),
        (2, False),
    ]
