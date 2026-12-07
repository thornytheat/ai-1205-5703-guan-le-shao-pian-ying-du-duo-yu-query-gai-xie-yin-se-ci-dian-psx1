> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# musical_reed_query — 管乐哨片硬度多语查询改写与音色词典生效引擎

针对乐团乐手跨品牌哨片号数多语查询与切口兼容词典的纯标准库后端引擎（Python 3.11 零第三方依赖），输出**跨厂牌硬度映射改写图**与**停产旧批次阻断单**。

## 核心能力与独立子包

源码位于 `src/musical_reed_query/`，按严格无环依赖划分为 7 个物理隔离领域子包：

1. `reed_strength_lexer`：FR/DE/EN/ZH 多语哨片词法分析，支持组合音标、全角数字、Unicode 分数（`3½`）与 Emoji 混排下的精确原文字符 `[char_start, char_end)` 及 UTF-8 字节偏移对齐。
2. `cane_cut_normalizer`：Vandoren Traditional/V12/V21/JAVA、D'Addario Reserve、Rico Royal、Gonzalez FOF/GD 等切口分段线性刚度标定，结合笛头风口间隙（mm）与 Facing 长度计算兼容窗口。
3. `mouthpiece_syngraph`：基于 Tarjan 强连通分量检测同义改写图有向环与自环；基于 Wu 长度归一化、`no_repeat_ngram` 与刚度带/切口风格掩码的束搜索生成跨品牌改写路径。
4. `discontinued_lot_gate`：UTC 统一归一化与严格半开区间 `[valid_from, valid_until)` 停产召回批次闸，自动识别重叠有效窗并生成停产旧批次阻断单。
5. `timbre_logit_scorer`：极端大值稳定的 `logsumexp/softmax`（对比高精度 `Decimal` 基线）、黄金分割优化温度缩放校准（降低 ECE）以及自由能 OOD 拒识。
6. `reed_dict_publisher`：SQLite WAL 乐观锁（`expected_version` CAS）词典发版与原子回滚，并在切换时自动向 `mouthpiece_syngraph`、`discontinued_lot_gate`、`timbre_logit_scorer` 传播 `(edition_id, config_hash)` 失效陈旧缓存。
7. `reed_rewrite_ledger`：SHA-256 哈希链 SQLite WAL 审计账本，记录查询改写单与版本变更事件，支持全链完整性校验与原子 JSON 快照导出。

## 目录结构

- `configs/reed_policy.json`：默认束搜索、刚度漂移容限、校准温度与 OOD 能量阈值配置。
- `sample_data/`：包含多品牌哨片目录与改写边（`reed_catalog_v2.json`）、含多时区与边界切换的停产批号规则（`discontinued_lots.json`）及多语测试查询集（`multilingual_queries.json`）。
- `tests/`：8 个独立单元测试与端到端集成测试文件（48 条 `unittest` 用例）。

## 快速运行（CLI / HTTP API / Docker）

### 1. 运行测试套件

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 2. CLI 子命令验收

```bash
# 运行多语样本批量改写、停产批次拦截与账本校验
PYTHONPATH=src python3 -m musical_reed_query.cli demo

# 运行退化边界与全部 8 项陷阱自检诊断
PYTHONPATH=src python3 -m musical_reed_query.cli degraded

# 单条多语查询
PYTHONPATH=src python3 -m musical_reed_query.cli query "Anche Vandoren V12 force 3½ clarinette Sib 🎶" --tip-mm 1.12
```

### 3. 启动 HTTP API 服务（默认端口 8000，Compose 映射宿主机 18603）

```bash
PYTHONPATH=src python3 -m musical_reed_query.server --host 127.0.0.1 --port 18603
# 或通过 Docker Compose 启动：
docker compose up --build -d
curl -s http://127.0.0.1:18603/healthz
curl -s http://127.0.0.1:18603/routes
```

### 只读挂载兼容

持久化状态（SQLite WAL 账本与词典版本库）默认写入 `REED_STATE_DIR`（未设置时自动回退到系统临时目录 `/tmp/musical_reed_query_state`），代码与配置目录在只读挂载（`/work:ro`）下亦可正常执行全部查询、发版测试与单测。
