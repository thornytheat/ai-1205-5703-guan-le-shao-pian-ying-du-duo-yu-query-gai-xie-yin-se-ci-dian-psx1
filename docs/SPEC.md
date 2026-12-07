# 契约与数学规格说明（`musical_reed_query`）

## 1. 模块输入输出数据结构契约

| 子包 | 输入契约 | 输出契约 | 关键约束与退化码 |
|---|---|---|---|
| `reed_strength_lexer` | `raw_text: str`（支持 UTF-8 中法德英混排、组合变音符号、全角字符、Unicode 分数与 Emoji） | `LexedQuery`（含 `spans: tuple[LexedSpan, ...]`、`flags: tuple[LexicalAnomalyFlag, ...]`） | 每个 Span 同时给出 `[char_start, char_end)` 与 `[utf8_byte_start, utf8_byte_end)`；空输入返回 `EMPTY_INPUT` |
| `cane_cut_normalizer` | `(brand, cut, instrument, strength_value, mouthpiece_tip_mm, mouthpiece_facing)` | `NormalizedCaneProfile`（含 `stiffness_index`、`stiffness_band`、`compatible_tip_min/max_mm`、`mouthpiece_fit_score`） | 缺失字段或未知切口返回显式 `DEFAULT_*` / `UNKNOWN_BRAND_CUT` / `STRENGTH_CLAMPED` / `TIP_OPENING_*` 诊断码 |
| `mouthpiece_syngraph` | `(brand, cut, instrument, stiffness_index, mouthpiece_tip_mm)` + 图边集 `RewriteEdge` | `RewriteGraphResult`（含 `RewriteCandidate` 列表、`CycleDiagnostic`、`pruned_mismatch_count`） | 环图返回 `CYCLE_REJECTED` 与 `ERR_SYNONYM_CYCLE`；有效跨牌改写受 `max_stiffness_step`、`max_total_stiffness_drift` 与 `cut_style` 转移掩码约束 |
| `discontinued_lot_gate` | `(lot_code, sku_id, evaluated_at)` | `LotBlockDecision`（停产旧批次阻断单：`blocked`、`disposition`、`matched_window`、`overlap_detected`） | 所有时刻归一化为 UTC，严格执行半开区间 `[valid_from, valid_until)`，区间重叠标注 `OVERLAP_CONFLICT` |
| `timbre_logit_scorer` | `(target_timbre, target_stiffness, candidates, lexical_coverage)` | `TimbreScoreResult`（`calibrated_prob`、`free_energy`、`is_ood`、`ood_reason`） | 空候选返回 `EMPTY_CANDIDATES`，自由能或距离越界返回 `OOD_REJECTED` |
| `reed_dict_publisher` | `(edition_id, payload, expected_version)` 或 `rollback_edition(expected_version)` | `EditionDeployOutcome`（含 `invalidated_caches` 计数） | 版本号不匹配抛出 `ERR_STALE_VERSION_CONFLICT`（HTTP 409），含环词典抛出 `ERR_SYNONYM_CYCLE`（HTTP 422）；切版与 `audit_intents` 发件箱同事务提交 |
| `reed_rewrite_ledger` | `RewriteLedgerRecord` / `EditionTransitionEvent` / 治理与批查事件 | `LedgerVerificationReport` 与审计序列 | 每条记录绑定 `prev_hash` 与 `entry_hash`（SHA-256），支持全链篡改检测、`idempotency_key` 幂等重投与原子 JSON 快照导出 |
| `calibration_governance` | 在线微调提案（温度或 `logits_batch/labels` + 证据）+ 当前 `LexiconEditionRecord` + `GovernanceConfig` | `CalibrationAdjudication`（`INDEPENDENT_ACTIVATION` / `BUNDLED_RELEASE` / `REJECTED`）与持久化 `CalibrationVersion` | 基线版次不匹配 `CAL_BASE_EDITION_MISMATCH`、温度越界/漂移 `CAL_TEMPERATURE_OUT_OF_BOUNDS`/`CAL_TEMPERATURE_DRIFT_EXCEEDED`、ECE/NLL 证据不达标 `CAL_ECE_GATE_FAILED`/`CAL_NLL_GATE_FAILED`、开关关闭或样本不足转 `BUNDLED_RELEASE` |
| `pipeline` 回执与批查 | `run_query(...)` / `run_batch_inspection(queries, batch_id, progress_hook)` / `submit_online_calibration(...)` / `recover_audit_writes()` / `replay_historical_query(...)` | 每条结果含 `version_basis` 与 `receipt`（词典+校准双版次）；批回执含 `consistency`；回放报告含 `block_conclusion_reproduced` | 批内全部结果钉扎同一 `(edition, calibration)` 五元组；恢复后哈希链有效且切版可查；历史版次回放复现当时阻断结论；未知 `query_id/edition_id` 抛 `ERR_QUERY_RECORD_NOT_FOUND`/`ERR_HISTORICAL_EDITION_NOT_FOUND`（HTTP 404） |

