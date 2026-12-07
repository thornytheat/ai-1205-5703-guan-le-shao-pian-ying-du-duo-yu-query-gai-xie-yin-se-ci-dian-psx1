# 架构与核心设计 · musical_reed_query — 管乐哨片硬度多语查询改写与音色词典生效引擎

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：针对乐团乐手跨品牌哨片号数多语查询（FR/DE/EN/ZH、全角、Unicode 分数与组合重音），完成字符偏移保真的词法对齐、分段线性刚度曲线与笛头风口物理归一化、Tarjan SCC 消环与带刚度带掩码的束搜索改写、UTC 半开区间停产旧批次阻断、数值稳定 LogSumExp + 温度缩放校准与自由能 OOD 拒识，以及基于 SQLite WAL 乐观锁发版与跨模块 `(edition_id, config_hash)` 缓存失效联动。
- **业务场景**：乐器电商检索架构师、管乐备品库风口匹配工程师验证多语哨片查询改写、停产召回批次拦截与词典热切换一致性。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `多语号数词法对齐器` | 切分 FR/DE/EN/ZH 哨片品牌切口号数并保真 UTF-8 字符区间 | `src/musical_reed_query/reed_strength_lexer/strength_tokenizer.py` `src/musical_reed_query/reed_strength_lexer/contracts.py` `src/musical_reed_query/reed_strength_lexer/service.py` | `tests/test_reed_strength_lexer.py` |
| `芦苇切口与风口归一化器` | 将跨品牌号数映射为连续刚度指数及笛头风口兼容窗口 | `src/musical_reed_query/cane_cut_normalizer/profile_mapper.py` `src/musical_reed_query/cane_cut_normalizer/contracts.py` `src/musical_reed_query/cane_cut_normalizer/service.py` | `tests/test_cane_cut_normalizer.py` |
| `笛头同义改写图谱` | 执行 Tarjan 强连通环检测与长度归一化带约束束搜索改写 | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py` `src/musical_reed_query/mouthpiece_syngraph/contracts.py` `src/musical_reed_query/mouthpiece_syngraph/service.py` | `tests/test_mouthpiece_syngraph.py` |
| `停产旧批次阻断闸` | 按 UTC 半开区间裁决召回或停产批号并输出阻断单 | `src/musical_reed_query/discontinued_lot_gate/lot_recall_guard.py` `src/musical_reed_query/discontinued_lot_gate/contracts.py` `src/musical_reed_query/discontinued_lot_gate/service.py` | `tests/test_discontinued_lot_gate.py` |
| `音色对数几率校准与拒识` | 计算稳定 LogSumExp/Softmax、温度缩放 ECE 与能量 OOD 拒识 | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py` `src/musical_reed_query/timbre_logit_scorer/contracts.py` `src/musical_reed_query/timbre_logit_scorer/service.py` | `tests/test_timbre_logit_scorer.py` |
| `词典 WAL 发版与传播器` | 乐观锁提交/回滚词典版本并联动下游三模块缓存失效 | `src/musical_reed_query/reed_dict_publisher/lexicon_wal.py` `src/musical_reed_query/reed_dict_publisher/contracts.py` `src/musical_reed_query/reed_dict_publisher/service.py` | `tests/test_reed_dict_publisher.py` |
| `改写流水与完整性账本` | 写入 SHA-256 哈希链审计日志并支持防篡改校验与快照导出 | `src/musical_reed_query/reed_rewrite_ledger/audit_archive.py` `src/musical_reed_query/reed_rewrite_ledger/contracts.py` `src/musical_reed_query/reed_rewrite_ledger/service.py` | `tests/test_reed_rewrite_ledger.py` |
| `校准版次治理与批查回执` | 词典/校准双版本轴回执、在线微调系统裁决单独生效、审计中断恢复、批查版次钉扎与历史版次回放 | `src/musical_reed_query/calibration_governance/` `src/musical_reed_query/receipts.py` `src/musical_reed_query/query_chain.py` `src/musical_reed_query/versioned_runtime.py` `src/musical_reed_query/pipeline.py` | `tests/test_versioned_receipt_governance.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同义改写图出现多跳有向环或自指边 `A -> A`：Tarjan 强连通分量检测多节点环与自环并提取精确环路径返回 `ERR_SYNONYM_CYCLE` | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py:48` | `tests/test_mouthpiece_syngraph.py::TestMouthpieceSyngraph::test_tarjan_detects_multi_node_cycle` |
| INV-02 | 停产批次生效窗含 `+08:00`/`-05:00`/`Z` 混写与相邻切换边界：统一归一 UTC 并采用严格半开区间 `[valid_from, valid_until)` 与区间重叠冲突标记 | `src/musical_reed_query/discontinued_lot_gate/lot_recall_guard.py:58` | `tests/test_discontinued_lot_gate.py::TestDiscontinuedLotGate::test_half_open_utc_boundary_transitions_without_overlap` |
| INV-03 | 两位管理员并发提交或基于旧版本号覆盖新词典：SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version == current_version` 并以 `409` 拒绝陈旧提交 | `src/musical_reed_query/reed_dict_publisher/lexicon_wal.py:106` | `tests/test_reed_dict_publisher.py::TestReedDictPublisher::test_stale_expected_version_rejected_with_409` |
| INV-04 | 声学 Logits 出现 `±500` 或 `800` 极端大值：先减全局极大值 `max(logits)` 稳定计算 `logsumexp/softmax`，相对 `Decimal` 误差 `<1e-6` | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py:19` | `tests/test_timbre_logit_scorer.py::TestTimbreLogitScorer::test_anti_naive_extreme_logits_parity_with_decimal_oracle` |
| INV-05 | 未校准过自信 Logits 与铜管乐器 OOD 查询混入：黄金分割优化温度缩放降低 ECE，并按自由能 $E(x;T)$ 与特征距离联合拒识 | `src/musical_reed_query/timbre_logit_scorer/acoustic_calibrator.py:114` | `tests/test_timbre_logit_scorer.py::TestTimbreLogitScorer::test_ood_energy_rejection_on_low_coverage_and_anomalous_vector` |
| INV-06 | 法德中英混排含全角数字、Unicode 分数 `3½`、组合音标与 Emoji：逐字符簇建立对齐表映射至原始字符切片及 UTF-8 字节区间 | `src/musical_reed_query/reed_strength_lexer/strength_tokenizer.py:111` | `tests/test_reed_strength_lexer.py::TestReedStrengthLexer::test_anti_naive_nfkc_combining_marks_and_fullwidth` |
| INV-07 | 束搜索偏向极短路径、出现重复节点循环或把软号改写成硬号：Wu 长度归一化 + `no_repeat_ngram` 阻断 + 乐器/切口/刚度漂移转移掩码 | `src/musical_reed_query/mouthpiece_syngraph/compat_graph.py:134` | `tests/test_mouthpiece_syngraph.py::TestMouthpieceSyngraph::test_beam_blocks_soft_to_hard_and_cut_mismatch` |
| INV-08 | 发布新词典或回滚后下游仍命中旧配置下的缓存结果：缓存键绑定 `(edition_id, config_hash)`，发版/回滚触发三模块 `invalidate_edition` | `src/musical_reed_query/reed_dict_publisher/service.py:176` | `tests/test_pipeline_e2e.py::TestPipelineEndToEnd::test_cross_module_config_propagation_invariant` |
