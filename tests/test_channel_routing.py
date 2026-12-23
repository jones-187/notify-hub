"""按通道分组（life / work）分流，以及企微机器人通道直连。

接缝是 HTTP / MCP 边界与 Store 的公开接口；企微转发用一个假 opener 验证请求与 errcode 校验。
"""

import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from notify_hub.forwarder import AppriseForwarder
from notify_hub.scheduler import tick
from notify_hub.store import Store

pytestmark = pytest.mark.anyio

AUTH = {"Authorization": "Bearer test-token"}
TZ = ZoneInfo("Asia/Shanghai")

OLD_SCHEMA = """
CREATE TABLE channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apprise_url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    channel_results TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    channels TEXT NOT NULL DEFAULT '[]',
    scheduled_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class FakeWeComResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_store_resolves_life_default_work_and_multi_group(tmp_path):
    store = Store(tmp_path / "notify.db")
    bark_id = store.add_channel("bark://example.com/key")
    ntfy_id = store.add_channel("ntfy://example.com/topic")
    company_id = store.add_channel("wecombot://demo-key", groups=["work"])
    both_id = store.add_channel("fake://both", groups=["life", "work"])
    store.add_channel("fake://disabled", enabled=False, groups=["work"])

    # 不传 group => 默认 life 分组（存量通道），不含只在 work 里的公司企微。
    assert [c.id for c in store.resolve_group()] == [bark_id, ntfy_id, both_id]
    assert [c.id for c in store.resolve_group("life")] == [bark_id, ntfy_id, both_id]
    # 显式 work 只发 work 分组，禁用通道不投递；同一通道可在两个分组里。
    assert [c.id for c in store.resolve_group("work")] == [company_id, both_id]

    # 改变分组后，下一次解析跟着变。
    store.set_channel_groups(both_id, ["work"])
    assert [c.id for c in store.resolve_group("life")] == [bark_id, ntfy_id]
    assert [c.id for c in store.resolve_group("work")] == [company_id, both_id]


def test_store_rejects_unknown_empty_or_wrong_type_group(tmp_path):
    store = Store(tmp_path / "notify.db")
    store.add_channel("fake://life")
    disabled_work = store.add_channel("fake://work", enabled=False, groups=["work"])

    assert disabled_work == 2
    for bad in ("missing", "work", "", "   ", 123, ["work"]):
        with pytest.raises(ValueError):
            store.resolve_group(bad)


def test_store_returns_empty_when_no_enabled_channel_and_group_omitted(tmp_path):
    """兼容旧行为：完全没有任何启用通道且未指定分组时返回空，走失败消息记录。"""
    store = Store(tmp_path / "notify.db")
    store.add_channel("fake://disabled", enabled=False)

    assert store.resolve_group() == []
    with pytest.raises(ValueError):
        store.resolve_group("life")


def test_store_migrates_old_channels_table_into_life_group(tmp_path):
    db_path = tmp_path / "notify.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(OLD_SCHEMA)
    conn.execute("INSERT INTO channels (apprise_url) VALUES ('fake://legacy')")
    conn.commit()
    conn.close()

    store = Store(db_path)
    legacy = store.list_enabled_channels()[0]
    assert legacy.id == 1
    assert legacy.groups == ("life",)
    company_id = store.add_channel("wecombot://demo-key", groups=["work"])

    assert [c.id for c in store.resolve_group()] == [1]
    assert [c.id for c in store.resolve_group("work")] == [company_id]


async def test_internal_notify_uses_life_group_by_default(client, store, forwarder):
    store.add_channel("fake://bark")
    store.add_channel("fake://ntfy")
    store.add_channel("fake://company", groups=["work"])

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    assert sorted(call["apprise_url"] for call in forwarder.calls) == [
        "fake://bark",
        "fake://ntfy",
    ]
    assert store.get_message(resp.json()["id"]).channels == [1, 2]


async def test_internal_notify_sends_only_to_selected_group(client, store, forwarder):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", groups=["work"])
    store.add_channel("fake://both", groups=["life", "work"])

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "group": "work"},
        headers=AUTH,
    )

    assert resp.status_code == 200
    assert sorted(call["apprise_url"] for call in forwarder.calls) == [
        "fake://both",
        "fake://company",
    ]
    assert store.get_message(resp.json()["id"]).channels == [2, 3]


async def test_internal_notify_rejects_bad_group_without_sending_or_recording(
    client, store, forwarder
):
    store.add_channel("fake://bark")
    store.add_channel("fake://disabled-work", enabled=False, groups=["work"])

    for bad in ("missing", "work", "", "   ", 123, ["work"]):
        resp = await client.post(
            "/notify",
            json={"title": "标题", "body": "正文", "group": bad},
            headers=AUTH,
        )
        assert resp.status_code == 400, bad

    assert forwarder.calls == []
    assert store.list_messages() == []


async def test_mcp_send_and_schedule_accept_group(mcp, store, forwarder):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", groups=["work"])

    default_result = await mcp.call_tool(
        "send_message", {"title": "标题", "body": "正文"}
    )
    selected = await mcp.call_tool(
        "send_message",
        {"title": "标题", "body": "正文", "group": "work"},
    )
    scheduled = await mcp.call_tool(
        "schedule_message",
        {
            "title": "排期",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
            "group": "work",
        },
    )

    assert default_result["isError"] is False
    assert selected["isError"] is False
    assert scheduled["isError"] is False
    assert forwarder.call_counts() == {
        "fake://bark": 1,
        "fake://company": 1,
    }
    assert store.get_message(mcp.json(default_result)["id"]).channels == [1]
    assert store.get_message(mcp.json(selected)["id"]).channels == [2]
    scheduled_row = store.get_message(mcp.json(scheduled)["id"])
    assert scheduled_row.channels == [2]
    assert scheduled_row.scheduled_at == "2026-10-13T01:30:00+00:00"


async def test_mcp_unknown_group_returns_tool_error_and_records_nothing(
    mcp, store, forwarder
):
    store.add_channel("fake://company", groups=["work"])

    sent = await mcp.call_tool(
        "send_message",
        {"title": "标题", "body": "正文", "group": "missing"},
    )
    scheduled = await mcp.call_tool(
        "schedule_message",
        {
            "title": "标题",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
            "group": "missing",
        },
    )

    assert sent["isError"] is True
    assert scheduled["isError"] is True
    assert forwarder.calls == []
    assert store.list_messages() == []


async def test_scheduled_message_keeps_resolved_channels_after_group_changes(
    store, forwarder, now
):
    store.add_channel("fake://life")
    work_id = store.add_channel("fake://company", groups=["work"])
    message_id = store.schedule_message(
        "标题", "正文", [c.id for c in store.resolve_group("work")], now, now=now
    )
    store.set_channel_groups(work_id, ["life"])

    await tick(store, forwarder, now=lambda: now)

    assert [call["apprise_url"] for call in forwarder.calls] == ["fake://company"]
    assert store.get_message(message_id).channels == [work_id]


def test_wecom_forwarder_sends_markdown_and_checks_errcode():
    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeWeComResponse({"errcode": 0, "errmsg": "ok"})

    forwarder = AppriseForwarder(timeout=3, opener=opener)
    result = forwarder.send(
        "wecombot://demo-key", "标题", "正文", bark_group="ignored-for-wecom"
    )

    assert result.success is True
    assert captured["url"] == (
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo-key"
    )
    assert captured["timeout"] == 3
    assert captured["body"] == {
        "msgtype": "markdown",
        "markdown": {"content": "## 标题\n\n正文"},
    }


def test_wecom_forwarder_fails_when_errcode_is_nonzero():
    def opener(request, timeout):
        return FakeWeComResponse({"errcode": 93000, "errmsg": "invalid webhook"})

    forwarder = AppriseForwarder(opener=opener)
    result = forwarder.send("wecombot://demo-key", "标题", "正文")

    assert result.success is False
    assert "93000" in result.error
    assert "invalid webhook" in result.error
    assert "demo-key" not in result.error


def test_wecom_forwarder_accepts_native_webhook_url():
    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        return FakeWeComResponse({"errcode": 0, "errmsg": "ok"})

    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=native-key"
    result = AppriseForwarder(opener=opener).send(url, "标题", "正文")

    assert result.success is True
    assert captured["url"] == url
