# 分段器鲁棒性：损坏/畸形源文件的实测记录

日期：2026-11-27（接手工单）。基线 main 57f7e53。
可复跑脚本：`qa/regress_robustness.py`（语料运行时生成，56 个文件 =
7 个语言入口 × 8 类输入；断言：无 Traceback、退出码 ∈ {0,1,2}、
失败必给原因、批量不被单个坏文件中断）。

## 契约

坏文件只能三选一：切出块（rc=0）、部分块失败（rc=1）、干净拒绝
（rc=2 且 stderr 说清原因）。**绝不 traceback。**

## 修复前实测（先复现，逐项对源文件与 traceback 定性）

| 输入 | 结果 | 定性 |
|---|---|---|
| 二进制垃圾（随机字节）× 7 入口 | **全部 Traceback**（UnicodeDecodeError，rc=1） | 真 bug：读文件没兜解码失败 |
| 200 层嵌套 · Go / Rust | **Traceback**（RecursionError，死在 has_error 递归） | 真 bug：同一递归实现在 js/ts 里也有，只是阈值没撞到 |
| 200 层嵌套 · Python | **Traceback**（IndentationError） | CPython 自身缩进上限 100 层；崩点在 preamble_end 的裸 ast.parse |
| 语法损坏 · Python | **Traceback**（SyntaxError） | 真 bug：chunk_big 全程没有 SyntaxError 处理，其他语言是干净 rc=2 |
| 截断到一半 | js/ts/rs/vue 干净 rc=2 拒绝；go/py rc=0（切口恰落在完整单元上） | 行为差异，非崩溃，见「没修」 |
| 空文件 / 纯注释 | rc=0 零块（py/js/ts/rs）；go 空文件 rc=2（无 package 子句）；vue 无 script 块 rc=2 | 均干净，符合各自既有语义 |
| 超长单行（200 KB） | 全部正常 | 初测 rs/vue 的 rc=2 是**语料错误**（Rust const 缺类型标注、vue 没包 script 块），改对语料后 rc=0——分段器没错 |

## 修了什么（最小改动，语义不变）

1. **has_error 改迭代**（chunk_js / chunk_ts / chunk_go / chunk_rust
   四处同一实现；chunk_vue 复用 js/ts 的同名函数，一并受益）。
   显式栈遍历，布尔语义与递归版一致。修后 Go/Rust 200 层正常出块；
   额外探针：JS 1000 层嵌套 rc=0 出块。
   崩溃阈值随嵌套形状变（2026-11-27 小凛复核：本仓语料里 go/rs 200 层都崩；
   换成 `map[string]` 链式时 Go 要到约 600 层、Rust 仍是 200 层）。
   所以「200 层」是**语料相关的实测值**，不是保证下限——迭代版没有阈值。
2. **读文件兜 UnicodeDecodeError**（七个分段器入口各一处，含 2026-11-30 加入的 chunk_java）：
   不是合法 UTF-8 → stderr 一句「源文件不是合法的 UTF-8 文本」+ rc=2。
3. **chunk_big 兜 SyntaxError**：main 里 preamble_end + collect_items
   包一层，语法损坏 → rc=2，与其他语言「先修语法再切」的立场对齐。

验证：修复后 56 个语料文件零违反；撤掉修复（git stash）脚本立刻红，
点名 11 个文件 19 条违反；全量门禁 117 + 116 + 13 + regress 七步
在修复前后都不变、未动任何断言。

## 没修（记录在案，等裁决或等数据）

