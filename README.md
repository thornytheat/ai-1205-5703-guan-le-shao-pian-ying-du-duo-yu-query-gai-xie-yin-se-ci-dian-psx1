# 本地运行

当前执行环境不提供 Docker，且镜像已预置常用 Python 依赖。直接执行一次环境准备即可（无需自行探测系统 Python 或重复装包）：

```sh
bash scripts/solo-dev.sh
```

之后的 Python 命令统一使用仓库内的虚拟环境：

```sh
.venv/bin/python -m pytest -q
```

也可以不建虚拟环境，直接用系统 Python（仅标准库 + 可选 pytest）：

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m pytest -q   # pytest.ini 已配置 pythonpath=src
```

启动服务时沿用 README 里的业务入口，把 `docker compose exec -T app` 去掉；不要先尝试 Docker。

# musical_reed_query — 管乐哨片硬度多语查询改写与音色词典生效引擎

针对乐团乐手跨品牌哨片号数多语查询与切口兼容词典的纯标准库后端引擎（Python 3.11 零第三方运行时依赖），输出**跨厂牌硬度映射改写图**与**停产旧批次阻断单**，并为每一张批查回执固化**词典版次 + 校准版次**双版本轴，支持在线微调的系统裁决单独生效、审计中断恢复、批查版次钉扎与历史版次复查。

## 核心能力与独立子包

源码位于 `src/musical_reed_query/`，按严格无环依赖划分 8 个物理隔离领域子包：

1. `reed_strength_lexer`：FR/DE/EN/ZH 多语哨片词法分析，支持组合音标、全角数字、Unicode 分数（`3½`）与 Emoji 混排下的精确原文字符 `[char_start, char_end)` 及 UTF-8 字节偏移对齐。
2. `cane_cut_normalizer`：Vandoren Traditional/V12/V21/JAVA、D'Addario Reserve、Rico Royal、Gonzalez FOF/GD 等切口分段线性刚度标定，结合笛头风口间隙（mm）与 Facing 长度计算兼容窗口。
3. `mouthpiece_syngraph`：基于 Tarjan 强连通分量检测同义改写图有向环与自环；基于 Wu 长度归一化、`no_repeat_ngram` 与刚度带/切口风格掩码的束搜索生成跨品牌改写路径。
4. `discontinued_lot_gate`：UTC 统一归一化与严格半开区间 `[valid_from, valid_until)` 停产召回批次闸，自动识别重叠有效窗并生成停产旧批次阻断单。
5. `timbre_logit_scorer`：极端大值稳定的 `logsumexp/softmax`（对比高精度 `Decimal` 基线）、黄金分割优化温度缩放校准（降低 ECE）以及自由能 OOD 拒识；打分结果携带当前校准版次标识，缓存键绑定 `(edition_id, config_hash, calibration_id, calibration_hash)`。
6. `reed_dict_publisher`：SQLite WAL 乐观锁（`expected_version` CAS）词典发版与原子回滚，并在切换时自动向 `mouthpiece_syngraph`、`discontinued_lot_gate`、`timbre_logit_scorer` 传播 `(edition_id, config_hash)` 失效陈旧缓存；词典切版与 `audit_intents` 发件箱在同一事务提交，审计写入中断后可恢复补投/对账修复。
7. `reed_rewrite_ledger`：SHA-256 哈希链 SQLite WAL 审计账本，记录查询改写单、版本变更事件、校准裁决/激活、批查回执与对账修复事件，支持全链完整性校验、幂等重投与原子 JSON 快照导出。
8. `calibration_governance`：独立**校准版次轴**治理。校准要么随词典发版捆绑（`BUNDLED`，校准版次由词典版次确定性派生），要么来自持久化的在线微调（`ONLINE_FINETUNE`）；`CalibrationGovernor` 按兼容版次、温度边界/漂移、验证样本量、ECE/NLL 证据等闸门由系统裁决 `INDEPENDENT_ACTIVATION`（单独生效）/ `BUNDLED_RELEASE`（只能随下次词典发版）/ `REJECTED`；在线校准落盘 SQLite，重启后仍按兼容性恢复。

`pipeline.py` 在上层提供版本化回执与一致性编排：

- 每条查询结果与每张批查回执都带 `version_basis` / `receipt`，写清 `dictionary_edition_id + dictionary_version_num + dictionary_config_hash` 与 `calibration_id + calibration_hash + calibration_source`；
- `run_batch_inspection(...)`：开批时一次性钉扎词典+校准基线并构建隔离运行时，批中并发发版不会让同一批结果混用两个词典版次，回执含 `consistency` 一致性块；
- `submit_online_calibration(...)`：提交在线微调（可直接给温度，或给验证 `logits_batch/labels` 自动拟合温度并计算 ECE/NLL 证据）并返回系统裁决；
- `recover_audit_writes()` / CLI `recover-audit` / `POST /api/v1/reeds/audit/recover`：恢复中断的审计写入并对账缺失的切版事件；
- `replay_historical_query(...)` / CLI `replay` / `POST /api/v1/reeds/replay`：按历史词典版次重建当时的批号规则，复查旧询单并比对阻断结论。

机制与验收场景见 [docs/VERSIONING_RECEIPTS.md](docs/VERSIONING_RECEIPTS.md)，契约与公式见 [docs/SPEC.md](docs/SPEC.md)，架构不变量见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。

## 目录结构

- `configs/reed_policy.json`：默认束搜索、刚度漂移容限、校准温度、OOD 能量阈值与 `calibration_governance` 裁决闸门配置。
- `sample_data/`：包含多品牌哨片目录与改写边（`reed_catalog_v2.json`）、含多时区与边界切换的停产批号规则（`discontinued_lots.json`）及多语测试查询集（`multilingual_queries.json`）。
- `tests/`：9 个独立单元测试与端到端集成测试文件（64 条 `unittest`/pytest 用例，含 `test_versioned_receipt_governance.py` 的 16 条版本回执治理验收用例）。

## 快速运行（CLI / HTTP API / Docker）

### 1. 运行测试套件

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
# 或：python3 -m pytest -q
```

