#!/usr/bin/env python3
"""selftest_java — chunk_java / java_symbols 自测（缪斯交付侧，本地版）

覆盖：前导区与 body_start 契约、class-first 文件（F13 同源形态）、
大类按成员拆 + 合成头、注释吸附与行尾注释不吸附、interface/enum
整段、退化文件、BOM、损坏源 rc=2、符号表口径。

跑法：python selftest_java.py；退出码 0 = 全过。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHUNK_DIR = HERE if (HERE / "chunk_java.py").exists() else HERE.parent
sys.path.insert(0, str(CHUNK_DIR))
import chunk_java  # noqa: E402
import java_symbols  # noqa: E402

FAILED = []


def check(name: str, cond: bool, detail: str = ""):
    print(f"{'✅' if cond else '❌'} {name}" + ("" if cond else f" — {detail}"))
    if not cond:
        FAILED.append(name)


def run_chunker(src_text: str, tmp: Path, name: str,
                max_lines: int | None = None, binary: bool = False):
    src = tmp / name
    if binary:
        src.write_bytes(src_text)
    else:
        src.write_bytes(src_text.encode("utf-8"))
    out = tmp / (name + ".chunks")
    argv = [str(src), "--out", str(out), "--no-git"]
    if max_lines:
        argv += ["--max-lines", str(max_lines)]
    rc = chunk_java.main(argv)
    man = None
    if (out / "manifest.json").exists():
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    return rc, man, out


def body_start_ok(man, out: Path, src_text: str) -> bool:
    """契约：每块 chunk 文本第 body_start 行 == 源文件第 start_line 行"""
    src_lines = src_text.lstrip("\ufeff").splitlines()
    for c in man["chunks"]:
        chunk_lines = (out / c["file"]).read_text(encoding="utf-8").splitlines()
        if chunk_lines[c["body_start"] - 1] != src_lines[c["start_line"] - 1]:
            return False
    return True


SMALL = """\
package com.example.store;

import java.util.List;
import java.util.ArrayList;

/** A small store. */
public class Store {
    private final List<String> items = new ArrayList<>();

    public int size() {
        return items.size();
    }
}
"""

BIG = """\
package com.example.big;

import java.util.Map;

public class Big {
    private int a = 1;
    private int b = 2;

    /** Does alpha work.
     *  Multi-line javadoc.
     */
    public int alpha(int x) {
        int local1 = x + 1;
        int local2 = local1 + 1;
        int local3 = local2 + 1;
        return local3;
    }

    public int beta(int y) {
        int m = y * 2;
        int n = m * 2;
        int o = n * 2;
        return o;
    }

    public int gamma(int z) {
        return z;
    }

    static class Inner {
        int value = 42;
    }
}
"""

TRAILING = """\
package p;

public class T {
    public int first() {
        return 1;
    } // trailing comment belongs to first

    public int second() {
        return 2;
    }
}
"""

WHOLE = """\
package p;

public interface Repo {
    Store find(long id);
    void save(Store s);
    int count();
}

enum Kind {
    ALPHA, BETA, GAMMA;
    public String label() {
        return name().toLowerCase();
    }
}
"""

SYMBOLS_SRC = """\
package p;

import java.util.List;
import static java.lang.Math.max;

public class Store<T> {
    private int count = 0;
    private List<T> items;

    public Store(int initialCount) {
        count = initialCount;
    }

    public int add(T item, int delta) {
        int localSecret = delta + 1;
        return count + localSecret;
    }
}

record Point(int x, int y) {
}

