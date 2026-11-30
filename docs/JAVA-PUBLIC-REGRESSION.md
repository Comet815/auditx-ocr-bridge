# Java 公开代码分布回归（2026-11-30，缪斯）

## 口径先行

这条回归验的是**公开代码分布**：三个公开可用的真实 Java 项目、
固定 commit。老板的判断是自己接不到 Java 开发（政企才用 Java），
所以口径按「公开代码能代表分布」写——**不许读成「客户项目已验」**。
客户项目分布仍未验，等第一个真实项目。

## 样本（固定 commit）

| 项目 | commit | 文件数 | 总行数 |
|---|---|---|---|
| spring-projects/spring-petclinic | `6b2ad3e46f086bcafdb102314a605e837f582e1e` | 5 | 771 |
| apache/commons-lang | `102eeb6425493777fedd5a7176c8369f82885bf8` | 4 | 24,107 |
| google/guava | `cdb3863e02e9e728848727b3c132f94f8c22cd26` | 6 | 12,677 |
| 合计 | | 15 | 37,555 |

逐文件（行数 / 默认块数 / `--max-lines 20` 块数）：

- petclinic：PetController.java 207 / 1 / 9；OwnerController.java 188 / 1 / 7；
  Owner.java 188 / 1 / 9；VisitController.java 114 / 1 / 4；Vet.java 74 / 1 / 2
- commons-lang：StringUtils.java 9,503 / 43 / 252；ArrayUtils.java 9,903 / 44 / 396；
  DateUtils.java 2,075 / 9 / 73；ToStringStyle.java 2,626 / 12 / 127
- guava：LocalCache.java 4,996 / 18 / 84；Maps.java 4,499 / 22 / 115；
  CharMatcher.java 1,836 / 8 / 71；RemovalCause.java 94 / 1 / 1；
  Service.java 295 / 1 / 1；ImmutableList.java 957 / 4 / 39

形态覆盖：Spring 控制器与 JPA 实体（注解密集）、巨型工具类
（近万行单类）、嵌套类密集的缓存实现、interface、enum、抽象类与重泛型。

## 方法

入口：`python qa/regress_java_public.py --src-root <样本根目录>`（脚本随本 PR 入仓）。

1. 每文件跑 `chunk_java.py` 两档：默认（240）与 `--max-lines 20`，
   记退出码、块数、manifest 的 failed 名单。
2. 每文件跑 `qa/regress_chunker.py --ext .java` 几何真值两档
   （240 与 20）：块体与源行逐行对齐、body_start 锚点核对。
3. 符号表对照：脚本内**独立于 java_symbols 实现**的声明名抽取
   （类型/方法/构造器/字段/枚举常量，只走声明节点），与
   `collect_java_symbols` 的结果求差集。探针非空验证：
   StringUtils 独立抽出 167 个声明名、Service 22 个、Owner 16 个，
   均非空集对照。

## 结果：失败样本清单（按四类）

| 分类 | 数量 | 样本 |
|---|---|---|
| 解析失败 | 0 | 无 |
| 分块不合理 | 0 | 无 |
| body_start 偏移（几何不符） | 0 | 无 |
| 符号表漏收 | 0 | 无 |

15 个文件、37,555 行、默认 167 块 / `--max-lines 20` 共 1,190 块，
四类失败全零。

## 一条观察（不是失败，是既定语义）

interface 与 enum 按「整段成块」语义不拆：guava 的 Service.java
（295 行 interface）在 `--max-lines 20` 下仍是 1 块，RemovalCause.java
（94 行 enum）同理。这与 chunk_java 的设计取舍一致（同 Rust 合成头
一脉），在此明记，免得日后被当成新发现：**大 interface 文件的块会
显著超过 max_lines，这是预期行为，不是分块不合理。**

## 能不能对外说

可以这样说：**「Java 分块与行号回映已在三个公开项目、15 个真实文件、
约 3.76 万行代码上通过几何真值与符号表回归。」**
不许省掉「公开项目」四字说成客户分布已验；客户项目分布仍未验。
