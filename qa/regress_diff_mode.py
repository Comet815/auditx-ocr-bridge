#!/usr/bin/env python3
"""diff 模式回归：ocr review（git diff 审查）→ ocr_adapter 的链路复验。

背景：2026-11-19 实测 diff 模式可用（同一批缺陷，diff 审查比整文件 scan
定位更准），但此后适配器与分段器迭代多次，diff 模式再没验过。2026-11-27
补了单样本真跑；**多文件 diff、大 diff、只删不增的 diff 当时一次没跑过**，
台账里一直挂着这条（2026-11-30 补）。

本脚本把每种形状做成一类可复跑的场景（--scenario），
diff 从哪来由 --variant 决定：

  worktree  审未提交改动（默认，2026-11-27 起的形状）
  commit    审一个已提交的提交：ocr review --commit <sha>（2026-12-02 补）
  range     审两提交区间：ocr review --from <base> --to <head>（2026-12-02 补）

  single  单文件、一处未定义名（2026-11-27 那条的原样）
  multi   三文件、各一处坏改动（diff 里出现多个文件头）
  large   单文件、大改动 + 多 hunk（改动量数百行）
  delete  只删不增的 diff（删掉参数校验，模型可能报也可能不报）

每个场景的断言分两层，别混：

  链路层（所有场景都要过）：ocr review 出 JSON → 适配器吃下 → 适配器自己的
  校验无问题。这一层过了，说明「形状兼容」没被迭代弄坏。
  内容层（只有 single 强制）：至少 1 条 finding 且至少 1 条指向被改文件。
  为什么不一刀切：模型对「只删了代码」这种 diff 本来就可能 0 条，0 条是模型
  观点，不是适配器坏了；把两者混成一个退出码，下次真坏了反而读不出来。

环境要求：ocr CLI 可运行且已配置 LLM（ocr config / 环境变量）。
缺环境时脚本以退出码 3 明确报「环境缺失」，不当作链路失败。

用法：
  python qa/regress_diff_mode.py                          # 默认 single / 工作区
  python qa/regress_diff_mode.py --scenario all           # 四类全跑
  python qa/regress_diff_mode.py --scenario all --variant range   # 四类 × 区间
  python qa/regress_diff_mode.py --variant commit         # 审已提交的提交
  python qa/regress_diff_mode.py --scenario multi --ocr-cmd "C:/Users/me/AppData/Roaming/npm/ocr.cmd"

退出码：0 通过 · 1 链路断言失败 · 2 用法/内部错误 · 3 环境缺失
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADAPTER = HERE.parent / "ocr_adapter.py"


# ── 各场景的源文件与坏改动 ─────────────────────────────────────────────

SINGLE_BASE = '''\
def total(prices):
    """小计：价格求和"""
    return sum(prices)
'''

SINGLE_CHANGED = '''\
def total(prices):
    """小计：价格求和后加税"""
    return sum(prices) * tax_rate
'''

MULTI_BASE = {
    "pricing.py": '''\
def total(prices):
    return sum(prices)
''',
    "auth.py": '''\
def check(user):
    return user.is_active
''',
    "report.py": '''\
def render(rows):
    return "\\n".join(rows)
''',
}

MULTI_CHANGED = {
    # 未定义名 tax_rate
    "pricing.py": '''\
def total(prices):
    return sum(prices) * tax_rate
''',
    # 把 user.is_active 写成裸 is_active
    "auth.py": '''\
def check(user):
    return is_active
''',
    # 把 rows 写成 row
    "report.py": '''\
def render(rows):
    return "\\n".join(row)
''',
}

LARGE_BASE = '''\
def normalize(value):
    return value.strip().lower()


def run(items):
    out = []
    for it in items:
        out.append(normalize(it))
    return out
'''

LARGE_CHANGED_HEAD = '''\
def normalize(value):
    return value.strip().lower()


def run(items):
    out = []
    for it in items:
        # 改动：先过一遍批量规整，再逐条处理
        out.extend(normalize_batch(items))
    return out
'''

LARGE_TAIL = "\n".join(
    [f"def helper_{i}(x):\n    # 第 {i} 个辅助函数（大改动的一部分）\n"
     f"    return x + {i}\n" for i in range(1, 41)]) + "\n"

DELETE_BASE = '''\
def handle(req):
    if req is None:
        raise ValueError("empty request")
    return process(req)
'''

DELETE_CHANGED = '''\
def handle(req):
    return process(req)
'''


# ── 基础设施 ──────────────────────────────────────────────────────────

def split_cmd(raw: str) -> list[str]:
    """把 --ocr-cmd 切成分段，跨平台都不出错。

    两个坑都在这里（2026-11-27 实测，见 tests/test_diff_mode_script.py）：

    1. POSIX 模式下 `C:\\\\Users\\\\...` 的反斜杠被当转义符吃掉，
       整条路径压成 `C:UsersAdministrator...`。
       → Windows 上必须用非 POSIX 模式。
    2. 非 POSIX 模式**会把引号留在 token 里**：
       `'"C:\\\\Python\\\\python.exe" "stub.py"'` 切出来是
       `['"C:\\\\Python\\\\python.exe"', '"stub.py"']`，subprocess 拿着带引号的
       名字去找文件，必然找不到。
       → 切完还要把成对的首尾引号剥掉。
    """
    parts = shlex.split(raw, posix=(os.name != "nt"))
    out: list[str] = []
    for p in parts:
        if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
            p = p[1:-1]
        out.append(p)
    return out


def run(cmd, cwd=None, **kw):
    """跑一条命令。找不到可执行文件时返回 rc=127 而不是抛异常——
    「工具没装」是环境问题，该走退出码 3，不该变成 traceback。"""
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)
    except FileNotFoundError as e:
        return subprocess.CompletedProcess(
            cmd, 127, "", f"找不到可执行文件 {cmd[0]!r}：{e.strerror}")
    except OSError as e:
        return subprocess.CompletedProcess(
            cmd, 127, "", f"无法执行 {cmd[0]!r}：{e.strerror}")


def git_init(repo: Path) -> None:
    for cmd in (["git", "init", "-q"],
                ["git", "config", "user.email", "regress@example.com"],
                ["git", "config", "user.name", "regress"]):
        run(cmd, cwd=repo)


def git_commit(repo: Path, msg: str) -> None:
    run(["git", "add", "-A"], cwd=repo)
    run(["git", "commit", "-qm", msg], cwd=repo)


def git_rev(repo: Path, ref: str = "HEAD") -> str:
    return run(["git", "rev-parse", ref], cwd=repo).stdout.strip()


def variant_args(variant: str, base: str, head: str) -> list[str]:
    """worktree = 不提交，审工作区（2026-11-27 起的老形状）；
    commit = 审一个已提交的提交；range = 审两提交之间的区间。"""
    if variant == "commit":
        return ["--commit", head]
    if variant == "range":
        return ["--from", base, "--to", head]
    return []


# ── 场景构建：返回 (改动文件列表, 说明, 是否强制内容断言) ───────────────

def build_single(repo: Path) -> tuple[list[str], str, bool]:
    (repo / "calc.py").write_text(SINGLE_BASE, encoding="utf-8")
    git_commit(repo, "base")
    (repo / "calc.py").write_text(SINGLE_CHANGED, encoding="utf-8")
    return (["calc.py"], "calc.py 引入未定义的 tax_rate", True)


def build_multi(repo: Path) -> tuple[list[str], str, bool]:
    for name, text in MULTI_BASE.items():
        (repo / name).write_text(text, encoding="utf-8")
    git_commit(repo, "base")
    for name, text in MULTI_CHANGED.items():
        (repo / name).write_text(text, encoding="utf-8")
    return (list(MULTI_CHANGED), "三个文件各引入一处未定义名", False)


def build_large(repo: Path) -> tuple[list[str], str, bool]:
    (repo / "pipeline.py").write_text(LARGE_BASE, encoding="utf-8")
    git_commit(repo, "base")
    (repo / "pipeline.py").write_text(
        LARGE_CHANGED_HEAD + LARGE_TAIL, encoding="utf-8")
    return (["pipeline.py"],
            "单文件改动：改 run() + 追加 40 个辅助函数（数百行）", False)


def build_delete(repo: Path) -> tuple[list[str], str, bool]:
    (repo / "handler.py").write_text(DELETE_BASE, encoding="utf-8")
    git_commit(repo, "base")
    (repo / "handler.py").write_text(DELETE_CHANGED, encoding="utf-8")
    return (["handler.py"], "只删不增：删掉 req is None 的参数校验", False)


BUILDERS = {
    "single": build_single,
    "multi": build_multi,
    "large": build_large,
    "delete": build_delete,
}


# ── 单个场景跑一遍 ────────────────────────────────────────────────────

def run_scenario(name: str, ocr_cmd: list[str],
                 variant: str = "worktree") -> tuple[str, dict]:
    """返回 (状态, 明细)。状态：ok / link_fail / env_fail / internal。"""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "repo"
        repo.mkdir()
        git_init(repo)
        changed, desc, strict = BUILDERS[name](repo)
        base = git_rev(repo)
        if variant != "worktree":
            git_commit(repo, "change")
        head = git_rev(repo)
        tag = f"{name}/{variant}"
        print(f"\n[{tag}] 已造仓库：{desc}（改动文件：{', '.join(changed)}）")

        r = run(ocr_cmd + ["review", "--format", "json"]
                + variant_args(variant, base, head), cwd=repo)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()
            print(f"[{tag}] 环境缺失或上游失败：ocr review 未能完成"
                  f"（rc={r.returncode}）：{tail[-1][:200] if tail else ''}",
                  file=sys.stderr)
            return "env_fail", {"scenario": name, "variant": variant}

        ocr_out = Path(td) / "ocr-review.json"
        ocr_out.write_text(r.stdout, encoding="utf-8")
        mapped = Path(td) / "mapped.json"
        r = run([sys.executable, str(ADAPTER), str(ocr_out),
                 "--json", "-o", str(mapped)])
        if r.returncode not in (0, 2) or not mapped.exists():
            print(f"[{tag}] 链路失败：适配器异常（rc={r.returncode}）："
                  f"{r.stderr.strip()[:300]}", file=sys.stderr)
            return "link_fail", {"scenario": name, "variant": variant}

        data = json.loads(mapped.read_text(encoding="utf-8"))
        findings = data.get("findings") or []
        problems = data.get("validation_problems") or []
        hits = [f for f in findings
                if any(name_ in (f.get("locator") or "") for name_ in changed)]
        info = {"scenario": name, "variant": variant, "findings": len(findings),
                "hits": len(hits), "strict": strict,
                "locators": [f.get("locator") for f in findings][:6]}

        if problems:
            print(f"[{tag}] 链路失败：适配器校验未过：{problems[:3]}",
                  file=sys.stderr)
            return "link_fail", info

        if strict and (not findings or not hits):
            print(f"[{tag}] 链路失败："
                  f"{'0 条 finding' if not findings else '没有一条指向被改文件'}"
                  f"（locators={info['locators']}）", file=sys.stderr)
            return "link_fail", info

        if not findings:
            print(f"[{tag}] 链路通，但模型 0 条 finding——"
                  "这是模型观点，不是适配器形状问题（非强制场景，不判失败）")
        else:
            print(f"[{tag}] 链路通：{len(findings)} 条 finding，"
                  f"{len(hits)} 条指向被改文件")
        return "ok", info


def main() -> int:
    ap = argparse.ArgumentParser(description="diff 模式（ocr review）链路回归")
    ap.add_argument("--ocr-cmd", default=os.environ.get("OCR_CMD", "ocr"),
                    help="ocr CLI 命令（默认取 $OCR_CMD 或 ocr）")
    ap.add_argument("--scenario", default="single",
                    help="场景：single / multi / large / delete / all"
                         "（默认 single，保持 2026-11-27 的行为）")
    ap.add_argument("--variant", default="worktree",
                    choices=["worktree", "commit", "range"],
                    help="diff 来源：worktree=审未提交改动（默认）/ "
                         "commit=--commit <sha> / range=--from <base> --to <head>")
    args = ap.parse_args()

    names = list(BUILDERS) if args.scenario == "all" else [args.scenario]
    bad = [n for n in names if n not in BUILDERS]
    if bad:
        print(f"用法错误：未知场景 {bad}；可选 {list(BUILDERS)} 或 all",
              file=sys.stderr)
        return 2

    ocr_cmd = split_cmd(args.ocr_cmd)

    # ── 环境检查：ocr 能跑吗 ────────────────────────────────────────────
    probe = run(ocr_cmd + ["version"])
    if probe.returncode != 0:
        print(f"环境缺失：ocr CLI 不可运行（{args.ocr_cmd!r}）："
              f"{(probe.stderr or probe.stdout).strip()[:200]}",
              file=sys.stderr)
        return 3
    print(f"ocr CLI 可用：{probe.stdout.strip().splitlines()[-1][:80]}")

    results: list[tuple[str, dict]] = []
    for name in names:
        status, info = run_scenario(name, ocr_cmd, args.variant)
        results.append((status, info))
        if status == "env_fail":
            print("若报错指向 LLM 未配置：在本机执行 ocr config 配置模型后重跑；"
                  "这不是适配器链路的失败。", file=sys.stderr)
            return 3

    link_fail = [i for s, i in results if s == "link_fail"]
    print("\n" + "=" * 56)
    for status, info in results:
        mark = "✅" if status == "ok" else "❌"
        tag = f"{info['scenario']}/{info.get('variant', 'worktree')}"
        print(f"{mark} {tag:<18} findings={info.get('findings', '-')}"
              f" hits={info.get('hits', '-')}")
    print("=" * 56)

    if link_fail:
        print(f"链路失败：{len(link_fail)} 个场景没过", file=sys.stderr)
        return 1
    print(f"全部 {len(results)} 个场景链路通过")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    sys.exit(main())
