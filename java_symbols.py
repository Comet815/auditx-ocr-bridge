#!/usr/bin/env python3
"""java_symbols — 从 Java 源文件抽取符号表（给跨块假报过滤器用）

契约（同 js_symbols）
    collect_java_symbols(path) -> set[str]

口径：宁可多收（理由同 js_symbols：多收只让过滤更保守，少收放过假报）。

收的范围
    - 类型名（class / interface / enum / record / @interface，含嵌套）
    - 方法名、构造器名、字段名（一行多声明逐个收）、enum 常量名
    - 形参名（formal_parameter / spread_parameter，含 record 组件——
      组件即 record 的 parameters，节点同为 formal_parameter）
    - 泛型类型参数名
    - import 绑定：单类型导入收简单名；静态导入收成员名与所属类型名；
      通配导入（.*）不知道引了什么，跳过

不收：方法体内的局部变量。chunk_java 从不把一个方法体切开，局部名
永远和它的方法在同一块，不存在跨块误报面（口径同 go_symbols）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import tree_sitter_java as _tsjava
from tree_sitter import Language, Parser

_LANG = Language(_tsjava.language())

# java.lang 包：任何 Java 文件都自动导入，不需要 import。
# 理由同 go_symbols.GO_BUILTINS / rust_symbols.RUST_PRELUDE：
# 过滤器的判据是「全部符号已定义」，缺了这张表，提到 String / System /
# Math 的跨块假报在 Java 侧永远过滤不掉。
JAVA_LANG = frozenset({
    # 核心类型
    "Object", "String", "StringBuilder", "StringBuffer", "CharSequence",
    "Class", "Enum", "Record", "Void", "Package", "Module",
    # 包装类型与数字
    "Boolean", "Byte", "Character", "Short", "Integer", "Long",
    "Float", "Double", "Number", "Math", "StrictMath",
    # 系统与运行时
    "System", "Runtime", "Process", "ProcessBuilder", "Thread",
    "ThreadGroup", "Runnable", "Iterable", "Comparable", "AutoCloseable",
    # 异常与错误
    "Throwable", "Exception", "RuntimeException", "Error",
    "NullPointerException", "IllegalArgumentException",
    "IllegalStateException", "IndexOutOfBoundsException",
    "ClassCastException", "NumberFormatException",
    "UnsupportedOperationException", "ArithmeticException",
    # 字面零值与常用注解名（模型在散文里常裸提）
    "true", "false", "null", "Override", "Deprecated",
    "SuppressWarnings", "FunctionalInterface", "SafeVarargs",
})

_TYPE_DECLS = {
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
}


def _text(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _name(node, src: bytes, out: set[str]):
    nm = node.child_by_field_name("name") if node is not None else None
    if nm is not None:
        out.add(_text(nm, src))


def _collect_params(node, src: bytes, out: set[str]):
    params = node.child_by_field_name("parameters")
    if params is None:
        return
    for c in params.children:
        if c.type in ("formal_parameter", "spread_parameter"):
            _name(c, src, out)


def _identifiers_in_order(node, src: bytes, out: list[str]):
    """按源码顺序收子树里的 identifier（import 路径段要用顺序，
    栈式遍历会把顺序倒过来——第一版踩过，ids[-1] 收成了包名首段）"""
    if node.type == "identifier":
        out.append(_text(node, src))
    for c in node.children:
        _identifiers_in_order(c, src, out)


def _walk(node, src: bytes, out: set[str]):
    t = node.type

    if t in _TYPE_DECLS:
        _name(node, src, out)
        if t == "record_declaration":
            _collect_params(node, src, out)

    elif t in ("method_declaration", "constructor_declaration"):
        _name(node, src, out)
        _collect_params(node, src, out)

    elif t == "field_declaration":
        for c in node.children:
            if c.type == "variable_declarator":
                _name(c, src, out)

    elif t == "enum_constant":
        _name(node, src, out)

    elif t == "type_parameter":
        # 类型参数名是 type_identifier 子节点，没有 name 域
        for c in node.children:
            if c.type == "type_identifier":
                out.add(_text(c, src))
                break

    elif t == "import_declaration":
        # 路径段 identifier 按源码顺序收：单类型导入收最后一段
        # （简单名）；静态导入多收倒数第二段（所属类型名）与最后一段
        # （成员名）；以 * 结尾的通配导入跳过。
        ids: list[str] = []
        _identifiers_in_order(node, src, ids)
        txt = _text(node, src).rstrip().rstrip(";").rstrip()
        if ids and not txt.endswith("*"):
            out.add(ids[-1])
            if txt.startswith("import static") and len(ids) >= 2:
                out.add(ids[-2])

    for c in node.children:
        _walk(c, src, out)


def collect_java_symbols(path) -> set[str]:
    """抽取 Java 源文件的符号表 → set[str]（契约函数）

    返回值包含 **java.lang**（JAVA_LANG）：它们在任何 Java 文件里都
    自动可用，不需要 import。少了这张表，任何提到 String / System /
    Math 的断言在 Java 侧永远满足不了「全部符号已定义」，跨块假报
    过滤不掉。
    """
    src = Path(path).read_bytes()
    tree = Parser(_LANG).parse(src)
    out: set[str] = set()
    _walk(tree.root_node, src, out)
    out |= JAVA_LANG
    return out


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    if len(sys.argv) != 2:
        print("用法: python java_symbols.py <file.java>", file=sys.stderr)
        sys.exit(2)
    for s in sorted(collect_java_symbols(sys.argv[1])):
        print(s)
