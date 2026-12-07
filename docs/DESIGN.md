# 系统设计文档 · 管乐哨片硬度多语查询改写与音色词典生效（`musical_reed_query`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：针对乐团乐手跨品牌哨片号数多语查询（FR/DE/EN/ZH、全角、Unicode 分数与组合重音），完成字符偏移保真的词法对齐、分段线性刚度曲线与笛头风口物理归一化、Tarjan SCC 消环与带刚度带掩码的束搜索改写、UTC 半开区间停产旧批次阻断、数值稳定 LogSumExp + 温度缩放校准与自由能 OOD 拒识，以及基于 SQLite WAL 乐观锁发版与跨模块 `(edition_id, config_hash)` 缓存失效联动。
- 使用者与场景：乐器电商检索架构师、管乐备品库风口匹配工程师验证多语哨片查询改写、停产召回批次拦截与词典热切换一致性。
- **业务对象与输出**：对象：乐团乐手跨品牌哨片号数多语查询与切口兼容词典；结果：跨厂牌硬度映射改写图与停产旧批次阻断单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 多语号数词法对齐器 | 切分 FR/DE/EN/ZH 哨片品牌切口号数并保真 UTF-8 字符区间 | `POST /api/v1/reeds/lex` | `src/musical_reed_query/reed_strength_lexer/strength_tokenizer.py` `src/musical_reed_query/reed_strength_lexer/contracts.py` `src/musical_reed_query/reed_strength_lexer/service.py` | `tests/test_reed_strength_lexer.py` |
| 芦苇切口与风口归一化器 | 将跨品牌号数映射为连续刚度指数及笛头风口兼容窗口 | `POST /api/v1/reeds/normalize` | `src/musical_reed_query/cane_cut_normalizer/profile_mapper.py` `src/musical_reed_query/cane_cut_normalizer/contracts.py` `src/musical_reed_query/cane_cut_normalizer/service.py` | `tests/test_cane_cut_normalizer.py` |
| 笛头同义改写图谱 | 执行 Tarjan 强连通环检测与长度归一化带约束束搜索改写 | `POST /api/v1/reeds/rewrite` | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py` `src/musical_reed_query/mouthpiece_syngraph/contracts.py` `src/musical_reed_query/mouthpiece_syngraph/service.py` | `tests/test_mouthpiece_syngraph.py` |
| 停产旧批次阻断闸 | 按 UTC 半开区间裁决召回或停产批号并输出阻断单 | `POST /api/v1/reeds/lot-check` | `src/musical_reed_query/discontinued_lot_gate/lot_recall_guard.py` `src/musical_reed_query/discontinued_lot_gate/contracts.py` `src/musical_reed_query/discontinued_lot_gate/service.py` | `tests/test_discontinued_lot_gate.py` |
| 音色对数几率校准与拒识 | 计算稳定 LogSumExp/Softmax、温度缩放 ECE 与能量 OOD 拒识 | `POST /api/v1/reeds/score-timbre` | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py` `src/musical_reed_query/timbre_logit_scorer/contracts.py` `src/musical_reed_query/timbre_logit_scorer/service.py` | `tests/test_timbre_logit_scorer.py` |
| 词典 WAL 发版与传播器 | 乐观锁提交/回滚词典版本并联动下游三模块缓存失效 | `POST /api/v1/reeds/dict/deploy` | `src/musical_reed_query/reed_dict_publisher/lexicon_wal.py` `src/musical_reed_query/reed_dict_publisher/contracts.py` `src/musical_reed_query/reed_dict_publisher/service.py` | `tests/test_reed_dict_publisher.py` |
| 改写流水与完整性账本 | 写入 SHA-256 哈希链审计日志并支持防篡改校验与快照导出 | `GET /api/v1/reeds/ledger` | `src/musical_reed_query/reed_rewrite_ledger/audit_archive.py` `src/musical_reed_query/reed_rewrite_ledger/contracts.py` `src/musical_reed_query/reed_rewrite_ledger/service.py` | `tests/test_reed_rewrite_ledger.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 同义图与依赖环路检测 | 同义改写图出现多跳有向环或自指边 `A -> A`；直觉处理易导致：递归或拓扑遍历无限循环爆栈 | Tarjan 强连通分量检测多节点环与自环并提取精确环路径返回 `ERR_SYNONYM_CYCLE` | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py:48` | `tests/test_mouthpiece_syngraph.py::TestMouthpieceSyngraph::test_tarjan_detects_multi_node_cycle` |
| 版本生效时间窗重叠控制 | 停产批次生效窗含 `+08:00`/`-05:00`/`Z` 混写与相邻切换边界；直觉处理易导致：字符串比较时区错位或双闭区间重复命中 | 统一归一 UTC 并采用严格半开区间 `[valid_from, valid_until)` 与区间重叠冲突标记 | `src/musical_reed_query/discontinued_lot_gate/lot_recall_guard.py:58` | `tests/test_discontinued_lot_gate.py::TestDiscontinuedLotGate::test_half_open_utc_boundary_transitions_without_overlap` |
| 并发更新乐观锁冲突拦截 | 两位管理员并发提交或基于旧版本号覆盖新词典；直觉处理易导致：后写无条件覆写丢弃最新线上词典 | SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version == current_version` 并以 `409` 拒绝陈旧提交 | `src/musical_reed_query/reed_dict_publisher/lexicon_wal.py:106` | `tests/test_reed_dict_publisher.py::TestReedDictPublisher::test_stale_expected_version_rejected_with_409` |
| 极端得分数值溢出稳定性 | 声学 Logits 出现 `±500` 或 `800` 极端大值；直觉处理易导致：直接 `math.exp(x)` 抛出 `OverflowError` 或 `0/0` 得 `NaN` | 先减全局极大值 `max(logits)` 稳定计算 `logsumexp/softmax`，相对 `Decimal` 误差 `<1e-6` | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py:19` | `tests/test_timbre_logit_scorer.py::TestTimbreLogitScorer::test_anti_naive_extreme_logits_parity_with_decimal_oracle` |
| 置信度校准与分布外拒识 | 未校准过自信 Logits 与铜管乐器 OOD 查询混入；直觉处理易导致：盲目取 Softmax argmax 给噪声高置信度 | 黄金分割优化温度缩放降低 ECE，并按自由能 $E(x;T)$ 与特征距离联合拒识 | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py:114` | `tests/test_timbre_logit_scorer.py::TestTimbreLogitScorer::test_ood_energy_rejection_on_low_coverage_and_anomalous_vector` |
| 多字节混排与偏移映射保真 | 法德中英混排含全角数字、Unicode 分数 `3½`、组合音标与 Emoji；直觉处理易导致：先做 NFKC 归一后切片导致原文字符 `[start, end)` 错位 | 逐字符簇建立对齐表映射至原始字符切片及 UTF-8 字节区间 | `src/musical_reed_query/reed_strength_lexer/strength_tokenizer.py:111` | `tests/test_reed_strength_lexer.py::TestReedStrengthLexer::test_anti_naive_nfkc_combining_marks_and_fullwidth` |
| 束搜索预算与合法序列约束 | 束搜索偏向极短路径、出现重复节点循环或把软号改写成硬号；直觉处理易导致：原始累加分导致退化，且忽略乐器与刚度带跨度 | Wu 长度归一化 + `no_repeat_ngram` 阻断 + 乐器/切口/刚度漂移转移掩码 | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py:134` | `tests/test_mouthpiece_syngraph.py::TestMouthpieceSyngraph::test_beam_blocks_soft_to_hard_and_cut_mismatch` |
| 版本与参数变更缓存自动失效 | 发布新词典或回滚后下游仍命中旧配置下的缓存结果；直觉处理易导致：上游参数已变而图谱、批次闸与打分器继续复用陈旧缓存 | 缓存键绑定 `(edition_id, config_hash)`，发版/回滚触发三模块 `invalidate_edition` | `src/musical_reed_query/reed_dict_publisher/service.py:176` | `tests/test_pipeline_e2e.py::TestPipelineEndToEnd::test_cross_module_config_propagation_invariant` |

