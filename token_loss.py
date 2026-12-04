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
  在 gin 语料上刷出 169 个假「丢失」；现在遇到换行就收尾。
- 反引号只在真原始串处跨行（v2，2026-12-04）：v1 把反引号一律当 Go 原始串
  放行跨行，文档注释里的 Markdown 反引号（`` `Name` ``）被换行拆开时就吞掉
  中间行、拼成跨叶大 token 记成假丢失（moby control.pb.go 假丢 65）。v2 起
  `measure()` 把树里 raw_string_literal 的起始字节传给 `tokenize()`，只在
  那些位置许反引号跨行，其余反引号按普通符号逐个算。**跨版本不可比**：
  v1 在含注释反引号的文件上 tokens_total 偏低（被吞的真 token 没单独计数），
  与 v2 的读数不要直接比大小，比对先看 method。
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


def tokenize(data: bytes, raw_starts: set[int] | None = None) -> list[tuple[int, int]]:
    """把源文件切成 (start, end) 半开区间。空白不产 token。

    raw_starts：真原始串（raw_string_literal）的起始字节集合，给了才认
    反引号跨行——只在集合里的位置，反引号才开原始串；其余反引号（多半
    在注释里）按普通符号逐个算。不传（None）保持 v1 旧行为：反引号一律
    放行跨行。measure() 总是传，旧行为只留给直接调 tokenize 的老调用方。
    """
    out: list[tuple[int, int]] = []
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b in (0x20, 0x09, 0x0A, 0x0D, 0x0B, 0x0C):
            i += 1
            continue
        start = i
        if b in (0x22, 0x27) or (b == 0x60
                                 and (raw_starts is None or start in raw_starts)):
            quote = b
            i += 1
            while i < n:
                # " 与 ' 不跨行：注释里的撇号（can't）、没闭合的串都不该吞掉后文。
                # 反引号是 Go 的原始串，可以合法跨行，放行。
                if data[i] == 0x0A and quote != 0x60:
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


def _raw_string_starts(root) -> set[int]:
    """树里所有 raw_string_literal 节点的起始字节（v2 切词的放行名单）。"""
    out: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if getattr(node, "type", None) == "raw_string_literal":
            out.add(node.start_byte)
        stack.extend(getattr(node, "children", ()) or ())
    return out


def measure(root, data: bytes) -> dict:
    """返回写进 manifest 的 token_loss 对象。root 是整份源文件的树根。"""
    tokens = tokenize(data, _raw_string_starts(root))
    covers = _merge(leaf_ranges(root))
    starts = [s for s, _ in covers]
    lost = 0
    for s, e in tokens:
        k = bisect.bisect_right(starts, s) - 1
        if k < 0 or not (s >= covers[k][0] and e <= covers[k][1]):
            lost += 1
    return {"method": METHOD, "tokens_total": len(tokens), "tokens_lost": lost}
