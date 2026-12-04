#!/usr/bin/env python3
"""token_loss：源文件有多少 token 没进解析树（chunk-manifest/2 的可选字段）。

为什么要它：部分语言的解析器在错误恢复时**不产 ERROR 节点**，坏 token 被
解析器自己吞掉，`has_error` 闸门照样通过、分块照常产出。丢了多少此前不可见。

口径（method = "uncovered-v2"）：

- **token** 由本文件 `tokenize()` 切：空白分隔；引号串（" ' `）整体算一个；
  标识符/数字（含 UTF-8，所以中文标识符也成立）整段算一个；其余符号逐个算一个。
  七种语言共用这一套，不读各自 grammar——跨语言一致才可比。
- **丢失** = token 的字节区间**不完全落在语法树任何一个叶节点内**。
  判定用叶节点的区间并集，与节点数量/类型无关：重复叶、ERROR、missing
  节点都影响不到它。
- `tokens_total` 与 `tokens_lost` 出自同一个 `tokenize()`，所以两者天然可比，
  `tokens_lost == 0` 就是「整份源文件都被树覆盖了」。

v1 → v2（2026-12-04）：只改了切词，覆盖判定没动。反引号原先一律允许跨行，
注释里的 Markdown 反引号（`` `name` ``）于是被当成原始串，一个 token 吞掉后面
几行代码、跨多个叶节点，在 moby 的 control.pb.go 上刷出 65 个假「丢失」，
同时把被吞的真 token 从 tokens_total 里扣掉。现在只有语法树里真有
`raw_string_literal` 起点时才允许反引号跨行。**老 manifest 的 v1 读数与 v2
不可比**（只影响含反引号注释/原始串的文件），所以 method 升版本而不是偷偷改。

为什么不按「树内叶节点数做总数」去差分（候选 A 的写法）：那等于拿被怀疑的
解析器度量它自己丢了什么，而且树里重复叶 / missing 节点会让差分漂移。
区间法只问一句「这段字节有没有进树」，一个算法吃七种语言。

- 度量本身失败时**不省略字段**：写 `UNMEASURED`（`{"method": ..., "state": "unmeasured"}`，
  不带计数）。manifest 会脱离 stderr 独自存活，字段缺失会让下游分不清
  「未测 / 老版本 / 这门语言不适用」。仍是纯加性变更，不动 /2 的既有结构。

已知边界：
- 只认引号，不认 Go 的反引号原始串里还有引号这类嵌套（按第一个闭引号切断）；
  切歪只会让 token 数偏多，不会让 lost 假阳性。
- `"` 与 `'` 不跨行：注释里的撇号（`can't`）曾让切词从一行吞到下一处撇号，
  在 gin 语料上刷出 169 个假「丢失」；现在遇到换行就收尾。反引号只在本文件
  确实有原始串起点时跨行（v2），没有树的时候（raw_string_starts=None）仍放行
  全部反引号，保持老行为给别的调用方。
- 一个 token 跨在「覆盖区/未覆盖区」边界上时按丢失算（保守，宁可多报）。
"""
from __future__ import annotations

import bisect

METHOD = "uncovered-v2"

# 度量本身失败时的形状（2026-12-03 与缪斯对账后定）：
# 不用「省略字段」冒充没事——manifest 会脱离 stderr 独自存活，下游看到字段缺失
# 分不清「未测 / 老版本 / 这门语言不适用」。显式标未测，不带计数。
UNMEASURED = {"method": METHOD, "state": "unmeasured"}


def _is_ident(b: int) -> bool:
    """标识符/数字字符：ASCII 字母数字下划线 $，以及任何非 ASCII 字节（UTF-8）。"""
    return (0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A
            or b in (0x5F, 0x24) or b >= 0x80)


def raw_string_spans(root) -> frozenset[int]:
    """语法树里 Go 原始串（`raw_string_literal`）的起始字节。

    反引号既是原始串开头，也会出现在注释的 Markdown 里，切词器自己分不清。
    把树的答案交给它：只有这些位置允许反引号跨行。见 v1→v2 说明。
    """
    out: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if getattr(node, "type", "") == "raw_string_literal":
            out.add(node.start_byte)
        if node.child_count:
            stack.extend(node.children)
    return frozenset(out)


def tokenize(data: bytes,
             raw_string_starts: frozenset[int] | None = None
             ) -> list[tuple[int, int]]:
    """把源文件切成 (start, end) 半开区间。空白不产 token。

    raw_string_starts：允许跨行的反引号起点（来自 raw_string_spans）。
    None = 老行为，任何反引号都允许跨行（没有树的调用方用）。
    """
    out: list[tuple[int, int]] = []
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b in (0x20, 0x09, 0x0A, 0x0D, 0x0B, 0x0C):
            i += 1
            continue
        start = i
        if b in (0x22, 0x27, 0x60):          # " ' `
            quote = b
            # 反引号跨行只在真原始串起点放行；注释里的 `name` 按普通串处理，
            # 遇换行收尾，否则会一路吞掉后文代码（2026-12-04 moby 65 假丢失）。
            cross_lines = (quote == 0x60
                           and (raw_string_starts is None
                                or start in raw_string_starts))
            i += 1
            while i < n:
                # " 与 ' 不跨行：注释里的撇号（can't）、没闭合的串都不该吞掉后文。
                if data[i] == 0x0A and not cross_lines:
                    break
                if data[i] == 0x5C and quote != 0x60:   # 反斜杠转义（反引号无转义）
                    i += 2
                    continue
                if data[i] == quote:
                    i += 1
                    break
                i += 1
        elif _is_ident(b):
            while i < n and _is_ident(data[i]):
                i += 1
        else:
            i += 1
        out.append((start, i))
    return out


def leaf_ranges(root) -> list[tuple[int, int]]:
    """语法树所有叶节点（无子节点、非 missing）的字节区间。"""
    out: list[tuple[int, int]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.child_count == 0:
            if not node.is_missing and node.end_byte > node.start_byte:
                out.append((node.start_byte, node.end_byte))
            continue
        stack.extend(node.children)
    return out


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges.sort()
    merged = [list(ranges[0])]
    for s, e in ranges[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def measure(root, data: bytes) -> dict:
    """返回写进 manifest 的 token_loss 对象。root 是整份源文件的树根。"""
    tokens = tokenize(data, raw_string_spans(root))
    covers = _merge(leaf_ranges(root))
    starts = [s for s, _ in covers]
    lost = 0
    for s, e in tokens:
        k = bisect.bisect_right(starts, s) - 1
        if k < 0 or not (s >= covers[k][0] and e <= covers[k][1]):
            lost += 1
    return {"method": METHOD, "tokens_total": len(tokens), "tokens_lost": lost}
