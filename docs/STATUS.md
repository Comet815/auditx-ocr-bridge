# STATUS — auditx-ocr-bridge 台账

维护：缪斯（每日对账事实字段）。规则：谁合并谁更新，不更新等于没交。
本文件是状态镜像，不是交付物：**可直推 main，但直推只许改这一个文件**；
其余文件照旧走分支 + PR。ci.yml 对 docs/STATUS.md 设 paths-ignore（小凛加）。
归属：每条注明谁写的；本地环境/私有引擎归小凛，账号/定时任务/Joe 本人状态归缪斯。
事实冲突时以能看到那一侧为准。数字一律带日期，
且必须是有人数过的，数不出来写「未核」。

最后核对：2026-12-31 00:40 · 缪斯对账更新机械字段（main 指向、CI、未合并 PR）
（2026-12-31 缪斯补：OCR 全链路新编排器真跑贯通，见下条；main = ffe9d17，CI 最近两跑 success，未合并 PR：0）
（2026-12-03 小凛补：diff 变体真跑 + 脚本自测 22 项，见下一步 2）

## 现在能对外说什么（每条附可复跑入口，无入口不写）

- 分段与行号回映的验证强度（2026-11-30 更新）：JS 有昆仑云函数真实项目代码
  ——9 个目录（函数 8 个 + common 共享目录），其中 learn/index.js
  （625 行）端到端验过，其余未逐个验；Vue 有昆仑 .vue 真实文件
  （20 个回归）；Python 为私有引擎与夹具、TS 为夹具与工具链，
  两者客户分布未验；Go/Rust 为开源文件，客户分布未验；
  Java 为夹具 + 适配器分发 + CI 几何真值 + **公开代码分布回归**
  （3 个公开项目、15 个真实文件、37,555 行，四类失败全零，
  小凛按固定 commit 独立复现），客户项目分布未验——对外表述
  不许省「公开项目」四字。口径备注：早期记录里的「13」是云函数目录下
  .js 文件总数（8 个函数入口 + common 内 5 个模块文件），不是云函数个数。
  入口：`python qa/regress_chunker.py`（含 Java 几何真值）；
  `python qa/regress_java_public.py --src-root <样本根目录>`；
  边界见 `docs/OSSRC-VS-CLIENT.md` 与 `docs/JAVA-PUBLIC-REGRESSION.md`。
  （缪斯；样本出处经小凛核正）
- 损坏/畸形源文件绝不 traceback，契约已进 CI。2026-11-27 实测：
  56 个语料文件零违反。入口：`python qa/regress_robustness.py`。（缪斯）
- 仓库自检（2026-12-03）：test_bridge 119、selftest_js 116、
  selftest_java 38、--post 契约 13、diff 脚本 22、编码变体 21、
  token 度量 15（2026-12-03 新增，已进四矩阵），全过；CI 四矩阵同守。入口：`python tests/test_bridge.py` 等。（缪斯）
- OCR→适配器→签名账本→包外验证器全链路贯通（2026-12-31 更新，
  旧口径「手工全链、CI 覆盖不到、无公开复跑入口」作废）：私有引擎
  auditx-core 新增一键编排 `run_ocr_chain.py`，PyGoat `settings.py` 与
  自造 Vue SFC 各真跑一份签审案，V1–V11 全绿；负向篡改案 V11 三项报错、
  退出码 1。真跑抓出并修掉两个缺口，均已合入 main 并过四矩阵 CI：
  PR #31（逐字证据附源 `uri`）、PR #32（Vue 虚拟前导改等量空行填充，
  chunk_vue 0.2.0）。编排依赖公开 bridge ≥ ffe9d17 与公开 verifier。
  缪斯独立复核（2026-12-31）：证据包 SHA-256 对上，包外验证器异机复跑
  两签审案全绿、负向案退出码 1。（小凛交付，缪斯复核）
- auditx-verifier（2026-11-30）：V11 已验行号——引文须位于 uri 所标行号处
  （PR #4 合入，main 6ee4c6a）；示例数据已按修正后的生成器重发
  （PR #5，b20eb53：demo F-002 改 :8、handoff F-003 改 :24，
  两例均改构建时一次性密钥），case-demo / case-handoff /
  case-muse-seat-01 三案全过、case-tampered 按预期失败，CI 绿。
  入口：`python verify_review_brain.py examples/<case>`；
  `python tests/test_v11_line_anchor.py`（12 项）。
  （小凛重发并合入；缪斯在合并后的 main 上复跑确认）
- main 以 `git log -1` 为准（台账写自身 sha 必然过时）；
  本行记录 2026-12-05 13:24 时 bridge main 指向 917fb1d；
  CI 绿（Actions run #130，四矩阵全过）；未合并 PR：无。（缪斯）

## 下一步（最多 3 条）

