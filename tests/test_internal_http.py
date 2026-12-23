import pytest

pytestmark = pytest.mark.anyio

AUTH = {"Authorization": "Bearer test-token"}


async def test_healthz_returns_ok_without_token(client):
    resp = await client.get("/healthz")

    assert resp.status_code == 200
    assert resp.text == "ok"


async def test_notify_without_token_returns_401(client):
    resp = await client.post("/notify", json={"title": "标题", "body": "正文"})

    assert resp.status_code == 401


async def test_notify_with_wrong_token_returns_401(client):
    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文"},
        headers={"Authorization": "Bearer wrong-token"},
    )

    assert resp.status_code == 401


async def test_notify_sends_to_channel_and_returns_message_id(client, store, forwarder):
    store.add_channel("fake://channel-one")

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    assert isinstance(resp.json()["id"], int)
    assert forwarder.calls == [
        {"apprise_url": "fake://channel-one", "title": "标题", "body": "正文", "priority": "normal"}
    ]


async def test_notify_sends_to_all_enabled_channels_and_records_results(
    client, store, forwarder
):
    store.add_channel("fake://enabled-one")
    store.add_channel("fake://disabled", enabled=False)
    store.add_channel("fake://enabled-two")

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )
    message_id = resp.json()["id"]

    assert [call["apprise_url"] for call in forwarder.calls] == [
        "fake://enabled-one",
        "fake://enabled-two",
    ]
    stored = store.get_message(message_id)
    assert stored.status == "已发"
    assert stored.channel_results == [
        {"channel_id": 1, "success": True, "error": None, "attempts": 1},
        {"channel_id": 3, "success": True, "error": None, "attempts": 1},
    ]


async def test_notify_records_failed_channel_and_still_delivers_others(
    client, store, forwarder
):
    store.add_channel("fake://ok")
    store.add_channel("fake://broken")
    forwarder.fail_urls = {"fake://broken"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )
    message_id = resp.json()["id"]

    assert forwarder.call_counts() == {"fake://ok": 1, "fake://broken": 1}
    stored = store.get_message(message_id)
    assert stored.status == "失败"
    assert stored.channel_results == [
        {"channel_id": 1, "success": True, "error": None, "attempts": 1},
        {
            "channel_id": 2,
            "success": False,
            "error": "发送失败：fake://broken",
            "attempts": 1,
        },
    ]


async def test_notify_reports_delivered_true_when_every_channel_succeeds(client, store):
    """调用方要能一眼看出「到底发出去没有」，不必再去查 /messages。"""
    store.add_channel("fake://ok")

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["delivered"] is True
    assert body["status"] == "已发"
    assert "last_error" not in body


async def test_notify_reports_delivered_false_when_a_channel_fails(
    client, store, forwarder
):
    """通道失败仍是 200（不改 HTTP 语义），但 delivered 必须是 false。

    宁可让调用方以为没发出去而重发一次，也不能让它以为发出去了而丢告警。
    """
    store.add_channel("fake://ok")
    store.add_channel("fake://broken")
    forwarder.fail_urls = {"fake://broken"}

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["delivered"] is False
    assert body["status"] == "失败"
    assert body["last_error"]


async def test_notify_carries_bark_group_to_the_forwarder(client, store, forwarder):
    """Bark 通知分组是从 HTTP 入口一路带到转发层的；具体拼进地址见 test_group.py。"""
    store.add_channel("fake://one")
    store.add_channel("fake://two")

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "bark_group": "StablePool"},
        headers=AUTH,
    )

    assert resp.status_code == 200
    assert [call.get("bark_group") for call in forwarder.calls] == [
        "StablePool",
        "StablePool",
    ]


async def test_notify_without_bark_group_leaves_channel_address_untouched(
    client, store, forwarder
):
    """不传通知分组 = 行为完全不变（路由器那条链一个字段都不会少也不会多）。"""
    store.add_channel("bark://api.example.com/device-key")

    await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert "bark_group" not in forwarder.calls[0]


async def test_notify_with_no_enabled_channel_is_not_delivered(client):
    """一条通道都没有 = 一条也没发出去，不能因为 all([]) 为真就说“已发”。"""
    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["delivered"] is False
    assert body["status"] == "失败"
    assert body["last_error"] == "没有启用中的通道"