enum Color {
    RED, GREEN
}
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # A 前导区 + body_start 契约（小文件整段一块）
        rc, man, out = run_chunker(SMALL, tmp, "Small.java")
        check("A1 小文件 rc=0", rc == 0, f"rc={rc}")
        check("A2 小文件一块", man and len(man["chunks"]) == 1,
              f"{man and len(man['chunks'])}")
        check("A3 前导 5 行（package+空行+2 import+空行，类 Javadoc 归类）",
              man and man["preamble_lines"] == 5,
              f"{man and man['preamble_lines']}")
        check("A4 body_start 契约", man and body_start_ok(man, out, SMALL))

        # B class-first（无 package/import）+ 大类拆成员
        big_first = "\n".join(BIG.splitlines()[4:]) + "\n"  # 类声明顶到第 1 行
        rc, man, out = run_chunker(big_first, tmp, "BigFirst.java",
                                   max_lines=14)
        check("B1 class-first rc=0", rc == 0, f"rc={rc}")
        check("B2 前导 0 行", man and man["preamble_lines"] == 0,
              f"{man and man['preamble_lines']}")
        check("B3 拆成多块且零失败",
              man and len(man["chunks"]) >= 2 and man["failed"] == 0,
              f"{man and (len(man['chunks']), man['failed'])}")
        check("B4 成员块带 class 归属",
              man and any(c["class"] == "Big" for c in man["chunks"]))
        check("B5 body_start 契约", man and body_start_ok(man, out, big_first))
        hdr = man and any(
            (out / c["file"]).read_text(encoding="utf-8")
            .splitlines()[c["body_start"] - 2] == "class Big {"
            for c in man["chunks"] if c["class"])
        check("B6 合成头 class Big { 在 body 前一行", bool(hdr))

        # C 注释吸附（在 collect_items 层验，不受 merge 干扰）：
        # alpha 的 Javadoc 并进 alpha 起点；行尾注释不被下一个方法吸附
        items_big, _ = chunk_java.collect_items(BIG, 14)
        big_lines = BIG.splitlines()
        javadoc_line = next(i + 1 for i, l in enumerate(big_lines)
                            if l.strip().startswith("/** Does alpha"))
        alpha_item = next(it for it in items_big if it[2] == "alpha")
        check("C1 Javadoc 并进 alpha 起点",
              alpha_item[0] == javadoc_line,
              f"alpha start={alpha_item[0]} javadoc={javadoc_line}")
        items_t, _ = chunk_java.collect_items(TRAILING, 8)
        second_item = next(it for it in items_t if it[2] == "second")
        t_lines = TRAILING.splitlines()
        second_line = next(i + 1 for i, l in enumerate(t_lines)
                           if "int second" in l)
        check("C2 行尾注释不被 second 吸附",
              second_item[0] == second_line,
              f"second start={second_item[0]} decl={second_line}")

        # D interface / enum 整段成块
        rc, man, out = run_chunker(WHOLE, tmp, "Whole.java", max_lines=8)
        check("D1 interface 整段（class=None）",
              man and any(c["symbol"] == "Repo" and c["class"] is None
                          for c in man["chunks"]),
              f"{man and [(c['symbol'], c['class']) for c in man['chunks']]}")
        check("D2 enum 整段（class=None）",
              man and any(c["symbol"] == "Kind" and c["class"] is None
                          for c in man["chunks"]))

        # E 退化：只有 package 的文件 → 0 块 rc=0
        rc, man, out = run_chunker("package only;\n", tmp, "Only.java")
        check("E1 只有 package → 0 块 rc=0",
              rc == 0 and man is not None and len(man["chunks"]) == 0,
              f"rc={rc}")

        # F BOM：剥掉、块里不留 U+FEFF
        rc, man, out = run_chunker("\ufeff" + SMALL, tmp, "Bom.java")
        chunk_text = man and (out / man["chunks"][0]["file"]) \
            .read_text(encoding="utf-8")
        check("F1 BOM 文件 rc=0 且块无 BOM",
              rc == 0 and chunk_text is not None
              and "\ufeff" not in chunk_text, f"rc={rc}")

        # G 损坏源：二进制垃圾 / 语法损坏 → rc=2，绝不 traceback
        rc, _, _ = run_chunker(b"\x89PNG\r\n\x1a\n\x00\xff\xfe garbage",
                               tmp, "Garbage.java", binary=True)
        check("G1 二进制垃圾 rc=2", rc == 2, f"rc={rc}")
        rc, _, _ = run_chunker("public class Broken { void f( { }\n",
                               tmp, "Broken.java")
        check("G2 语法损坏 rc=2", rc == 2, f"rc={rc}")

        # 0 块不再静默（2026-12-04，spring petclinic 705 个 .java 里量到 23 个）：
        # package-info.java 只有包声明 + 包文档注释，以前 0 块，与「审过没问题」
        # 分不出来。有注释就整文件作一块。
        rc, man, _ = run_chunker(
            "/** Package docs. */\npackage com.example.onlydoc;\n", tmp,
            "PkgInfo.java")
        check("G4 只有包声明 + 包文档注释的文件不许 0 块",
              rc == 0 and man is not None and len(man["chunks"]) == 1
              and man["chunks"][0]["start_line"] == 1
              and man["chunks"][0]["end_line"] == 2,
              f"rc={rc} chunks={len(man['chunks']) if man else None}")
        # E1 那类真只有 package 的仍是 0 块，但 manifest 必须写明原因。
        rc, man, _ = run_chunker("package only2;\n", tmp, "Only2.java")
        check("G5 只有 package 的 0 块带 skipped 原因",
              rc == 0 and man is not None and man["chunks"] == []
              and man.get("skipped") == "no_reviewable_units",
              f"skipped={man.get('skipped') if man else None}")

        # H 符号表口径
        sym_path = tmp / "Sym.java"
        sym_path.write_text(SYMBOLS_SRC, encoding="utf-8")
        syms = java_symbols.collect_java_symbols(sym_path)
        for want in ("Store", "Point", "Color", "RED", "GREEN",
                     "count", "items", "add", "initialCount",
                     "item", "delta", "x", "y", "T",
                     "List", "max", "Math",
                     "String", "System"):
            check(f"H 符号含 {want}", want in syms)
        check("H 局部变量不收（方法不拆口径）", "localSecret" not in syms)

    print(f"\n{'全过' if not FAILED else f'{len(FAILED)} 项失败: {FAILED}'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
