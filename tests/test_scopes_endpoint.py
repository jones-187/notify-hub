"""查询推送范围：GET /scopes 告诉调用方有哪些 scope、每个 scope 会推给哪些通道。

只暴露通道编号、类型和是否启用，不暴露通道地址（地址里含设备 key / 密码 / webhook key）。
"""

import pytest

pytestmark = pytest.mark.anyio

AUTH = {"Authorization": "Bearer test-token"}


async def test_scopes_without_token_returns_401(client):
    resp = await client.get("/scopes")

    assert resp.status_code == 401


async def test_scopes_is_read_only(client):
    resp = await client.post("/scopes", headers=AUTH, json={})

    assert resp.status_code == 405


async def test_scopes_lists_default_and_each_scope_channels_without_secrets(
    client, store
):
    store.add_channel("bark://api.example.com/device-key")
    store.add_channel("ntfy://user:pass@ntfy.example.com/topic")
    store.add_channel("wecombot://demo-key", scopes=["work"])
    store.add_channel(
        "bark://api.example.com/second-device", scopes=["life", "work"]
    )
    store.add_channel(
        "wecombot://disabled-key", enabled=False, scopes=["work"]
    )

    resp = await client.get("/scopes", headers=AUTH)

    assert resp.status_code == 200
    assert resp.json() == {
        "default_scope": "life",
        "scopes": {
            "life": [
                {"id": 1, "type": "bark", "enabled": True},
                {"id": 2, "type": "ntfy", "enabled": True},
                {"id": 4, "type": "bark", "enabled": True},
            ],
            "work": [
                {"id": 3, "type": "wecom", "enabled": True},
                {"id": 4, "type": "bark", "enabled": True},
                {"id": 5, "type": "wecom", "enabled": False},
            ],
        },
    }
    # 通道地址就是凭据：/scopes 只能给编号和类型，不能把 key / 密码漏出去。
    for secret in ("device-key", "pass", "demo-key", "disabled-key"):
        assert secret not in resp.text


async def test_scopes_always_includes_default_life_even_when_empty(client):
    resp = await client.get("/scopes", headers=AUTH)

    assert resp.status_code == 200
    assert resp.json() == {"default_scope": "life", "scopes": {"life": []}}