## 2. 核心数学公式与数值容限

1. **分段线性刚度映射与风口匹配**：
   - 品牌号数 $s$ 按各型号锚点 $\{(s_k, \kappa_k)\}$ 分段线性插值得到标准刚度指数 $\kappa \in [1.0, 5.2]$。
   - 兼容风口中心 $w_{\text{center}}$ 随 $\kappa$ 线性收窄，风口适配度定义为高斯核：
     $$\text{fit\_score}(w) = \exp\left(-\frac{(w - w_{\text{center}})^2}{2 (1.45 \cdot \Delta w)^2}\right)$$
2. **长度归一化束搜索评分**：
   - 对路径长度 $L$ 的累计对数分 $S_{\text{raw}}$ 应用 Wu 长度惩罚：
     $$S_{\text{norm}} = \frac{S_{\text{raw}}}{\left(\frac{5 + L}{6}\right)^\alpha}, \quad \alpha = 0.65$$
   - 仅当 $|\kappa_{\text{next}} - \kappa_{\text{prev}}| \le \Delta_{\text{step}}$、$|\kappa_{\text{next}} - \kappa_{\text{anchor}}| \le \Delta_{\text{drift}}$ 且乐器及 `cut_style` 转移合法时允许扩展。
3. **稳定 LogSumExp 与温度缩放 / 能量 OOD**：
   - 对任意实数向量 $z = (z_1, \dots, z_K)$，令 $m = \max_i z_i$：
     $$\text{LSE}(z) = m + \ln \sum_{i=1}^K \exp(z_i - m)$$
   - 相对 `Decimal(prec=60)` 参考实现误差上界：`atol < 1e-6`。
   - 自由能与预期校准误差（ECE）：
     $$E(z; T) = -T \cdot \text{LSE}(z / T), \qquad \text{ECE} = \sum_{b=1}^{B} \frac{|B_b|}{N} \left|\text{acc}(B_b) - \text{conf}(B_b)\right|$$
   - 当 $E(z; T) > \tau_{\text{OOD}}$ 或特征欧氏距离超过阈值或木管词法覆盖度 $< 0.25$ 时触发 `OOD_REJECTED`。

## 3. 退化样本与异常原因码

| 原因码 / 状态 | 触发条件 | 处理语义 |
|---|---|---|
| `ERR_SYNONYM_CYCLE` | 同义改写图存在多跳环或自环 | Tarjan SCC 阻断图加载与发版，返回 HTTP 422 与环路径 |
| `ERR_STALE_VERSION_CONFLICT` | 发版或回滚传入过期 `expected_version` | SQLite WAL 事务回滚，拒绝陈旧提交，返回 HTTP 409 |
| `BLOCKED_RECALL` / `DISCONTINUED_NO_REWRITE` | 批号处于 UTC 半开召回/停产窗口 | 生成停产旧批次阻断单并剔除不合规候选 |
| `OVERLAP_CONFLICT` | 同批号同 SKU 存在重叠有效时间窗 | 保留高优先级规则并在诊断信息中显式标记冲突 |
| `OOD_REJECTED` | 自由能超阈或非木管乐器查询 | 阻断高置信误放行，返回空推荐列表与拒识理由 |
| `CAL_BASE_EDITION_MISMATCH` / `CAL_TEMPERATURE_*` / `CAL_ECE_GATE_FAILED` | 在线微调提案的词典基线与当前 active 版次（id+config_hash）不一致，或温度越界/相对捆绑温度漂移超限，或 ECE/NLL 证据不达标 | 系统裁决 `REJECTED`，校准不生效，回执继续使用原 `BUNDLED`/现行校准版次 |
| `CAL_GOVERNANCE_INDEPENDENT_DISABLED` / `CAL_INSUFFICIENT_VALIDATION_SAMPLES` | 治理开关关闭或验证样本数低于 `min_validation_samples` | 提案留存 `STAGED`，裁决 `BUNDLED_RELEASE`，只能随下次词典发版生效 |
| `ERR_QUERY_RECORD_NOT_FOUND` / `ERR_HISTORICAL_EDITION_NOT_FOUND` | 历史复查的 `query_id` 不在账本，或其绑定的词典版次未持久化 | 返回 HTTP 404 与可定位 details，不静默回退到当前版次 |
| `AUDIT_WRITE_INTERRUPTED`（`recovered=true`） | 词典切版已提交但 `EDITION_TRANSITION` 审计写入中断 | 恢复时经 `audit_intents` 重投或对账追加修复条目，仍接入同一哈希链，恢复后可按版次查到该变更 |
