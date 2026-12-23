"""通道参数：优先级与 Bark 通知分组，落到通道地址上时按 Apprise 协议翻译。

**为什么这些参数要写进通道地址**（已用真实请求验证，2026-10-13）：

- `Apprise.notify()` 不接受额外参数，传了直接 `TypeError`；
- `notify_type`（info / success / warning / failure）对 ntfy 和 bark 只用来挑图标，
  换成 `failure` 也不会让通知变紧急。

也就是说，Apprise 里这些参数都是**通道级**的，只能写在通道地址的查询参数上。
所以 notify-hub 在把地址交给 Apprise 之前，先把它们翻译进去。

**Bark 通知分组**（对外字段名 `bark_group`，2026-11-18 加的第二个通道参数）
让 Bark 把同一个值的通知折叠成一组。调用方拿它把不同来源的告警分开
（例：名单维护建议 vs 上网健康管控）。它和优先级一样是**可选的通道参数**：
不认这个参数的协议（ntfy、mailto、企业微信…）地址原样送出，消息照发；
调用方不传就更是什么都不做。**没有任何一条通道会因为缺通知分组而发不出去。**

注意：这个「通知分组」和通道分流用的 `group`（`life` / `work`）不是同一件事。
"""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 对外只用这四档，通道无关。
LEVELS = ("low", "normal", "high", "urgent")
DEFAULT_LEVEL = "normal"

# 数字别名只是让调用方好写：路由器本来就在用 ntfy 的 3/4/5。
_ALIASES = {
    "low": "low",
    "1": "low",
    "2": "low",
    "normal": "normal",
    "3": "normal",
    "high": "high",
    "4": "high",
    "urgent": "urgent",
    "5": "urgent",
}

_NTFY_VALUES = {
    "low": "low",
    "normal": "default",
    "high": "high",
    "urgent": "max",
}
_BARK_VALUES = {
    "low": "passive",
    "normal": "active",
    "high": "timeSensitive",
    "urgent": "critical",
}

# 已知协议把档位放在哪个查询参数上、各自认什么取值。
# 不在这里的协议地址原样送出：档位不生效，但消息照发。
_QUERY_PRIORITY = {
    "ntfy": ("priority", _NTFY_VALUES),
    "ntfys": ("priority", _NTFY_VALUES),
    "bark": ("level", _BARK_VALUES),
    "barks": ("level", _BARK_VALUES),
}

# 哪些协议的地址能接受 Bark 通知分组（查询参数名就是 Bark 的 group）。
# 通知分组是通道相关的概念：Bark 有（iOS 通知分组），ntfy / mailto / 企业微信都没有。
# 不在这里的协议地址原样送出，消息照发——绝不硬塞一个它不认识的参数。
# 加新通道时：如果那个协议确实有分组（或类似的分组概念），把它的 scheme 加进来；
# 拿不准就当没有，保持原样送出。
_BARK_GROUP_SCHEMES = frozenset({"bark", "barks"})

# 通知分组值会进 URL 查询串：限长 + 拒控制字符，免得一次手滑把地址写坏。
BARK_GROUP_MAX_CHARS = 64


def normalize_bark_group(raw):
    """把调用方给的 Bark 通知分组收敛成可安全写进地址的值。

    没给或给了空白 => None（不改地址，沿用通道自己的默认分组）。
    给了不合法的值就报错，和优先级的处理一致：不静默截断或改写。
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        # 不靠 str() 把别的类型强转成字面量：那是猜，不是校验。
        raise ValueError(f"通知分组必须是字符串：{raw!r}")
    text = raw.strip()
    if not text:
        return None
    if len(text) > BARK_GROUP_MAX_CHARS:
        raise ValueError(
            f"通知分组太长：{len(text)} 字符，最多 {BARK_GROUP_MAX_CHARS} 字符"
        )
    if any(ch < " " or ch == "\x7f" for ch in text):
        raise ValueError(f"通知分组含控制字符：{raw!r}")
    return text


def _set_query(apprise_url, param, value):
    """把查询参数写成指定值；地址上原有的同名参数会被覆盖。"""
    parts = urlsplit(apprise_url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k != param
    ]
    query.append((param, value))
    return urlunsplit(parts._replace(query=urlencode(query)))


def normalize_priority(raw):
    """把调用方给的档位收敛成四档之一。

    没给或给了空白当普通档；给了不认识的档位就报错，
    和发送时间的处理一致：不静默猜一个档位出来。
    """
    if raw is None:
        return DEFAULT_LEVEL
    text = str(raw).strip().lower()
    if not text:
        return DEFAULT_LEVEL
    if text not in _ALIASES:
        raise ValueError(
            f"优先级不是合法的档位：{raw!r}，"
            "可用 low / normal / high / urgent，或数字 1-5"
        )
    return _ALIASES[text]


def apply_priority(apprise_url, level):
    """把档位写进通道地址；该协议没有档位这个概念时原样返回。

    地址上原本就写着的同名参数会被覆盖，以调用方给的档位为准。
    """
    level = normalize_priority(level)
    rule = _QUERY_PRIORITY.get(urlsplit(apprise_url).scheme)
    if rule is None:
        return apprise_url
    param, values = rule
    return _set_query(apprise_url, param, values[level])


def apply_bark_group(apprise_url, bark_group):
    """把 Bark 通知分组写进通道地址。

    **通知分组是可选的，而且不是所有通道都有这个概念。**
    两种情况下地址原样返回（消息照发，什么都不报错）：
    - 调用方没给通知分组（`bark_group` 是 None 或空白）——这是最常见的情况；
    - 这条通道的协议不认通知分组（`_BARK_GROUP_SCHEMES` 之外的，例如 ntfy、mailto）。

    给了通知分组、协议也认：地址上原本写着的 group 会被覆盖，以调用方这次的值为准。
    """
    bark_group = normalize_bark_group(bark_group)
    if bark_group is None:
        return apprise_url
    if urlsplit(apprise_url).scheme not in _BARK_GROUP_SCHEMES:
        return apprise_url
    return _set_query(apprise_url, "group", bark_group)
