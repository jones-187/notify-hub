"""Bark 通知分组（bark_group）：一个消息级参数，只落到认它的通道地址上（Bark）。"""

import apprise
import pytest

from notify_hub.channel_params import apply_bark_group, normalize_bark_group

pytestmark = pytest.mark.anyio

AUTH = {"Authorization": "Bearer test-token"}


def test_bark_group_lands_on_the_group_query_parameter():
    assert (
        apply_bark_group("bark://api.day.app/key", "StablePool")
        == "bark://api.day.app/key?group=StablePool"
    )
    assert (
        apply_bark_group("barks://api.day.app/key", "StablePool")
        == "barks://api.day.app/key?group=StablePool"
    )


def test_absent_or_blank_group_leaves_the_address_alone():
    for raw in (None, "", "   "):
        assert apply_bark_group("bark://h/k", raw) == "bark://h/k"


def test_channels_without_a_group_concept_are_left_alone():
    """ntfy 没有通知分组：地址原样送出，不塞一个它不认识的参数。"""
    assert apply_bark_group("ntfy://host/topic", "StablePool") == "ntfy://host/topic"
    assert (
        apply_bark_group("mailto://user:pw@example.com", "StablePool")
        == "mailto://user:pw@example.com"
    )


def test_existing_group_on_the_url_is_overridden_by_the_caller():
    assert (
        apply_bark_group("bark://h/k?group=Old", "StablePool")
        == "bark://h/k?group=StablePool"
    )


def test_other_query_parameters_are_preserved():
    applied = apply_bark_group("bark://h/k?level=critical", "StablePool")
    assert "level=critical" in applied
    assert "group=StablePool" in applied


def test_apprise_itself_reads_the_group_back_out_of_the_address():
    """不是自己说拼对了：交由真实 Apprise 解析出分组字段。"""
    bark = apprise.Apprise.instantiate(apply_bark_group("bark://h/k", "StablePool"))

    assert type(bark).__name__ == "NotifyBark"
    assert bark.group == "StablePool"


def test_overlong_group_is_rejected_instead_of_truncated():
    with pytest.raises(ValueError):
        normalize_bark_group("x" * 65)


def test_group_with_control_characters_is_rejected():
    with pytest.raises(ValueError):
        normalize_bark_group("Stable\nPool")


@pytest.mark.parametrize("raw", [123, True, {"a": 1}, ["StablePool"]])
def test_group_must_be_a_string_not_a_coerced_literal(raw):
    """不能靠 str() 把别的类型强转成字面量当分组名——那是猜，不是校验。"""
    with pytest.raises(ValueError):
        normalize_bark_group(raw)


@pytest.mark.parametrize(
    "bark_group",
    ["x" * 65, "Stable\nPool", {"a": 1}],
    ids=["too-long", "control-chars", "not-a-string"],
)
async def test_notify_rejects_an_invalid_bark_group_with_400(
    client, store, bark_group
):
    """不静默截断、改写或强转：和优先级、发送时间一样，坏输入直接报错。"""
    store.add_channel("bark://h/k")

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "bark_group": bark_group},
        headers=AUTH,
    )

    assert resp.status_code == 400


async def test_group_never_costs_a_channel_its_delivery(client, store, forwarder):
    """不是所有通道都有分组：不认它的通道照常收到消息，只是不带分组。

    这是分组作为「可选参数」的底线保证——它不能变成一条通道的入场券。
    """
    store.add_channel("bark://api.example.com/device-key")
    store.add_channel("ntfy://ntfy.example.com/topic")

    resp = await client.post(
        "/notify",
        json={"title": "标题", "body": "正文", "bark_group": "StablePool"},
        headers=AUTH,
    )

    assert resp.status_code == 200
    assert resp.json()["delivered"] is True
    assert {call["apprise_url"] for call in forwarder.calls} == {
        "bark://api.example.com/device-key",
        "ntfy://ntfy.example.com/topic",
    }
