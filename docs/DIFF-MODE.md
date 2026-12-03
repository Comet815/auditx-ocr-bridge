# diff 模式（`ocr review`）回归记录

## 2026-11-19 的结论（历史）

2026-11-19 实测：open-code-review 的 diff 模式（`ocr review`，只审 git diff）
可用，且对同一批缺陷，diff 审查的定位比整文件 scan 更准——diff 自带上下文，
模型报的行号就是改动行附近，不需要先分段。这一结论此后被当作已知事实引用，
但之后适配器与分段器经历多次提交（映射表、回映、行号规整、输入加载层都动过），
diff 模式的输出再没有完整流经过一次适配器。**没有证据它失效，也没有证据它还有效。**

## 2026-11-27 复验（接手工单任务 2）：链路已通，真跑已补

这次复验由两人分工完成：脚本与 CLI 界面验证在无模型端点的云端 VM 上做，
带模型的真跑在配了端点的本机做。**结论是链路有效**，下面分开写证据。

### 已证实（带真实模型的一次完整真跑）

```
$ python qa/regress_diff_mode.py --ocr-cmd "C:\Users\Administrator\AppData\Roaming\npm\ocr.cmd"
ocr CLI 可用：https://github.com/alibaba/open-code-review
已造仓库：calc.py 引入未定义的 tax_rate（坏改动，未提交）
✅ diff 模式链路通过：ocr review → 适配器 → 1 条 finding，其中 1 条指向 calc.py
exit 0
```

| 项 | 值 |
|---|---|
| 时间 | 2026-11-27 17:2x（Asia/Shanghai） |
| 机器 | Windows 本机（与 11-19 那次同一台），Python 3.15 |
| 上游 | open-code-review v1.14.4（d4f568f7）windows/amd64，构建于 2026-11-26 |
| 模型端点 | `~/.opencodereview/config.json` 的 deepseek provider（deepseek-chat） |
| 样本 | 临时 git 仓库，`calc.py` 未提交改动引入未定义的 `tax_rate` |
| 结果 | 模型报 1 条，适配器转换 1 条，locator 指向 `calc.py` |

这条证据同时答掉了 11-19 之后一直悬着的问题：**适配器在 3a673c6 上仍然吃得下
diff 模式的输出**。11-19 的结论可以在「这个版本、这个形状」的范围内继续引用。

### 已证实（脚本 machinery 与上游界面，无模型也能验）

- 上游 CLI 界面未变：`review` 子命令仍在，`--format json`、`--from/--to/--commit`
  等用法与 11-19 时一致（v1.14.4 实测 `ocr version` 与 `review --help`）。
- 脚本 machinery 完整跑通：临时仓库、基线提交、坏改动都按预期生成。
- 适配器侧不需要任何改动即可被脚本驱动。

### 仍未证实的（别把上面那条真跑读大）

- ~~只跑过**一个**坏改动样本~~ → **2026-11-30 已补多文件 / 大 diff / 只删不增**，见下一节。
  ~~仍没跑过的是 `--from/--to/--commit` 各变体~~ → **2026-12-02 变体也补了**，见再下一节。
- 只验过 deepseek 一家端点。模型换家，措辞变了，finding 条数可能变 0——
  那时退出码 1 未必是链路坏了，读脚本的错误文案区分。
- 「diff 审查定位比 scan 更准」是 11-19 的对比结论，这次没有重做对比，
  引用时仍按 11-19 的强度写。

## 2026-11-30 补样：多文件 / 大 diff / 只删不增

11-27 只跑了一个坏改动样本，台账里一直挂着「多文件 diff、大 diff、只删不增一次没跑过」。
这次把 `qa/regress_diff_mode.py` 改成 `--scenario` 可复跑（`single` / `multi` /
`large` / `delete` / `all`），四类各真跑一次：

| 场景 | 造法 | 模型 | 结果 |
|---|---|---|---|
| `single` | 单文件、一处未定义名（11-27 原样） | deepseek-chat | 1 条，1 条指向改动文件 |
| `multi` | 三文件各一处未定义名（pricing / auth / report） | deepseek-chat | 3 条，**3 条都指向改动文件** |
| `large` | 单文件改 `run()` + 追加 40 个辅助函数（数百行、多 hunk） | deepseek-chat | 2 条，2 条指向改动文件 |
| `delete` | 只删不增：删掉 `req is None` 的参数校验 | deepseek-chat | 1 条，1 条指向改动文件 |