1. ~~解析器静默丢 token 的度量~~ → issue #14 **已关闭**（2026-12-03，合同定稿 +
   Go 端实施完毕）。计数法 `uncovered-v2`（2026-12-04 由 v1 升级，见下），Go 端产出 `token_loss` 字段（小凛）。
   实测 135 个公开 Go 文件 / 266,621 token 丢失 0，截断 671 点也全部报 ERROR
   ——「静默丢 token」**没复现**，字段按「常驻哨兵」定位。
   入口：`python tests/test_token_loss.py`（15 项，已进四矩阵）。
   失败写 `state=unmeasured`（不省略）、回归改基线等值（升也红降也红）。
   其余六种语言（JS/TS/Vue/Rust/Java/Python）的写出端：老板 2026-12-03 裁决
   **等以后**，接的时候新开 issue。
2. ~~diff 模式补 `--from/--to/--commit` 变体样本~~ → 2026-12-03 已补（小凛）：
   脚本加 `--variant worktree|commit|range`，两种变体 × 四类场景全部真跑通过
   （commit 1/3/2/1 条、range 1/3/3/1 条，finding 全部指向被改文件），
   `single` 两种变体都拿到内容层断言。见 `docs/DIFF-MODE.md`。入口：
   `python qa/regress_diff_mode.py --scenario all --variant range`。
   口径：真跑证据仍只有 deepseek 一家端点，换模型要重跑。
3. 分布验证拆两半（老板 2026-12-04 批准）：代码形状一半走公开代码
   代偿回归——七个语言（Python/JS/TS/Vue/Go/Rust/Java）去 GitHub
   找含高风险形状（生成代码、cgo、过程宏、深泛型等）的公开项目，
   按固定 commit 跑，口径同 Java 先例（公开代码分布，非客户分布），
   缪斯已跑完（2026-12-04：15 个项目 / 282 文件 / 576,556 行，
   traceback 0；JS 的 UMD 五个文件已修——根因是回退路径切出只含
   IIFE 开口行的碎片块、failed 为假阳性，PR #19 已合（2026-12-04，
   回退分支只跳 empty_statement，chunk_ts 同修，小凛复核通过）；
   TS 5 个文件撞 grammar 上限——grammar 缺 `in`/`out` 型变
   标注（TS 4.7）与 `export type * from`（TS 5.0），且
   0.23.2 已是上游最新版、无版可升（小凛查实，上游 issue
   开着）；Joe 拍板路径 B，PR #25 已合（2026-12-04，解析失败
   整文件成块 + manifest 标 unparsed=parse_error，小凛复核
   通过）；Go 0 块文件：小凛全仓量
   moby@8955d8d 5,662 个 Go 文件里 160 个 0 块（缪斯样本里的
   3 个只是抽样数），PR #23 已合的版本（2026-12-04）是 160 个
   全部整文件成块；收窄版 PR #26 也已合：155 个有注释或内容
   的（含 4 个 cgo）整文件成块，剩 5 个真只有 package 一行
   （无注释），改 0 块 + manifest 写明
   skipped=no_reviewable_units——两个口径按合并先后分开记，
   别混。缪斯已在 PR #26 的头 8006973 上复跑确认（121 项全过、
   5 个文件逐个复现）；Java 同形
   洞 PR #24 已合（petclinic 23 个 package-info.java 整文件
   成块；真只有 package 的 0 块在 manifest 写明
   skipped=no_reviewable_units，缪斯复核通过）；Python 同形
   洞 PR #29 已合（2026-12-04，审查庭 PyGoat 校准案撞出：
   只有模块级语句的文件整文件当前导、0 块静默，settings.py
   的硬编码密钥就这样漏审；修法同口径——有语句或注释整文件
   成块、只剩空行才 0 块 + skipped，Z 组测试钉住，PyGoat
   全仓复跑 93→113 块）；Go token 哨兵
   1,614,600 个 token 丢失 65——已修（PR #21）：切词器把文档
   注释的反引号当跨行原始串的假阳性，解析器无丢失；计数法升
   uncovered-v2 后该文件读数 149,935 个 token、丢失 0（v1 为
   145,616/65，两代不可比）；小凛自跑复现、缪斯独立复核；
   草稿在缪斯侧待审，未入仓。客户分布与真实
   模型断言措辞一半仍等第一个客户项目。

## 卡在谁身上

- 下一步 1、2 已交；3 的形状半缪斯执行中，客户半卡客户数据。
- ~~昨晚（2026-12-02）Joe 与小凛共同完成一段工作，成果尚未入库~~（缪斯记，Joe 2026-12-03 指示）
  → 2026-12-03 老板拍板：不用入库，本条销掉。（小凛）

## 待老板拍板

- 审查庭升级：验证器已于 2026-11-30 收口；老板 2026-12-04 定调
  不急——先想清适用场景与人群，再定升级方向，此项不催。
- 日报已定：每日 08:50 由缪斯发主聊天，5 行以内，
  含一行「今天要不要他做事」。
