# 版本双轴、批查回执与审计恢复设计（`musical_reed_query`）

本文档对应哨片批查回执的七条复查/一致性要求，说明**词典版次**与**校准版次**两条独立版本轴、系统裁决规则、崩溃恢复、批内钉扎与历史回放的实现位置和验收测试。

## 1. 两条版本轴与回执结构

一次查询结果依据的版本由两个相互独立的轴唯一确定：

| 轴 | 标识 | 存储 | 内容 |
| --- | --- | --- | --- |
| 词典版次 Dictionary edition | `edition_id` + `version_num` + `config_hash` | `reed_editions.sqlite :: lexicon_editions`（全量 payload 快照） | 词法/目录/改写边、停产批号规则、发版时捆绑的校准参数（`policy.temperature` 等） |
| 校准版次 Calibration version | `calibration_id` + `calibration_hash` + `source` | `reed_calibration.sqlite :: calibration_versions` | 温度/OOD 阈值、证据指标、裁决模式与原因；`BUNDLED` 为按词典版次确定性派生的虚拟记录，`ONLINE_FINETUNE` 为持久化在线微调 |

每条 `run_query` 结果与每个批查回执都包含：

```json
{
  "version_basis": {
    "dictionary_edition_id": "reed-lexicon-2026.01",
    "dictionary_version_num": 1,
    "dictionary_config_hash": "<sha256>",
    "calibration_id": "reed-cal-2026.01-bundled-v001",
    "calibration_hash": "<sha256>",
    "calibration_source": "BUNDLED",
    "temperature": 1.35,
    "pin_scope": "SINGLE_QUERY"
  },
  "receipt": { "receipt_id": "RCP-...", "dictionary": {...}, "calibration": {...}, ... }
}
```

同一组字段同时写入哈希链账本的 `QUERY_REWRITE` payload（`calibration_id/calibration_hash/calibration_source/batch_id/receipt_id/evaluated_at_utc`），因此后来复查时无需依赖进程内存即可定位当时依据的版本。

代码位置：`receipts.py`（`VersionBasis`、`build_query_receipt`）、`query_chain.py`（统一执行链与账本绑定）、`calibration_governance/contracts.py`。

## 2. 校准的两种生效方式与系统裁决

- **随词典发版（`BUNDLED`）**：每次 `deploy_edition` / `rollback_edition` 后，流水线把打分器校准轴重置为该词典版次 payload 中 `policy` 派生的捆绑校准（`CalibrationGovernanceService.reset_to_bundled`）。旧词典的全部 payload（含批号规则与校准参数）永久保留，旧单可按版次复查。
- **在线微调（`ONLINE_FINETUNE`）**：`ReedQueryPipeline.submit_online_calibration` 接受显式温度或验证集 `logits_batch/labels`（复用 `fit_temperature_scaling` 拟合温度并计算 ECE/NLL），交由 `CalibrationGovernor.adjudicate` 按 `configs/reed_policy.json :: calibration_governance` 闸门裁决：

| 裁决模式 | 含义 | 触发条件（原因码） |
| --- | --- | --- |
| `INDEPENDENT_ACTIVATION` | 校准**单独生效**，立即绑定打分器并写 `CALIBRATION_ACTIVATION` 审计 | 治理开关开启；提案基线与当前词典 `(edition_id, config_hash)` 完全一致；温度在 `[0.2, 6.0]` 且与捆绑温度漂移 ≤ 0.9；样本数 ≥ 1；ECE 不回退超过 0.02 且改善 ≥ `min_ece_improvement`（提供指标时） |
| `BUNDLED_RELEASE` | 提案留存为 `STAGED`，只能随下次词典发版生效 | 开关关闭（`CAL_GOVERNANCE_INDEPENDENT_DISABLED`）或验证样本不足（`CAL_INSUFFICIENT_VALIDATION_SAMPLES`） |
| `REJECTED` | 不安全/不兼容，不产生任何效果 | `CAL_BASE_EDITION_MISMATCH`、`CAL_TEMPERATURE_OUT_OF_BOUNDS`、`CAL_TEMPERATURE_DRIFT_EXCEEDED`、`CAL_ECE_GATE_FAILED`、`CAL_NLL_GATE_FAILED` |

裁决全过程（闸门取值 + 原因码）写入 `CALIBRATION_ADJUDICATION` 哈希链条目；被批准的校准在 `calibration_versions` 中置 `ACTIVE` 并移动单例指针。进程重启时 `restore_on_startup` 读取该指针：若在线校准仍与当前词典版次兼容则重新应用（评分逐位复现），否则自动退役并回落到捆绑校准。旧回执引用的校准版次永不被改写。

测试：`tests/test_versioned_receipt_governance.py :: TestOnlineCalibrationAdjudication`。

## 3. 词典切版生效但审计写入中断的恢复

发版路径采用**事务性发件箱 + 对账兜底**两层保证：

