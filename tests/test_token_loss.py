#!/usr/bin/env python3
"""token_loss.py 的回归：口径（uncovered-v2）与真实 Go 文件上的读数。

为什么要有这个文件：token_loss 是新度量，一旦切词或覆盖判定写歪，
manifest 会安静地报告一个错的数——而它存在的意义就是让「解析器吞了多少」
变得可见。这里锁两件事：

  1. 口径本身：区间数学对（覆盖全 → 0，漏一段 → 只数漏的），
     切词不吞空白、不把两个 token 粘成一个。
  2. 真文件上的读数：tests/fixtures/go/sample.go 合法 Go，
     正常解析必须 tokens_lost == 0（否则度量自己假阳性）。

依赖：tree_sitter + tree_sitter_go（chunk_go 的同一套）。
运行：python tests/test_token_loss.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import token_loss                       # noqa: E402
from chunk_go import parse_go           # noqa: E402

PASSES: list[str] = []
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = ""):
    (PASSES if cond else FAILS).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name}"
          + (f" — {detail}" if detail and not cond else ""))


class FakeNode:
    """只带 measure() 用到的字段，用来手搓覆盖区间。"""

    def __init__(self, start: int, end: int, children=(), missing=False):
        self.start_byte, self.end_byte = start, end
        self.children = list(children)
        self.child_count = len(self.children)
        self.is_missing = missing


def main() -> int:
    # ── 1. 切词口径 ────────────────────────────────────────────────────
    data = b'x := "a b" + 1 // c\n'
    toks = token_loss.tokenize(data)
    check("1 空白不产 token", all(data[s:e].strip() for s, e in toks),
          f"tokens={[data[s:e] for s, e in toks]}")
    check("2 引号串整体算一个",
          b'"a b"' in [data[s:e] for s, e in toks],
          f"tokens={[data[s:e] for s, e in toks]}")
    check("3 区间递增不重叠",
          all(toks[i][1] <= toks[i + 1][0] for i in range(len(toks) - 1)))
    check("4 x 与 : 是两个 token（符号逐个算，不合并运算符）",
          [data[s:e] for s, e in toks][:2] == [b"x", b":"],
          f"前两个={[data[s:e] for s, e in toks][:2]}")

    # 注释里的撇号不能把后文吞成一个 token（2026-12-03 在 gin 语料上刷出 169 个
    # 假「丢失」的元凶：`// since we can't compare` 里的 ' 被当成字符串开头）
    line = b"// it's fine\nx := 1\n"
    toks = [line[s:e] for s, e in token_loss.tokenize(line)]
    check("13 注释里的撇号不跨行吞词", b"x" in toks and b"1" in toks, f"tokens={toks}")

    # ── 2. 覆盖判定：区间数学 ──────────────────────────────────────────
    src = b"ab cd ef"
    root = FakeNode(0, 8, [FakeNode(0, 2), FakeNode(3, 5)])
    got = token_loss.measure(root, src)
    check("5 只覆盖 ab/cd → 只有 ef 算丢", got["tokens_lost"] == 1
          and got["tokens_total"] == 3, f"got={got}")

    root_full = FakeNode(0, 8, [FakeNode(0, 2), FakeNode(3, 5), FakeNode(6, 8)])
    got = token_loss.measure(root_full, src)
    check("6 全覆盖 → lost=0", got["tokens_lost"] == 0, f"got={got}")

    # 叶节点缺失（missing）不算覆盖：它没有宽度，实际什么都没吃进去
    root_missing = FakeNode(0, 8, [FakeNode(0, 2), FakeNode(3, 3, missing=True),
                                   FakeNode(6, 8)])
    got = token_loss.measure(root_missing, src)
    check("7 missing 叶不算覆盖", got["tokens_lost"] == 1, f"got={got}")

    # 重复叶（同一个区间出现两次）不影响结果：判定用并集
    root_dup = FakeNode(0, 8, [FakeNode(0, 2), FakeNode(0, 2), FakeNode(3, 5),
                               FakeNode(6, 8)])
    got = token_loss.measure(root_dup, src)
    check("8 重复叶不改变结果", got["tokens_lost"] == 0, f"got={got}")

    # 嵌套：父节点有子，只有叶子算覆盖 → ab 覆盖，cd/ef 算丢
    root_nested = FakeNode(0, 8, [FakeNode(0, 5, [FakeNode(0, 2)])])
    got = token_loss.measure(root_nested, src)
    check("9 只认叶节点（父节点区间不作为覆盖）",
          got["tokens_lost"] == 2, f"got={got}")

    # ── 3. 真实 Go 文件：合法源码必须零丢失 ────────────────────────────
    fixture = HERE / "fixtures" / "go" / "sample.go"
    if not fixture.exists():
        print(f"SKIP 真文件：找不到 {fixture}")
    else:
        raw = fixture.read_bytes()
        got = token_loss.measure(parse_go(raw.decode("utf-8-sig")).root_node, raw)
        check("10 合法 Go 文件 tokens_lost == 0", got["tokens_lost"] == 0,
              f"{fixture.name}: {got}")
        check("11 合法 Go 文件总数 > 0", got["tokens_total"] > 0, f"got={got}")
        check("12 method 字段写的是 uncovered-v2",
              got["method"] == "uncovered-v2", f"got={got}")
        # 13 是基线等值断言（与缪斯 2026-12-03 对账定的口径）：不套「只升不降」，
        # 升和降都要红——降到 0 也可能是切词写歪、什么都算覆盖了。
        # 改这个数必须在 PR 里署名说明为什么。
        # 2026-12-04 v2 改基线 210 → 212（缪斯）：sample.go 第 4 行注释里有
        # 一对 Markdown 反引号（`package`），v1 把它整体算 1 个 token，
        # v2 按普通符号切成 3 个（`、package、`），+2；丢失仍 0。
        check("14 fixture 基线：212 个 token / 丢失 0（升也红降也红）",
              got["tokens_total"] == 212 and got["tokens_lost"] == 0,
              f"基线 212/0，实测 {got['tokens_total']}/{got['tokens_lost']}")

        # ── 4. chunk_go 真跑：manifest 里必须有这个字段（缪斯定的底线）──
        import json
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                [sys.executable, str(HERE.parent / "chunk_go.py"), str(fixture),
                 "--out", str(Path(td) / "out"), "--no-git"],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            man = Path(td) / "out" / "manifest.json"
            field = json.loads(man.read_text(encoding="utf-8")).get("token_loss") \
                if man.exists() else None
            check("15 chunk_go 的 manifest 必带 token_loss（缺字段即失败）",
                  r.returncode == 0 and field is not None
                  and field.get("state") != "unmeasured",
                  f"rc={r.returncode} field={field} err={r.stderr.strip()[:200]}")

    # ── 5. 反引号假阳性（uncovered-v2，2026-12-04） ────────────────────
    # 文档注释里的 Markdown 反引号不是 Go 原始串：v1 把反引号一律放行
    # 跨行，注释里成对的反引号若被换行拆开，跨度就吞掉中间的注释行、
    # 甚至后文代码，拼成跨叶大 token 记成丢失（moby control.pb.go
    # 145,616 token 假丢 65 的机制）。v2 只在语法树里真有
    # raw_string_literal 起点时才许反引号跨行。
    def measure_src(src: str) -> dict:
        raw = src.encode("utf-8")
        return token_loss.measure(parse_go(src).root_node, raw)

    got = measure_src(
        "package demo\n"
        "\n"
        "// The `CreateResource\n"
        "// Request` type starts a run.\n"
        "func Get() int { return 1 }\n")
    check("16 注释里跨行成对的反引号不吞行（lost=0）",
          got["tokens_lost"] == 0, f"got={got}")

    got = measure_src(
        "package demo\n"
        "\n"
        "// Use `Mode to configure the client.\n"
        "// The client applies it at startup.\n"
        "func Get() int { return 1 }\n")
    check("17 注释里落单的反引号不吞后文代码（lost=0）",
          got["tokens_lost"] == 0, f"got={got}")

    raw_src = ("package demo\n"
               "\n"
               "var S = `line one\n"
               "line two`\n")
    got = measure_src(raw_src)
    check("18 合法跨行原始串不丢（lost=0）",
          got["tokens_lost"] == 0, f"got={got}")
    raw_bytes = raw_src.encode("utf-8")
    tree = parse_go(raw_src)
    starts = set()
    stack = [tree.root_node]
    while stack:
        nd = stack.pop()
        if getattr(nd, "type", None) == "raw_string_literal":
            starts.add(nd.start_byte)
        stack.extend(nd.children)
    toks = token_loss.tokenize(raw_bytes, starts)
    check("19 跨行原始串在 tokenize 里仍算一个 token",
          any(raw_bytes[s:e] == b"`line one\nline two`" for s, e in toks),
          f"toks={[raw_bytes[s:e] for s, e in toks]}")

    got = measure_src(
        "package demo\n"
        "\n"
        "var S = `a \"quoted\" b`\n"
        "func Get() int { return 1 }\n")
    check("20 原始串里带引号不误伤（lost=0）",
          got["tokens_lost"] == 0, f"got={got}")

    print(f"\n通过 {len(PASSES)} · 失败 {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    sys.exit(main())