## 4. 核心不变式与一致性约束

- 数值精度不变量：稳定 `logsumexp` 与 `precision=60` 的 `Decimal` 参考实现绝对误差 `< 1e-6`，`softmax` 概率和与 `1.0` 误差 `< 1e-9`。
- 字符切片不变量：词法器输出的每个 `LexedSpan` 必须满足 `raw_text[char_start:char_end] == raw_slice` 且 `raw_text.encode("utf-8")[utf8_byte_start:utf8_byte_end].decode("utf-8") == raw_slice`。
- 版本传播不变量：每次词典 `deploy_edition` 或 `rollback_edition` 均将最新 `(edition_id, config_hash)` 原子推进并清空下游三个模块的陈旧缓存，同时在 `reed_rewrite_ledger` 落盘一条哈希链可验的 `EDITION_TRANSITION` 记录。
- 账本防篡改不变量：任意篡改 SQLite 中任一审计记录的 `payload_json` 或 `prev_hash` 字段，`verify_integrity()` 均精确定位 `broken_seq_id`。

## 5. 运行边界与非目标范围

- 当前面向单簧管与中音/次中音萨克斯单簧哨片（Vandoren、D'Addario Reserve/Rico、Gonzalez 等），暂不覆盖双簧管/巴松管手工削制双簧哨片及哨片微米级扫描仪图像识别。