1. `SqliteLexiconWalStore.commit_new_edition` / `rollback_to_version` 在与 `lexicon_editions`、`active_pointer` **同一个 `BEGIN IMMEDIATE` 事务**内写入 `audit_intents`（键为 `TRANSITION:DEPLOY:v<n>:<edition>` 或 `TRANSITION:ROLLBACK:v<cur>->v<target>`）。
2. 发版服务完成下游缓存传播后，把含失效计数的最终 `EditionTransitionEvent` 载荷挂到 intent，并 `_flush_audit_intents` 投递到哈希链账本；账本追加支持 `idempotency_key` 唯一约束与“已存在则原样返回”，因此“账本已写但标记 SENT 前崩溃”的重投不会产生重复链环。
3. `ReedDictPublisherService.recover_audit_writes()`（流水线构造时默认自动执行，也可经 CLI `recover-audit` / `POST /api/v1/reeds/audit/recover` 调用）：
   - 逐条重投所有 `PENDING` intent（单条失败隔离并记录 `flush_errors`，intent 保持 PENDING）；
   - `_reconcile_missing_transitions` 扫描全部 `lexicon_editions`（v1 引导种子除外），凡账本中缺少对应 `(edition_id, version_num)` 切换事件的，追加一条 `recovered=true`、`recovery_reason=edition_switch_committed_but_audit_write_interrupted` 的 `EDITION_TRANSITION`（幂等键 `RECONCILE:DEPLOY:v<n>:<edition>`）。
4. 所有修复条目仍走同一 SHA-256 哈希链，`verify_integrity()` 保持 valid；恢复可重复执行且不产生重复条目。

测试：`TestAuditInterruptionRecovery`（注入账本写入异常后用全新流水线重启恢复；无 intent 的孤儿版次对账修复；幂等性）。

## 4. 批查期间并发发版的版次钉扎

`run_batch_inspection` 在首批查询之前：

1. 读取一次当前 active 词典记录与当前生效校准，生成不可变 `VersionBasis`（`pin_scope="BATCH_PINNED"`）；
2. 用 `build_runtime_from_edition` 从该版次的**全量 payload** 构建隔离的 `QueryRuntime`（独立的图谱服务、批号闸、打分器与 SKU 索引），校准参数直接取自钉扎的 `VersionBasis`；
3. 批内所有查询经 `execute_query_chain` 使用该隔离运行时与同一 basis；共享的只有只追加的账本（SQLite `IMMEDIATE` 串行化）。

因此批中任意时刻（同进程钩子、其他线程或其他进程）发生 `deploy_edition`/`rollback_edition`，只会替换**线上共享服务**与 active 指针，不会触及本批的隔离快照。批回执 `consistency` 给出五个全等断言与 `mixed_versions_detected`；每条 item 与每条结果都重复携带钉扎版本。`progress_hook(index, item, result)` 可在确定性位置注入并发发版用于测试。

测试：`TestBatchEditionPinning::test_batch_keeps_single_pinned_edition_when_release_hits_mid_run`（第 1 条后发 v2，批内 4 条全部仍为 v1，线上已为 v2）。

## 5. 按历史版次复查旧询单

`replay_historical_query` 支持三种定位方式：`query_id`（从账本 `QUERY_REWRITE` 条目取回当时的 `edition_id`、批号、SKU 与 `evaluated_at_utc`）、显式 `edition_id`、`version_num`。随后：

- 从 `lexicon_editions` 取出该历史版次的全量 payload，用其中的 `lots` 重建**独立** `DiscontinuedLotGateService`（不影响线上闸）；
- 以记录的（或显式传入的）UTC 时刻执行严格半开区间裁决；
- 返回 `replayed_lot_decision`、`original_lot_blocked/original_disposition`、`block_conclusion_reproduced` 与 `conclusion=HISTORICAL_BLOCK_CONCLUSION_REPRODUCED`；
- 历史捆绑校准同样由该版次 policy 确定性重建，回执双轴完整。

即使新版次删除/修改了召回规则（线上旧批号已放行），历史版次仍给出当时的 `BLOCKED_RECALL` / `DISCONTINUED_NO_REWRITE` 结论；`2025-12-31T23:59:59Z` 这类半开边界也按当时规则复现。

测试：`TestHistoricalReplay`（规则变更后复查、边界切换、未知记录/版次错误码）。

## 6. 持久化文件与接口一览

| 文件（均在 `REED_STATE_DIR`） | 内容 |
| --- | --- |
| `reed_editions.sqlite` | `lexicon_editions`、`active_pointer`、`audit_intents` |
| `reed_ledger.sqlite` | 哈希链 `ledger_entries`（含 `idempotency_key` 与新 kind） |
| `reed_calibration.sqlite` | `calibration_versions`、`active_calibration_pointer` |

新增 HTTP 路由：`GET /api/v1/reeds/calibration/active`、`POST /api/v1/reeds/calibration/finetune`、`POST /api/v1/reeds/batch-inspect`、`POST /api/v1/reeds/audit/recover`、`POST /api/v1/reeds/replay`；新增 CLI：`batch`、`calibrate`、`recover-audit`、`replay`。

## 7. 不变量

- **回执双轴不变量**：任一查询/批查回执中的 `(dictionary_edition_id, dictionary_version_num, dictionary_config_hash)` 与 `(calibration_id, calibration_hash)` 与其账本 `QUERY_REWRITE` payload 完全一致。
- **批钉扎不变量**：同一 `batch_id` 的全部结果 `version_basis` 五元组相同，且等于开批时捕获的 basis。
- **裁决生效不变量**：只有 `INDEPENDENT_ACTIVATION` 的在线校准会被应用到打分器；`BUNDLED_RELEASE`/`REJECTED` 不改变当前生效 basis。
- **恢复链不变量**：任意恢复后 `ledger.verify_integrity().valid is True`，且每个已提交词典切版都能在账本中按 `(edition_id, version_num)` 查到至少一条 `EDITION_TRANSITION`。
- **历史复现不变量**：对任一已记录询单，按其账本绑定的词典版次重放批号闸，`blocked` 与原始 `lot_blocked` 一致。
