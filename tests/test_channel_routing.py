"""按通道名称分流与默认通道。

接缝仍是 HTTP / MCP 边界；企微转发用一个假 opener 验证请求与 errcode 校验。
"""

import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from notify_hub.forwarder import AppriseForwarder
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


def test_store_resolves_default_and_named_channels(tmp_path):
    store = Store(tmp_path / "notify.db")
    bark_id = store.add_channel("bark://example.com/key", name="bark")
    company_id = store.add_channel(
        "wecombot://demo-key", name="company", default=False
    )
    store.add_channel("fake://disabled", name="old", enabled=False)

    # 存量通道属于默认通道；公司企微不在默认集合里，只在显式指定时发。
    assert [c.id for c in store.resolve_channels()] == [bark_id]
    assert [c.id for c in store.resolve_channels(["company"])] == [company_id]
    assert [c.id for c in store.resolve_channels(["company", "bark"])] == [
        company_id,
        bark_id,
    ]

    store.set_channel_default("company", True)
    assert [c.name for c in store.resolve_channels()] == ["bark", "company"]
    store.set_channel_default("company", False)
    assert [c.name for c in store.resolve_channels()] == ["bark"]

    with pytest.raises(ValueError, match="通道名称已存在"):
        store.add_channel("fake://dup", name="company")
    with pytest.raises(ValueError, match="不存在或未启用"):
        store.resolve_channels(["missing"])
    with pytest.raises(ValueError, match="不存在或未启用"):
        store.resolve_channels(["old"])
    with pytest.raises(ValueError, match="不能为空"):
        store.resolve_channels([])


def test_store_migrates_old_channels_table(tmp_path):
    db_path = tmp_path / "notify.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(OLD_SCHEMA)
    conn.execute("INSERT INTO channels (apprise_url) VALUES ('fake://legacy')")
    conn.commit()
    conn.close()

    store = Store(db_path)
    legacy = store.list_enabled_channels()[0]
    assert legacy.id == 1
    assert legacy.name is None
    assert legacy.is_default is True
    company_id = store.add_channel(
        "wecombot://demo-key", name="company", default=False
    )
    assert [c.id for c in store.resolve_channels()] == [1]
    assert [c.id for c in store.resolve_channels(["company"])] == [company_id]


async def test_internal_notify_uses_default_channels_when_channels_omitted(
    client, store, forwarder
):
    store.add_channel("fake://bark", name="bark")
    store.add_channel("fake://ntfy", name="ntfy")
    store.add_channel("fake://company", name="company", default=False)

    resp = await client.post(
        "/notify", json={"title": "标题", "body": "正文"}, headers=AUTH
    )

    assert resp.status_code == 200
    assert [call["apprise_url"] for call in forwarder.calls] == [
        "fake://bark",
        "fake://ntfy",
    ]
    stored = store.get_message(resp.json()["id"])
    assert stored.channels == [1, 2]


async def test_internal_notify_sends_only_to_selected_channel_names(
    client, store, forwarder
):
    store.add_channel("fake://bark", name="bark")
    store.add_channel("fake://company", name="company", default=False)

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "channels": ["company"]},
        headers=AUTH,
    )

    assert resp.status_code == 200
    assert [call["apprise_url"] for call in forwarder.calls] == ["fake://company"]
    stored = store.get_message(resp.json()["id"])
    assert stored.channels == [2]


async def test_internal_notify_rejects_unknown_or_empty_channels(
    client, store, forwarder
):
    store.add_channel("fake://company", name="company", default=False)

    missing = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "channels": ["missing"]},
        headers=AUTH,
    )
    empty = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "channels": []},
        headers=AUTH,
    )
    wrong_type = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "channels": "company"},
        headers=AUTH,
    )

    assert missing.status_code == 400
    assert "不存在或未启用" in missing.json()["error"]
    assert empty.status_code == 400
    assert wrong_type.status_code == 400
    assert forwarder.calls == []
    assert store.list_messages() == []


async def test_mcp_send_and_schedule_accept_channels(mcp, store, forwarder):
    store.add_channel("fake://bark", name="bark")
    store.add_channel("fake://company", name="company", default=False)

    default_result = await mcp.call_tool(
        "send_message", {"title": "标题", "body": "正文"}
    )
    selected = await mcp.call_tool(
        "send_message",
        {"title": "标题", "body": "正文", "channels": ["company"]},
    )
    scheduled = await mcp.call_tool(
        "schedule_message",
        {
            "title": "排期",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
            "channels": ["company"],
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


async def test_mcp_unknown_channel_returns_tool_error_and_sends_nothing(
    mcp, store, forwarder
):
    store.add_channel("fake://company", name="company", default=False)

    result = await mcp.call_tool(
        "send_message",
        {"title": "标题", "body": "正文", "channels": ["missing"]},
    )

    assert result["isError"] is True
    assert "不存在或未启用" in mcp.text(result)
    assert forwarder.calls == []
    assert store.list_messages() == []


def test_wecom_forwarder_sends_markdown_and_checks_errcode():
    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeWeComResponse({"errcode": 0, "errmsg": "ok"})

    forwarder = AppriseForwarder(timeout=3, opener=opener)
    result = forwarder.send("wecombot://demo-key", "标题", "正文")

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