### 2. CLI 子命令验收

```bash
# 运行多语样本批量改写、停产批次拦截与账本校验
PYTHONPATH=src python3 -m musical_reed_query.cli demo

# 运行退化边界与全部 8 项陷阱自检诊断
PYTHONPATH=src python3 -m musical_reed_query.cli degraded

# 单条多语查询（结果含 receipt.version_basis 双版本轴）
PYTHONPATH=src python3 -m musical_reed_query.cli query "Anche Vandoren V12 force 3½ clarinette Sib 🎶" --tip-mm 1.12

# 版本钉扎批查：输出批查回执（含 consistency 与每条 receipt），可导出 JSON
PYTHONPATH=src python3 -m musical_reed_query.cli batch --batch-id BATCH-DEMO --export-receipt /tmp/batch_receipt.json

# 提交在线微调（带验证集自动拟合温度）；系统裁决是否允许校准单独生效
PYTHONPATH=src python3 -m musical_reed_query.cli calibrate --logits-file fit.json --notes online-ft

# 审计中断恢复 / 按历史版次复查旧询单
PYTHONPATH=src python3 -m musical_reed_query.cli recover-audit
PYTHONPATH=src python3 -m musical_reed_query.cli replay --query-id Q-HIST-BLOCK
PYTHONPATH=src python3 -m musical_reed_query.cli replay --edition-id reed-lexicon-2026.01 \
  --lot LOT-VR-2021Q4 --sku VAN-TRAD-BBC-3.5 --at 2026-06-01T00:00:00Z
```

### 3. 启动 HTTP API 服务（默认端口 8000，Compose 映射宿主机 18603）

```bash
PYTHONPATH=src python3 -m musical_reed_query.server --host 127.0.0.1 --port 18603
# 或通过 Docker Compose 启动：
docker compose up --build -d
curl -s http://127.0.0.1:18603/healthz
curl -s http://127.0.0.1:18603/routes
```

版本化相关 HTTP 接口：

```bash
curl -s http://127.0.0.1:18603/api/v1/reeds/calibration/active
curl -s -X POST http://127.0.0.1:18603/api/v1/reeds/calibration/finetune \
  -H 'Content-Type: application/json' \
  -d '{"temperature":1.7,"sample_count":12}'
curl -s -X POST http://127.0.0.1:18603/api/v1/reeds/batch-inspect \
  -H 'Content-Type: application/json' \
  -d '{"queries":[{"query_id":"Q1","raw_text":"Vandoren V12 3.5 Bb clarinet"}]}'
curl -s -X POST http://127.0.0.1:18603/api/v1/reeds/audit/recover
curl -s -X POST http://127.0.0.1:18603/api/v1/reeds/replay \
  -H 'Content-Type: application/json' \
  -d '{"edition_id":"reed-lexicon-2026.01","lot_code":"LOT-VR-2021Q4","evaluated_at":"2026-06-01T00:00:00Z"}'
```

### 只读挂载兼容

持久化状态（SQLite WAL 账本、词典版本库、校准版本库与批查/审计状态）默认写入 `REED_STATE_DIR`（未设置时自动回退到系统临时目录 `/tmp/musical_reed_query_state`），代码与配置目录在只读挂载（`/work:ro`）下亦可正常执行全部查询、发版测试与单测。