- 环境：本机 Windows、Python 3.15.2、open-code-review v1.14.4 (d4f568f7)、
  provider `deepseek`（deepseek-chat），2026-11-30 19:0x。
- 结论：diff 输出的**形状**在四类样本上都能被适配器吃下——多文件时 comments
  带多个 path，大 diff 时行号仍是仓库真实行号，只删不增的 diff 也有 comments。
- 口径提醒：这只证明「适配器吃得下」，不证明「模型每次都报得到」。`delete`
  这类模型本来就可能 0 条，所以脚本对非 `single` 场景只强制链路层
  （ocr 出 JSON → 适配器吃下 → 校验无问题），内容层只记录条数与命中数。
  把两者混成一个退出码，下次真坏了反而读不出来。

脚本本体的 CI 覆盖同步扩到 19 项（`tests/test_diff_mode_script.py` 新增
`--scenario` 的四条：未知场景 rc=2、multi 能跑完、非强制场景 0 条不判失败、
all 汇总四个场景）。真跑与 CI 的分工不变：CI 锁脚本，真跑锁适配器形状。

## 2026-12-02 补变体：`--commit` 与 `--from/--to`

11-30 那轮只跑了工作区（`ocr review` 不带范围参数）。CLI 另两种取 diff 的方式
一次没验：`--commit <sha>`（审一个已提交的提交）、`--from <base> --to <head>`（审区间）。
这次给脚本加 `--variant worktree|commit|range`（默认 worktree，行为不变），两种变体各真跑一遍：

| 变体 | 场景 | 模型 | 结果 |
|---|---|---|---|
| `commit`（`--commit <sha>`） | single / multi / large / delete | deepseek-chat | 1 / 3 / 2 / 1 条，全部指向被改文件 |
| `range`（`--from base --to head`） | single / multi / large / delete | deepseek-chat | 1 / 3 / 3 / 1 条，全部指向被改文件 |

- 环境同上一节：本机 Windows、Python 3.15.2、provider `deepseek`（deepseek-chat），2026-12-03。
  上游版本：起跑时 v1.14.4，跑到一半被 `npm i -g @alibaba-group/open-code-review@1.14.8`
  升到 **v1.14.8 (8cabd573)**；两种变体在 1.14.8 上各整轮重跑，数字与首轮一致
  （见上表，1.14.8 是干净的一轮）。
- 结论：三种取 diff 方式的输出形状都能被适配器吃下，行号仍是仓库真实行号；
  `single` 两种变体都拿到了内容层断言（≥1 条且指向被改文件）。
- rc=127 那条不是链路问题，是**安装撞车**：`--scenario all --variant range` 首跑时
  multi 场景报 rc=127「找不到可执行文件 ocr.cmd」。同一分钟（本地 22:16:04）正在跑
  `npm i -g ...@1.14.8`，npm 安装过程删掉旧垫片，回归正好撞上。
  证据：npm 调试日志 `2026-12-03T14_16_04_048Z-debug-0.log`（argv 即上面那条安装命令），
  垫片三个文件 mtime 均为 22:16:15，`ocr version` 由 1.14.4 变 1.14.8。
  不加重试分支；但以后若无升级动作仍报同样的 127，先查垫片是不是被替换/锁住。
- 脚本自测同步 19 → 22 项：未知 `--variant` rc=2、`--variant commit` 真把
  `--commit <sha>` 传上游、`--variant range` 真把 `--from/--to` 传上游。
  这一条必须让假 ocr 查参数——**漏传只是退化成「审工作区」，退出码照样 0**，
  不查参数就测不出来。


## 本轮修掉的三个 Windows 缺陷（实测复现后修，现有测试守）

`qa/regress_diff_mode.py` 初版在 Windows 上有三处会直接崩，均已复现并修。
**这三个坑能活下来，根因是同一个：这个脚本从来没进过 CI**——它只在一台 Linux VM
上跑过一次。所以修完之后，`tests/test_diff_mode_script.py` 用假 ocr 把脚本本体
接进了 CI 四矩阵（见下节）。

