#!/usr/bin/env python3
"""regress_java_public — Java 分块器的公开代码分布回归（缪斯）

目的：chunk_java 此前只在自造夹具上验过（机制已验、分布未验）。
本脚本在一组**公开可用的真实 Java 项目**上跑分块 + 几何真值 +
符号表对照，把失败按四类记下来：

  解析失败 / 分块不合理 / body_start 偏移（几何不符） / 符号表漏收

样本口径：公开代码能代表分布——这不是客户项目验收，结论里不许
写成「客户项目已验」。

样本（固定 commit，见 docs/JAVA-PUBLIC-REGRESSION.md）：
  spring-projects/spring-petclinic @ 6b2ad3e46f086bcafdb102314a605e837f582e1e
  apache/commons-lang              @ 102eeb6425493777fedd5a7176c8369f82885bf8
  google/guava                     @ cdb3863e02e9e728848727b3c132f94f8c22cd26

用法：python qa/regress_java_public.py --src-root <含 petclinic/lang/guava 的目录>
输出：逐文件一行结论 + 末尾汇总；机器可读结果写 --json 路径（可选）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import java_symbols  # noqa: E402
from tree_sitter import Language, Parser  # noqa: E402
import tree_sitter_java as tsj  # noqa: E402

CORPUS = [
    ("petclinic", "src/main/java/org/springframework/samples/petclinic/owner/PetController.java"),
    ("petclinic", "src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java"),
    ("petclinic", "src/main/java/org/springframework/samples/petclinic/owner/Owner.java"),
    ("petclinic", "src/main/java/org/springframework/samples/petclinic/owner/VisitController.java"),
    ("petclinic", "src/main/java/org/springframework/samples/petclinic/vet/Vet.java"),
    ("lang", "src/main/java/org/apache/commons/lang3/StringUtils.java"),
    ("lang", "src/main/java/org/apache/commons/lang3/ArrayUtils.java"),
    ("lang", "src/main/java/org/apache/commons/lang3/time/DateUtils.java"),
    ("lang", "src/main/java/org/apache/commons/lang3/builder/ToStringStyle.java"),
    ("guava", "guava/src/com/google/common/cache/LocalCache.java"),
    ("guava", "guava/src/com/google/common/collect/Maps.java"),
    ("guava", "guava/src/com/google/common/base/CharMatcher.java"),
    ("guava", "guava/src/com/google/common/cache/RemovalCause.java"),
    ("guava", "guava/src/com/google/common/util/concurrent/Service.java"),
    ("guava", "guava/src/com/google/common/collect/ImmutableList.java"),
]

_TYPE_NODES = {
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
}


def declared_names(path: Path) -> set[str]:
    """独立于 java_symbols 实现的声明名抽取（只走声明节点，互为对照）。"""
    src = path.read_bytes()
    tree = Parser(Language(tsj.language())).parse(src)
    out: set[str] = set()

    def text(node):
        return src[node.start_byte:node.end_byte].decode("utf-8", "replace")

    def walk(node):
        t = node.type
        if t in _TYPE_NODES or t in ("method_declaration", "constructor_declaration"):
            n = node.child_by_field_name("name")
            if n is not None:
                out.add(text(n))
        elif t in ("field_declaration", "constant_declaration"):
            for ch in node.children:
                if ch.type == "variable_declarator":
                    n = ch.child_by_field_name("name")
                    if n is not None:
                        out.add(text(n))
        elif t == "enum_constant":
            n = node.child_by_field_name("name")
            if n is not None:
                out.add(text(n))
        for ch in node.children:
            walk(ch)

    walk(tree.root_node)
    return out


def run_chunker(src: Path, out: Path, max_lines: int | None):
    argv = [sys.executable, str(ROOT / "chunk_java.py"), str(src),
            "--out", str(out), "--no-git"]
    if max_lines:
        argv += ["--max-lines", str(max_lines)]
    r = subprocess.run(argv, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    chunks = sorted(out.glob("chunk_*.java")) if out.exists() else []
    failed = []
    man = out / "manifest.json"
    if man.exists():
        try:
            m = json.loads(man.read_text(encoding="utf-8"))
            failed = m.get("failed") or []
        except (OSError, ValueError):
            pass
    return r, chunks, failed


def run_regress(src: Path, work: Path, max_lines: int):
    d = work / f"regress_{max_lines}"
    d.mkdir(parents=True, exist_ok=True)
    target = d / src.name
    target.write_bytes(src.read_bytes())
    cmd = f"{sys.executable} {ROOT / 'chunk_java.py'}"
    r = subprocess.run(
        [sys.executable, str(ROOT / "qa" / "regress_chunker.py"),
         "--cmd", cmd, "--target", str(d), "--ext", ".java",
         "--max-lines", str(max_lines)],
        cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-root", required=True)
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    src_root = Path(args.src_root)

    results = []
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        for proj, rel in CORPUS:
            src = src_root / proj / rel
            row = {"project": proj, "file": rel, "lines": 0,
                   "parse_fail": [], "geometry": [], "unreasonable": [],
                   "symbol_miss": []}
            if not src.exists():
                row["parse_fail"].append("样本缺失")
                results.append(row)
                print(f"❌ {proj}/{src.name} 样本缺失")
                continue
            row["lines"] = len(src.read_text(
                encoding="utf-8-sig", errors="replace").splitlines())
            work = td / proj / src.stem
            work.mkdir(parents=True, exist_ok=True)

            for ml in (None, 20):
                r, chunks, failed = run_chunker(
                    src, work / f"out_{ml or 'default'}", ml)
                tag = f"max={ml or 'default'}"
                if r.returncode == 2:
                    row["parse_fail"].append(
                        f"{tag}: rc=2 {(r.stderr or '').strip()[:120]}")
                if failed:
                    row["parse_fail"].append(f"{tag}: manifest failed={failed}")
                if r.returncode == 0 and not chunks:
                    row["unreasonable"].append(f"{tag}: 0 块")
                row[f"chunks_{ml or 'default'}"] = len(chunks)

            for ml in (240, 20):
                r = run_regress(src, work, ml)
                if r.returncode != 0:
                    tail = (r.stdout + r.stderr).strip().splitlines()
                    row["geometry"].append(
                        f"max={ml}: " + (tail[-1][:200] if tail else "rc!=0"))

            miss = declared_names(src) - java_symbols.collect_java_symbols(src)
            if miss:
                row["symbol_miss"] = sorted(miss)

            results.append(row)
            bad = (row["parse_fail"] or row["geometry"]
                   or row["unreasonable"] or row["symbol_miss"])
            print(f"{'❌' if bad else '✅'} {proj}/{src.name} "
                  f"({row['lines']} 行, 块 {row.get('chunks_default')}/"
                  f"{row.get('chunks_20')})"
                  + (f" 解析={row['parse_fail']} 几何={row['geometry']} "
                     f"不合理={row['unreasonable']} 漏收={row['symbol_miss']}"
                     if bad else ""))

    tot = len(results)
    def n(key):
        return sum(1 for r in results if r[key])
    print(f"\n汇总：{tot} 个文件；解析失败 {n('parse_fail')}，"
          f"几何不符 {n('geometry')}，分块不合理 {n('unreasonable')}，"
          f"符号漏收 {n('symbol_miss')}")
    if args.json:
        Path(args.json).write_text(
            json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if any(r["parse_fail"] or r["geometry"] or r["unreasonable"]
                    or r["symbol_miss"] for r in results) else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    sys.exit(main())
