#!/usr/bin/env python3
"""chunk_go — 把大 Go 文件切成「每块都能独立解析」的分段

与 chunk_js.py 同一套语义、同一份 manifest v2 契约，Go 特有的三处不同：

    1. **前导区必须含 package 子句**。Go 文件第一条语句是 `package xxx`，
       块文件缺了它根本解析不了。前导区按通用规则取「第一个可切单元之前
       的全部行」，package 与 import 天然落在里面，不需要特判——但
       package / import 永远不作可切单元，退化兜底也排除它们。
    2. **没有类，不补头**。顶层函数与带 receiver 的方法都在顶层，
       方法块就是原文逐字一段。方法的 symbol 标签带 receiver 类型
       （如 `Store.Load`），日志与 manifest 里能看出归属。
    3. **type / const / var 声明也是可切单元**。Go 大文件里类型声明
       动辄几百行，只切函数会把它们掉进合并间隙里丢掉。

保证同前：逐块 tree-sitter 重解析自检、前导区逐字复制、body 逐字、
body_start 在 build_chunk 里一次算清。manifest language="go"。

用法
    python chunk_go.py src/big.go --out .chunks
    python chunk_go.py src/big.go --out .chunks --max-lines 240 --no-git

依赖：tree_sitter、tree_sitter_go（0.25.x，abi3 wheel）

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

import tree_sitter_go as _tsgo
from tree_sitter import Language, Parser

from token_loss import UNMEASURED, measure as measure_loss

CHUNKER_NAME = "chunk_go"
CHUNKER_VERSION = "0.1.0"
MANIFEST_SCHEMA = "chunk-manifest/2"
LANGUAGE_NAME = "go"
DEFAULT_MAX_LINES = 240

_LANG = Language(_tsgo.language())

# 永远只进前导区、不作单元的顶层节点
NEVER_UNITS = {"package_clause", "import_declaration", "comment"}
# 声明类单元：取第一个 spec 的名字当标签
SPEC_LABEL_TYPES = {
    "type_declaration": "type_spec",
    "const_declaration": "const_spec",
    "var_declaration": "var_spec",
}


def parse_go(text: str):
    return Parser(_LANG).parse(text.encode("utf-8"))


def has_error(node) -> bool:
    # 迭代实现：递归版在深嵌套文件上会 RecursionError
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
    return node_text(n, src_bytes) if n is not None else None


def extended_start(node, siblings: list, idx: int) -> int:
    """紧贴上方、行行相邻的注释并进节点起点（同 chunk_js 的修法：
    行尾注释属于上一行代码，不并）"""
    start, _ = node_lines(node)
    j = idx - 1
    while j >= 0:
        sib = siblings[j]
        if sib.type != "comment":
            break
        sib_start, sib_end = node_lines(sib)
        if sib_end != start - 1:
            break
        if j >= 1:
            prev_end = node_lines(siblings[j - 1])[1]
            if sib_start <= prev_end:
                break
        start = sib_start
        j -= 1
    return start


def receiver_type(method_node, src_bytes: bytes) -> str:
    """方法 receiver 的类型名：(s *Store) → Store"""
    recv = method_node.child_by_field_name("receiver")
    if recv is None:
        return "?"
    for c in recv.children:
        if c.type == "parameter_declaration":
            t = c.child_by_field_name("type")
            if t is not None:
                return node_text(t, src_bytes).lstrip("*").strip()
    return "?"


def spec_label(decl_node, spec_type: str, src_bytes: bytes) -> str:
    for c in decl_node.children:
        if c.type == spec_type:
            return name_of(c, src_bytes) or spec_type.replace("_spec", "")
        if c.type == "comment":
            continue
        # 分组声明 const ( ... )：spec 在子列表里
        for g in c.children:
            if g.type == spec_type:
                return name_of(g, src_bytes) or spec_type.replace("_spec", "")
    return spec_type.replace("_spec", "")


def _any_comment(root) -> bool:
    """树里有没有注释节点（Go 的包文档注释挂在 package 子句下，不在顶层）。"""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "comment":
            return True
        stack.extend(node.children)
    return False


def collect_items(src_text: str, max_lines: int = DEFAULT_MAX_LINES):
    """→ (items, preamble_end)；items 的 class 恒为 None（Go 不补头）"""
    src_bytes = src_text.encode("utf-8")
    tree = parse_go(src_text)
    root = tree.root_node
    items: list[tuple[int, int, str, None]] = []
    kids = list(root.children)

    for i, node in enumerate(kids):
        t = node.type
        if t in NEVER_UNITS:
            continue
        s = extended_start(node, kids, i)
        _, e = node_lines(node)
        if t == "function_declaration":
            items.append((s, e, name_of(node, src_bytes) or "func", None))
        elif t == "method_declaration":
            label = f"{receiver_type(node, src_bytes)}." \
                    f"{name_of(node, src_bytes) or 'method'}"
            items.append((s, e, label, None))
        elif t in SPEC_LABEL_TYPES:
            items.append(
                (s, e, spec_label(node, SPEC_LABEL_TYPES[t], src_bytes), None))
        # 其余顶层节点不单独成块（间隙由合并区间逐字带上）

    if not items:
        # 退化兜底（同 chunk_js）：顶层语句各自成单元，防静默逃审；
        # package / import 仍排除——它们是前导区，缺了块解析不了
        for i, node in enumerate(kids):
            if node.type in NEVER_UNITS:
                continue
            s = extended_start(node, kids, i)
            _, e = node_lines(node)
            items.append((s, e, node.type.replace("_declaration", ""), None))
    if not items:
        # 一个可审单元都没有——典型是 cgo 文件的 C 前言、doc.go、只有 build tag
        # 的占位文件。只要还有 package/import 之外的东西（注释也算：cgo 的 C
        # 代码、包的文档注释都写在注释里）就整文件作一块，防 0 块逃审
        # （同 chunk_js 的兜底）。注意 Go 的包文档注释挂在 package 子句下，
        # 不在顶层，所以要往树里找。
        lines = src_text.splitlines()
        rest = any(n.type not in ("package_clause", "import_declaration")
                   for n in kids)
        if lines and (rest or _any_comment(root)):
            items.append((1, len(lines), "whole", None))
    if not items:
        return [], len(src_text.splitlines())
    preamble_end = min(it[0] for it in items) - 1
    return items, preamble_end


def merge_items(items, max_lines: int = DEFAULT_MAX_LINES):
    """相邻小块合并到 max_lines（Go 全部同组，逻辑同 chunk_js）"""
    out = []
    cur = None
    for s, e, label, cls in items:
        if cur and (e - cur[0] + 1) <= max_lines:
            cur[1] = e
            cur[2] += "+" + label
        else:
            if cur:
                out.append(tuple(cur))
            cur = [s, e, label, cls]
    if cur:
        out.append(tuple(cur))
    return out


def build_chunk(lines, pre_end, s, e, cls=None) -> tuple:
    """→ (块文本, body_start)。Go 无类头：前导区 + 空行 + body，
    body_start 仍在这里一次算清。"""
    out = list(lines[:pre_end])
    if out:
        out.append("")
    body_start = len(out) + 1
    out.extend(lines[s - 1:e])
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
    return any(p.glob("chunk_*.go")) or any(p.glob("chunk_*.py"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="按语法树切分大 Go 文件，保证每块语法完整")
    ap.add_argument("source", help="要切的 Go 源文件（.go）")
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
    if src.suffix.lower() != ".go":
        print(f"只支持 .go 文件，收到: {src.suffix}", file=sys.stderr)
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
        print(f"目标目录已存在且不像分段输出目录（没有 manifest.json / chunk_*.go）：\n  {out}\n"
              "拒绝清空。确认要覆盖请加 --force。", file=sys.stderr)
        return 2

    # 同其他分段器：带 BOM 的 .go 读进来就剥掉，块体里不留 U+FEFF。
    try:
        src_text = src.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        print(f"源文件不是合法的 UTF-8 文本，无法切分: {src}", file=sys.stderr)
        return 2
    if has_error(parse_go(src_text).root_node):
        print("源文件本身解析就有 ERROR 节点，先修语法再切", file=sys.stderr)
        return 2
    parsed = parse_go(src_text)
    if "package_clause" not in [c.type for c in parsed.root_node.children]:
        print("源文件没有 package 子句，不是完整的 Go 文件", file=sys.stderr)
        return 2
    # 度量「有多少 token 没进解析树」（chunk-manifest/2 的可选字段，见 token_loss.py）
    try:
        token_loss = measure_loss(parsed.root_node, src_text.encode("utf-8"))
    except Exception as exc:  # 显式标未测，不用「省略」冒充没事
        token_loss = dict(UNMEASURED)
        print(f"! token 度量失败，manifest 标 state=unmeasured：{exc}", file=sys.stderr)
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
        text, body_start = build_chunk(lines, pre_end, s, e)
        if has_error(parse_go(text).root_node):
            bad.append({"idx": i, "symbol": label,
                        "error": "tree-sitter re-parse has ERROR node"})
            continue
        safe = "".join(ch if ch.isalnum() or ch in "_-" else "_"
                       for ch in label.split("+")[0])[:40] or "x"
        fn = out / f"chunk_{i:02d}_{safe}.go"
        fn.write_text(text, encoding="utf-8")
        manifest.append({
            "idx": i,
            "file": fn.name,
            "lines": f"{s}-{e}",
            "start_line": s,
            "end_line": e,
            "n_lines": e - s + 1,
            "symbol": label,
            "class": None,
            "body_start": body_start,
            "source": src.name,
        })

    if not args.no_git:
        _git(["add", "-A"], out)
        _git(["commit", "-qm", "chunks"], out, check=False)

    print(f"\n切成 {len(manifest)} 块（源文件 {len(lines)} 行，前导 {pre_end} 行）")
    for c in manifest:
        print(f"  {c['file']:48} 源行 {c['lines']:12} {c['n_lines']:4} 行")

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
           "failed_detail": bad,
           "token_loss": token_loss}
    if not manifest:
        # 0 块必须显式说明原因：否则下游分不清「没东西可审」和「切分静默失败」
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
