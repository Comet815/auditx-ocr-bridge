#!/usr/bin/env python3
"""chunk_java — 把大 Java 文件切成「每块都能独立解析」的分段

与 chunk_rust.py 同一套语义、同一份 manifest v2 契约，Java 特有的三处不同：

    1. **类按成员拆时补头补尾**：`class T {` … `}`，同 Rust 的 impl 块。
       合成头只写 `class 类型名`——源里是 record、带泛型参数或
       extends/implements 时也不带，语法层解析不受影响，归属看
       manifest 的 class 字段（记类型名原文）。
    2. **注解不是兄弟节点**：`@Override` 在 tree-sitter-java 里收在
       声明自己的 modifiers 里，天然跟着声明走，不需要并；
       要并的只有紧贴上方的注释（Javadoc 是 block_comment）。
    3. **前导区是 package + import**（同 Go 的 package 子句口径）：
       package_declaration / import_declaration 永不单独成块。

可切单元：顶层 class / record（过大时按成员拆）、interface / enum /
@interface / module（整段成块）。类成员可拆：方法、构造器、字段、
静态/实例初始化块、嵌套类型。保证同前：逐块重解析自检、body 逐字、
body_start 在 build_chunk 里一次算清。manifest language="java"。

用法
    python chunk_java.py src/Big.java --out .chunks
    python chunk_java.py src/Big.java --out .chunks --max-lines 240 --no-git

依赖：tree_sitter、tree_sitter_java

退出码：0 全部成功；1 有块解析失败；2 参数/文件错误
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import tree_sitter_java as _tsjava
from tree_sitter import Language, Parser

CHUNKER_NAME = "chunk_java"
CHUNKER_VERSION = "0.1.0"
MANIFEST_SCHEMA = "chunk-manifest/2"
LANGUAGE_NAME = "java"
DEFAULT_MAX_LINES = 240

_LANG = Language(_tsjava.language())

COMMENT_TYPES = {"line_comment", "block_comment"}
ABSORB_TYPES = COMMENT_TYPES
# 整段成块的顶层单元（class / record 单独处理，可能拆成员）
WHOLE_TYPES = {
    "interface_declaration", "enum_declaration",
    "annotation_type_declaration", "module_declaration",
}
# 过大时按成员拆的顶层单元（两者 body 都是 class_body）
SPLIT_TYPES = {"class_declaration", "record_declaration"}
# class_body 内可拆成员（block = 实例初始化块）
MEMBER_TYPES = {
    "method_declaration", "constructor_declaration", "field_declaration",
    "static_initializer", "block",
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
}
NEVER_UNITS = {"package_declaration", "import_declaration"} | COMMENT_TYPES


def parse_java(text: str):
    return Parser(_LANG).parse(text.encode("utf-8"))


def has_error(node) -> bool:
    # 迭代实现：递归版在深嵌套文件上会 RecursionError（同 chunk_rust）
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            return True
        stack.extend(n.children)
    return False


def node_lines(node) -> tuple[int, int]:
    s = node.start_point[0] + 1
    e = node.end_point[0] + 1 if node.end_point[1] > 0 else node.end_point[0]
    return s, max(s, e)


def node_text(node, src_bytes: bytes) -> str:
    return src_bytes[node.start_byte:node.end_byte].decode("utf-8", "replace")


def name_of(node, src_bytes: bytes) -> str | None:
    n = node.child_by_field_name("name")
    if n is not None:
        return node_text(n, src_bytes)
    if node.type == "field_declaration":
        # 字段名在 variable_declarator 里，没有 name 域
        for c in node.children:
            if c.type == "variable_declarator":
                nm = c.child_by_field_name("name")
                if nm is not None:
                    return node_text(nm, src_bytes)
    return None


def extended_start(node, siblings: list, idx: int) -> int:
    """紧贴上方、行行相邻的注释并进节点起点（同 chunk_rust 的修法：
    行尾注释属于上一行代码，不并）"""
    start, _ = node_lines(node)
    j = idx - 1
    while j >= 0:
        sib = siblings[j]
        if sib.type not in ABSORB_TYPES:
            break
        sib_start, sib_end = node_lines(sib)
        if sib_end != start - 1:
            break
        if sib.type in COMMENT_TYPES and j >= 1:
            prev_end = node_lines(siblings[j - 1])[1]
            if sib_start <= prev_end:
                break
        start = sib_start
        j -= 1
    return start


def class_items(type_node, src_bytes: bytes):
    """class / record 拆成员 → [(start, end, label, type_name)]；
    无 class_body 返回 None"""
    type_name = name_of(type_node, src_bytes) or "?"
    body = next((c for c in type_node.children if c.type == "class_body"),
                None)
    if body is None:
        return None
    items = []
    kids = list(body.children)
    for i, m in enumerate(kids):
        if m.type in MEMBER_TYPES:
            s = extended_start(m, kids, i)
            _, e = node_lines(m)
            label = name_of(m, src_bytes) or {
                "static_initializer": "static_init", "block": "init",
            }.get(m.type, m.type.replace("_declaration", ""))
            items.append((s, e, label, type_name))
        elif m.type in COMMENT_TYPES:
            continue  # 由 extended_start 并进它下面的成员
    return items


def _any_comment(root) -> bool:
    """树里有没有注释节点（包文档注释不一定挂在哪一层）。"""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in COMMENT_TYPES:
            return True
        stack.extend(node.children)
    return False


def collect_items(src_text: str, max_lines: int = DEFAULT_MAX_LINES):
    """→ (items, preamble_end)；语义同 chunk_rust.collect_items"""
    src_bytes = src_text.encode("utf-8")
    tree = parse_java(src_text)
    root = tree.root_node
    items: list[tuple[int, int, str, str | None]] = []
    kids = list(root.children)

    first_unit: int | None = None
    for i, node in enumerate(kids):
        t = node.type
        if t in NEVER_UNITS:
            continue
        s = extended_start(node, kids, i)
        _, e = node_lines(node)
        n_before = len(items)
        if t in SPLIT_TYPES:
            if e - s + 1 <= max_lines:
                label = name_of(node, src_bytes) or \
                    t.replace("_declaration", "")
                items.append((s, e, label, None))
            else:
                sub = class_items(node, src_bytes)
                if sub:
                    items.extend(sub)
                else:
                    label = name_of(node, src_bytes) or \
                        t.replace("_declaration", "")
                    items.append((s, e, label, None))
        elif t in WHOLE_TYPES:
            label = name_of(node, src_bytes) or t.replace("_declaration", "")
            items.append((s, e, label, None))
        # 其余顶层节点（游离分号等）不单独成块
        if len(items) > n_before and first_unit is None:
            # 前导区基准 = 第一个产出单元的**顶层节点**起点。类被拆成员时，
            # 基准是类声明行本身——若误取第一个成员的行号，`class Big {`
            # 会掉进前导区被补进每一块（F13 的 Java 同源形态，
            # 与 chunk_js/chunk_ts 的 class-first、chunk_rust 的
            # impl-first 同一课）。
            first_unit = s

    if not items:
        # 退化兜底（同 chunk_rust）：顶层声明各自成单元，防静默逃审；
        # package / import 仍排除（前导区材料）
        for i, node in enumerate(kids):
            if node.type in NEVER_UNITS or not node.is_named:
                continue
            s = extended_start(node, kids, i)
            _, e = node_lines(node)
            label = name_of(node, src_bytes) or \
                node.type.replace("_declaration", "")
            items.append((s, e, label, None))
    if not items:
        # 一个可审单元都没有：典型是 package-info.java（只有包声明 + 包文档注释）。
        # 还有注释就整文件作一块，防 0 块逃审（同 chunk_go 的兜底）。
        lines = src_text.splitlines()
        rest = any(n.type not in ("package_declaration", "import_declaration")
                   for n in kids)
        if lines and (rest or _any_comment(root)):
            items.append((1, len(lines), "whole", None))
    if not items:
        return [], len(src_text.splitlines())
    preamble_end = (first_unit if first_unit is not None
                    else min(it[0] for it in items)) - 1
    return items, preamble_end


def merge_items(items, max_lines: int = DEFAULT_MAX_LINES):
    """同一来源（同类成员或同为顶层）的相邻小块合并（同 chunk_rust）"""
    out = []
    cur = None
    for s, e, label, cls in items:
        if cur and cur[3] == cls and (e - cur[0] + 1) <= max_lines:
            cur[1] = e
            cur[2] += "+" + label
        else:
            if cur:
                out.append(tuple(cur))
            cur = [s, e, label, cls]
    if cur:
        out.append(tuple(cur))
    return out


def build_chunk(lines, pre_end, s, e, cls) -> tuple:
    """→ (块文本, body_start)；类成员块补 `class T {` 头 + `}` 尾，
    body_start 在这里一次算清（同 chunk_rust）"""
    out = list(lines[:pre_end])
    if out:
        out.append("")
    if cls:
        out.append(f"class {cls} {{")
    body_start = len(out) + 1
    out.extend(lines[s - 1:e])
    if cls:
        out.append("}")
    return "\n".join(out) + "\n", body_start


def force_rm(p: Path):
    def onerr(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass

    if p.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(p, onexc=lambda f, path, _e: onerr(f, path, _e))
        else:
            shutil.rmtree(p, onerror=onerr)


def _git(args, cwd, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check,
                          capture_output=True, text=True)


def looks_like_chunk_dir(p: Path) -> bool:
    if not p.is_dir():
        return False
    if (p / "manifest.json").exists():
        return True
    return any(p.glob("chunk_*.java")) or any(p.glob("chunk_*.py"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="按语法树切分大 Java 文件，保证每块语法完整")
    ap.add_argument("source", help="要切的 Java 源文件（.java）")
    ap.add_argument("--out", required=True, help="输出目录（会被清空重建）")
    ap.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES,
                    help=f"单块行数上限（默认 {DEFAULT_MAX_LINES}）")
    ap.add_argument("--no-git", action="store_true",
                    help="不初始化 git（OCR 的 review 模式需要 git，scan 模式不需要）")
    ap.add_argument("--force", action="store_true",
                    help="目标目录已存在且不像分段输出目录时，强制清空重建")
    args = ap.parse_args(argv)

    src = Path(args.source).resolve()
    out = Path(args.out).resolve()
    if not src.is_file():
        print(f"源文件不存在: {src}", file=sys.stderr)
        return 2
    if src.suffix.lower() != ".java":
        print(f"只支持 .java 文件，收到: {src.suffix}", file=sys.stderr)
        return 2
    if out == src.parent:
        print("输出目录不能是源文件所在目录", file=sys.stderr)
        return 2
    if out in src.parents:
        print(f"输出目录是源文件的上级目录，拒绝清空: {out}", file=sys.stderr)
        return 2
    if out == Path(out.anchor):
        print(f"输出目录是盘符根目录，拒绝清空: {out}", file=sys.stderr)
        return 2
    if out.exists() and not looks_like_chunk_dir(out) and not args.force:
        print(f"目标目录已存在且不像分段输出目录（没有 manifest.json / chunk_*.java）：\n  {out}\n"
              "拒绝清空。确认要覆盖请加 --force。", file=sys.stderr)
        return 2

    # 同其他分段器：带 BOM 的 .java 读进来就剥掉，块体里不留 U+FEFF。
    try:
        src_text = src.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        print(f"源文件不是合法的 UTF-8 文本，无法切分: {src}", file=sys.stderr)
        return 2
    if has_error(parse_java(src_text).root_node):
        print("源文件本身解析就有 ERROR 节点，先修语法再切", file=sys.stderr)
        return 2
    lines = src_text.splitlines()
    items, pre_end = collect_items(src_text, args.max_lines)
    merged = merge_items(items, args.max_lines)

    force_rm(out)
    out.mkdir(parents=True)

    if not args.no_git:
        try:
            _git(["init", "-q"], out)
            _git(["config", "user.email", "chunker@local"], out)
            _git(["config", "user.name", "chunker"], out)
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"! git 初始化失败（加 --no-git 可跳过）: {exc}", file=sys.stderr)
            args.no_git = True

    manifest = []
    bad = []
    for i, (s, e, label, cls) in enumerate(merged, 1):
        text, body_start = build_chunk(lines, pre_end, s, e, cls)
        if has_error(parse_java(text).root_node):
            bad.append({"idx": i, "symbol": label,
                        "error": "tree-sitter re-parse has ERROR node"})
            continue
        safe = "".join(ch if ch.isalnum() or ch in "_-" else "_"
                       for ch in label.split("+")[0])[:40] or "x"
        fn = out / f"chunk_{i:02d}_{safe}.java"
        fn.write_text(text, encoding="utf-8")
        manifest.append({
            "idx": i,
            "file": fn.name,
            "lines": f"{s}-{e}",
            "start_line": s,
            "end_line": e,
            "n_lines": e - s + 1,
            "symbol": label,
            "class": cls,
            "body_start": body_start,
            "source": src.name,
        })

    if not args.no_git:
        _git(["add", "-A"], out)
        _git(["commit", "-qm", "chunks"], out, check=False)

    print(f"\n切成 {len(manifest)} 块（源文件 {len(lines)} 行，前导 {pre_end} 行）")
    for c in manifest:
        tag = f"[class {c['class']}]" if c["class"] else ""
        print(f"  {c['file']:48} 源行 {c['lines']:12} {c['n_lines']:4} 行 {tag}")

    if bad:
        print("\n✗ 有块无法解析，已跳过：", file=sys.stderr)
        for b in bad:
            print(f"   #{b['idx']} {b['symbol']}: {b['error']}", file=sys.stderr)

    mp = out / "manifest.json"
    top = {"schema": MANIFEST_SCHEMA,
           "source": src.name, "source_lines": len(lines),
           "language": LANGUAGE_NAME,
           "chunker": {"name": CHUNKER_NAME, "version": CHUNKER_VERSION},
           "preamble_lines": pre_end, "chunks": manifest,
           "failed": len(bad),
           "failed_detail": bad}
    if not manifest:
        # 0 块必须显式说明原因：别让下游把「没东西可审」当成「审过没事」
        top["skipped"] = "no_reviewable_units"
    mp.write_text(json.dumps(top, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nmanifest → {mp}")
    return 0 if not bad else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    sys.exit(main())