- **损坏文件的语言间行为差异没有统一**：Go 的解析器能恢复就切出
  能切的块，js/ts/rs 是整文件 ERROR 就拒绝。哪边是产品立场，
  不是鲁棒性问题，是设计问题，本文不替它定。

  > **裁决（2026-11-27，小凛）**：暂不统一，理由是**这本来就不是策略分歧**。
  > 四个分段器用的是同一个 `has_error` 闸门、代码路径一致（已核对：
  > chunk_go/js/rust/ts 都是在 `main` 里 `if has_error(parse(...).root_node): return 2`）。
  > 观察到的不一致来自**各语言解析器的错误恢复策略**——Go 的解析器在某些
  > 损坏形态下不产出 ERROR 节点，坏 token 被它自己丢掉了。
  > 要统一，得先能度量「解析器悄悄丢了什么」，那是给 manifest 加字段的事，
  > 按契约冻结的规矩单独开 issue，不在今天预支。
  >
  > 实际面积比看起来窄：小凛复核时把六种语言的夹具各截断到 60%，
  > go/js/rs 都是干净的 `rc=2`（「源文件本身解析就有 ERROR 节点」），
  > 不是「能恢复就切」；py 因为截断点恰在完整函数之后、文件本身合法，
  > 所以 `rc=0`——那是对的，不是静默丢弃。

  > **实测回头（2026-12-03，小凛）**：度量落地后（`token_loss.py`，口径
  > `uncovered-v2`：token 不落在任何叶节点内即算丢失），在 135 个公开 Go 文件
  > （gin / cobra / urfave-cli，266,621 个 token）上丢失为 **0**；又把
  > gin/tree.go 按 37 字节步长截了 671 个点，全部产出 ERROR 节点，
  > 「无 ERROR 但有丢失」命中 0 个。也就是说上面那句「某些损坏形态」
  > 在 tree_sitter_go 0.25/0.27 + 这批语料上**没复现**。
  > 字段由此按「常驻哨兵」定位：不证明今天有损失，只保证哪天真丢了看得见。
- **切词器的反引号边界（2026-12-04，小凛）**：注释里的 Markdown 反引号
  （`` `name` ``）原先被当成跨行原始串，一个 token 吞掉后文几行代码、跨多个
  叶节点，在 moby 的 `control.pb.go`（commit 8955d8d）上刷出 65 个假「丢失」，
  同时把被吞的真 token 从总数里扣掉。修后同一文件 149,935 个 token、丢失 0
  （修前 145,616 / 65）。口径随之升 `uncovered-v2`——旧 manifest 的 v1 读数
  与新读数不可比，只影响含反引号注释或原始串的文件。
- **0 块文件（2026-12-04，小凛）**：只剩 `package` / `import` / 注释的文件
  （典型是 cgo 的 C 前言、`doc.go`、只有 build tag 的占位文件）以前产出
  `chunks=[]` 且 `rc=0`，与「审过、没问题」分不出来。现在只要还有 package/import
  之外的东西（**注释也算**——cgo 的 C 代码就在注释里）就整文件作一块
  （`symbol=whole`、`start_line=1`）；真只剩 `package x` 的，manifest 必须带
  `"skipped": "no_reviewable_units"`，不许沉默。moby@8955d8d 的 5,662 个 Go
  文件里，0 块文件从 160 个降到 5 个，剩下 5 个都是真只有 `package x` 的空壳。
- **Python 只有模块级语句的文件（2026-12-04，缪斯，PR #29）**：没有顶层
  def/class 的文件（典型是 Django 的 `settings.py`、`urls.py`）以前整文件
  被当前导、产出 0 块且 rc=0，与「审过、没问题」分不出来——PyGoat 的
  settings.py 里硬编码的 SECRET_KEY 就这样漏过审查。现在有语句（导入、
  赋值、表达式都算）或有注释就整文件作一块（`symbol=whole`）；只剩空行
  才 0 块，manifest 写明 `skipped=no_reviewable_units`。口径与 Go/Java
  的 0 块兜底一致。
- **TS 解析失败整文件成块（2026-12-04，缪斯，PR #25）**：`tree_sitter_typescript`
  0.23.2 已是上游最新版，grammar 缺型变标注（TS 4.7）与 `export type *`
  （TS 5.0），上游 issue #370/#360 开着、无版可升。chunk_ts 以前对这类
  文件 rc=2 整文件拒收（zod v4 四个核心文件 + prettier 的 babel.d.ts
  永不进审查）；现在整文件作一块，manifest 顶层标
  `"unparsed": "parse_error"`，rc=0——标记只陈述没解析过去，真损坏文件
  同路同标记。**此路目前只有 TS 走**：py/js/java/rust 的解析失败仍是
  rc=2 拒收，按语言不同，明写在此；以后要统一另行裁决。chunk_vue 内嵌
  script 的解析失败行为未量。
- **Python 缩进超过 100 层的文件会被拒**（rc=2）：这是 CPython
  解析器自身的上限，不是分段器的限制，报错信息里带原文。
- **BOM / CRLF / 无尾换行变体不在本文范围**：PR #7 已覆盖
  （七语言 × 三变体），不重复造。
- **Windows 未验**：本轮脚本与修复只在 Linux 跑过。修复本身是
  纯 Python 逻辑（迭代遍历、异常兜底），不碰路径与控制台编码，
  但按 diff 模式的教训，这里只写「未验」，等 CI 四矩阵说话。