1. **`ocr` 找不到时抛 traceback，而不是干净报环境缺失。**
   npm 装的 `ocr` 是 `ocr.cmd` / `ocr.ps1` 垫片，`subprocess` 不带 shell 解析不了
   裸名 `ocr`，抛 `FileNotFoundError`，脚本以 rc=1 崩掉——和「链路断言失败」
   同一个退出码，等于把环境问题误报成代码问题。
   修法：`run()` 捕获 `FileNotFoundError`/`OSError`，返回 rc=127 的
   `CompletedProcess`，由调用方按「环境缺失」走 rc=3。
2. **`--ocr-cmd` 传 Windows 路径会被 `shlex.split` 吃掉反斜杠。**
   `shlex.split(r'C:\Users\A\AppData\Roaming\npm\ocr.cmd')` 的结果是
   `['C:UsersAAppDataRoamingnpmocr.cmd']`——整条路径被压平成一个不存在的名字。
   修法：`shlex.split(..., posix=(os.name != "nt"))`。
3. **改成非 POSIX 模式后又冒出第三个：引号被留在 token 里。**
   `shlex.split('"C:\\Python\\python.exe" "stub.py"', posix=False)` 得到
   `['"C:\\Python\\python.exe"', '"stub.py"']`——subprocess 拿着带引号的
   可执行名去找文件，必然找不到。只写 `posix=(os.name!="nt")` 会把它修成
   「另一种失败」，不是修好。修法：切完再把成对的首尾引号剥掉（`split_cmd()`）。

修完复验：裸 `ocr` 场景 rc=3 并打印
`环境缺失：ocr CLI 不可运行（'ocr'）：找不到可执行文件`；
反斜杠路径、带引号命令、含空格路径场景均 rc=0 拿到上面的真跑结果。

## 这个脚本现在有 CI 覆盖（2026-11-27 补）

`tests/test_diff_mode_script.py`：假 ocr（不碰真模型）驱动脚本本体，15 项断言，
锁四类行为——

- 退出码语义：链路通过 0 / 模型 0 报 1 / 上游失败或未配模型 3；
- 缺工具不崩：rc=3 且**不得出现 traceback**；
- 命令切分：无引号、带引号、路径含空格三种都能起来（上面第 2、3 个坑的回归面）；
- 探测与失败分支分开：假 ocr 的 `version` 正常、`review` 才失败，确保测的是
  真分支而不是卡在环境探测（写测试时自己踩过这个）。

**它替代不了真跑**：这条只锁脚本 machinery 与退出码，不证明适配器吃得下真实
模型输出。真跑证据在上面的表格里，两者分工不同，别互相冒充。

## 在带模型的机器上复跑

```bash
ocr config   # 或设置 OCR_LLM_URL / OCR_LLM_TOKEN / OCR_LLM_MODEL
python qa/regress_diff_mode.py            # ocr 在 PATH 时
python qa/regress_diff_mode.py --scenario all   # 四类样本全跑（多文件/大 diff/只删不增）
python qa/regress_diff_mode.py --scenario all --variant range   # 四类 × 两提交区间
python qa/regress_diff_mode.py --scenario all --variant commit  # 四类 × 单个已提交提交
python qa/regress_diff_mode.py --ocr-cmd "C:/Users/me/AppData/Roaming/npm/ocr.cmd"     # Windows 垫片
python qa/regress_diff_mode.py --ocr-cmd "bun x @alibaba-group/open-code-review"       # 无 node 时
```

退出码 0 = 链路通过（适配器吃下 diff 输出、至少 1 条 finding 指向被改文件）；
1 = 链路断言失败（这才是需要查适配器的信号）；3 = 环境缺失；
2 = 脚本自身用法/内部错误。

## 与 scan 模式的关系

diff 模式不经过分段器：diff 本身就是小块，行号是仓库文件的真实行号，
适配器在无 manifest 模式下消费即可。因此分段器历次改动（chunk-manifest/2、
body_start 几何）不影响 diff 模式；真正可能影响它的是适配器的输入加载与
字段映射。3a673c6 的三处改动（顶层数组拒绝、行号规整、comments 类型守卫）
都针对 scan 模式的真实输出形状，而上面那次真跑证明 diff 模式（同为顶层对象
+ comments 数组）形状兼容——这一条现在是**跑出来的**，不是读代码推的。
