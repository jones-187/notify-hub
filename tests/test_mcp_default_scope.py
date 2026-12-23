"""每个 MCP 终端可以在本地配置自己的默认推送范围。

配置方式：在客户端的 MCP 服务配置里加请求头 `X-Notify-Default-Scope: work`。
调用时显式传 scope 优先；没配默认值就走原来的 life 兜底。
"""

import pytest
from mcp_client import McpHttpClient

pytestmark = pytest.mark.anyio

TOKEN = "test-token"


async def _client(mcp_http, **headers):
    client = McpHttpClient(mcp_http, TOKEN, headers=headers)
    await client.initialize()
    return client


async def test_mcp_default_scope_header_applies_to_both_send_and_schedule(
    mcp_http, store, forwarder
):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", scopes=["work"])
    work_client = await _client(mcp_http, **{"X-Notify-Default-Scope": "work"})

    sent = await work_client.call_tool(
        "send_message", {"title": "标题", "body": "正文"}
    )
    scheduled = await work_client.call_tool(
        "schedule_message",
        {
            "title": "排期",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
        },
    )

    assert sent["isError"] is False
    assert scheduled["isError"] is False
    assert forwarder.call_counts() == {"fake://company": 1}
    assert store.get_message(work_client.json(sent)["id"]).channels == [2]
    assert store.get_message(work_client.json(scheduled)["id"]).channels == [2]


async def test_mcp_clients_can_have_different_defaults_or_fall_back_to_life(
    mcp_http, store, forwarder
):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", scopes=["work"])
    work_client = await _client(mcp_http, **{"X-Notify-Default-Scope": "work"})
    default_client = await _client(mcp_http)

    work_sent = await work_client.call_tool(
        "send_message", {"title": "公司", "body": "正文"}
    )
    default_sent = await default_client.call_tool(
        "send_message", {"title": "私人", "body": "正文"}
    )

    assert store.get_message(work_client.json(work_sent)["id"]).channels == [2]
    assert store.get_message(default_client.json(default_sent)["id"]).channels == [1]


async def test_mcp_explicit_scope_overrides_configured_default(mcp_http, store, forwarder):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", scopes=["work"])
    work_client = await _client(mcp_http, **{"X-Notify-Default-Scope": "work"})

    sent = await work_client.call_tool(
        "send_message", {"title": "改发私人", "body": "正文", "scope": "life"}
    )
    scheduled = await work_client.call_tool(
        "schedule_message",
        {
            "title": "排期也改发私人",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
            "scope": "life",
        },
    )

    assert sent["isError"] is False
    assert scheduled["isError"] is False
    assert store.get_message(work_client.json(sent)["id"]).channels == [1]
    assert store.get_message(work_client.json(scheduled)["id"]).channels == [1]


async def test_mcp_invalid_default_scope_header_fails_loudly_and_records_nothing(
    mcp_http, store, forwarder
):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", scopes=["work"])
    for header_value in ("missing", "   "):
        client = await _client(
            mcp_http, **{"X-Notify-Default-Scope": header_value}
        )
        sent = await client.call_tool(
            "send_message", {"title": "标题", "body": "正文"}
        )
        scheduled = await client.call_tool(
            "schedule_message",
            {
                "title": "排期",
                "body": "正文",
                "scheduled_at": "2026-10-13T09:30:00+08:00",
            },
        )
        assert sent["isError"] is True, header_value
        assert scheduled["isError"] is True, header_value

    assert forwarder.calls == []
    assert store.list_messages() == []


async def test_mcp_default_scope_header_rejects_scope_with_no_enabled_channel(
    mcp_http, store, forwarder
):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", enabled=False, scopes=["work"])
    work_client = await _client(mcp_http, **{"X-Notify-Default-Scope": "work"})

    sent = await work_client.call_tool(
        "send_message", {"title": "标题", "body": "正文"}
    )
    scheduled = await work_client.call_tool(
        "schedule_message",
        {
            "title": "排期",
            "body": "正文",
            "scheduled_at": "2026-10-13T09:30:00+08:00",
        },
    )

    assert sent["isError"] is True
    assert scheduled["isError"] is True
    assert forwarder.calls == []
    assert store.list_messages() == []


async def test_internal_notify_ignores_mcp_default_scope_header(client, store, forwarder):
    store.add_channel("fake://bark")
    store.add_channel("fake://company", scopes=["work"])

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文"},
        headers={
            "Authorization": "Bearer test-token",
            "X-Notify-Default-Scope": "work",
        },
    )

    assert resp.status_code == 200
    assert store.get_message(resp.json()["id"]).channels == [1]


async def test_mcp_scope_documentation_mentions_default_scope_header(mcp):
    tools = {tool["name"]: tool for tool in await mcp.list_tools()}
    expected = {
        "send_message": {"title", "body", "scope"},
        "schedule_message": {"title", "body", "scheduled_at", "scope"},
    }

    for name, expected_props in expected.items():
        props = tools[name]["inputSchema"]["properties"]
        assert set(props) == expected_props
        description = props["scope"]["description"]
        assert "X-Notify-Default-Scope" in description
