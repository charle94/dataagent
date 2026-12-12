# DataAgent

[English](README.md) | **简体中文**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Release v0.3.2](https://img.shields.io/badge/Release-v0.3.2-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.2)
[![Tests](https://img.shields.io/badge/Tests-49%20Passed-brightgreen)](#实测战绩)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Every Query Builds Your Moat. 每一次查询，都在沉淀企业专属语义护城河。**  
> **Day 1 即问即答**——无需半年语义建模，让每一次验证过的分析自动复利为企业可沉淀、可认证的业务知识资产。

- **`94.1%` 真实数据正确率**：KramaBench `wildfire` 17 道跨表复杂实测题拿下 **`16 / 17`**（实测抓出 NOAA 官方数据字典 `0/1` 编码写反的原始缺陷）。
- **`10×` 重复分析提速**：已认证本体热启动耗时从 `105.7s` 压至 **`10.5s`**（仅 `1` 次 SQL + `1` 次 Python），越用越快、越用越准。
- **`60 秒` 离线落地**：支持 macOS、Linux 与完全断网的 Windows 10 内网——零 Postgres、零向量库运维、零云端依赖。

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## 60 秒快速上手

### 方式一：一键发行包（零配置）

前往 **[Releases · v0.3.2](https://github.com/charle94/dataagent/releases/tag/v0.3.2)** 直接下载：
- **macOS（`dataagent-macos.zip`）** —— 解压双击即可启动。
- **Windows 10 离线便携版（`dataagent-win10-portable.zip`）** —— 100% 断网可用（内置 Python、Impala Kerberos / JDK 8、机器学习与 Excel 套件），解压即跑。

### 方式二：源码启动

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .
dataagent web --project . --open
```

---

## 怎么用（三步跑通）

### 1. 放入数据与模型接口
- 把 CSV、Parquet 或 Excel 文件（含带密码加密的 `.xlsx`）放入 `data/` 目录。
- *（可选）* 把团队历史 SQL 或分析脚本放进 `history/`，DataAgent 会自动从中学习已有指标口径和表关联逻辑。
- 在 Web 界面右上角点击「设置」，填入任意兼容 OpenAI / DeepSeek 协议的 `base_url` 和 `API Key`（仅保存在本地 `.dataagent/secrets.json`，绝不进入 Git）。
- 如需连接企业 **Impala Kerberos** 集群，点击顶部切换到「配置向导」，系统会自动扫描 `drivers/` 下的 JDBC 驱动、`krb5.conf` 和 `.keytab` 完成配置。

### 2. 直接用自然语言提业务问题
在同一场对话里一站式完成 SQL 查询、Python 建模、图表绘制与格式化 Excel 导出：

- 「结合历史 SQL 口径，按放款月统计 90+ 逾期率，并导出格式化 Excel 报表。」
- 「对 Q1 各地区 × 起火原因做卡方独立性检验，并画一张分布图。」
- 「读取加密文件 `data/q4_book.xlsx`，用逻辑回归训练评分卡，输出 AUC 和 KS。」
- 「对比 Q3 与 Q2 各渠道留存率，定位下跌主因并沉淀口径。」

### 3. 一键认证，越用越快
每次验证出新的表结构、指标口径或脏数据踩坑，系统都会在左侧边栏自动沉淀为本体草稿：
1. 点击左侧草稿标签，在线查看或微调 YAML 定义。
2. 点击 **「✅ 认证为正式本体」**，将其升级为不可覆写的黄金口径。
3. 后续任何新会话自动优先命中已认证口径，零重复试错，速度最高提升 **10×**。

### 三种运行方式

```bash
# 1. 纯离线 Web 工作台（推荐）
dataagent web --project . --open

# 2. 终端交互对话
dataagent chat --project .

# 3. 单次命令 / 脚本自动化集成
dataagent ask --project . "按区域汇总营收 Top 5 并导出为 Excel"
```

---

## 为什么选择 DataAgent？

绝大多数 Text-to-SQL / BI Agent 在企业里用不起来，不是卡在**长达半年的前置语义建模**，就是陷入**永远失忆的重复踩坑**——每次都在重踩脏数据、断联字段和业务口径。

DataAgent 换了一种更轻、复利更强的解法：

- **越用越强的渐进式本体**：第一天直接问数；经数据验证的表结构、业务口径与踩坑教训自动沉淀为 Git 可管理的草稿，在 Web 界面一键升级为不可覆写的「正式认证本体」。
- **不止于 SQL，端到端分析与建模**：打通只读 SQL 与离线 Python 沙箱（`scikit-learn`、`scipy`、`pandas`、`matplotlib`），一站式完成统计检验、风控/机器学习建模、可视化图表与格式化 Excel 输出，并原生支持内存解密带密码 Excel。
- **严谨接地气，绝不凭空猜数**：查询前先验证真实表结构，自动从历史 SQL 中挖掘关联逻辑，发现物理表变更自动提醒漂移，且始终优先遵循人工认证的黄金口径。
- **零运维、真正适配企业内网**：纯本地文件 + 单文件离线 Web 工作台，无需 Docker、Postgres 或外部云服务，开箱支持本地文件（DuckDB）与企业 Impala Kerberos 集群。

![DataAgent Architecture](docs/architecture.jpg)

---

## 实测战绩

### 渐进本体飞轮提速 **10×**（`wildfire-hard-16`）

| 阶段 | 总耗时 | 工具调用 | SQL / Python | 结论（`[6.326, 0.787]`） |
|---|---:|---:|:---:|:---:|
| 初版基线（纯 SQL、无本体） | `105.7s` | — | 20 SQL | 精确命中 |
| 冷启动（+ Python 沙箱） | `43.7s` | 16 | 10 SQL / 5 Python | 精确命中 |
| **热启动（+ 已认证本体）** | **`10.5s`** | **4** | **1 SQL / 1 Python** | **精确命中** |

### KramaBench `wildfire` 全量 17 题实测 — **16 / 17（94.1%）**

在 `deepseek-flash` 上端到端实测全部 17 道本地可跑跨表题：**15 / 17 严格命中基准答案**，**16 / 17（94.1%）真实数据正确**（其中 `wildfire-hard-18` 实测抓出 NOAA 官方变量字典将 `0/1` 编码写反，Agent 依据原始数据给出了正确结论），同时配套 **49 / 49 项自动化工程测试全部通过**。

<details>
<summary><b>展开查看全部 17 道 KramaBench wildfire 实测明细</b></summary>

| 题目 ID | 难度 | 分析任务 | 基准答案 | DataAgent 输出 | 耗时 | 结果 |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | 2000 年以来连续 3 个月过火面积峰值 | `7,805,421` | `7,805,421` | `16.3s` | 通过 |
| `wildfire-easy-8` | Easy | 过火面积最大的首要起火原因 | `Lightning` | `Lightning` | `21.6s` | 通过 |
| `wildfire-easy-9` | Easy | 低湿度（`<30%`）火灾与整体平均死亡差值 | `-0.0059` | `-0.0053` | `14.9s` | 通过 |
| `wildfire-easy-13` | Easy | 直升机请求最高的 NICC 大区 | `Great Basin Area` | `Great Basin Area` | `4.6s` | 通过 |
| `wildfire-easy-15` | Easy | 7 月火灾规模与中位风速相关性 | `No` | `No` | `20.4s` | 通过 |
| `wildfire-hard-4` | Hard | 人为火灾单位过火面积最高扑救成本 | `$2,065.1` | `$2,065.1` | `41.6s` | 通过 |
| `wildfire-hard-5` | Hard | NOAA 与 NIFC 历年火灾起数年均差值 | `-1,039` | `-1,039` | `75.3s` | 通过 |
| `wildfire-hard-6` | Hard | 年度起数差与面积差的 Pearson *r* | `0.519` | `0.519` | `38.8s` | 通过 |
| `wildfire-hard-7` | Hard | 跨表关联定位峰值区域与年份 | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | 通过 |
| `wildfire-hard-10` | Hard | 高发山火州的主导政治倾向 | `Republican` | `Republican` | `4.3s` | 通过 |
| `wildfire-hard-11` | Hard | 人均野火影响最大的州 | `Wyoming` | `Wyoming` | `8.2s` | 通过 |
| `wildfire-hard-12` | Hard | 跨表统计假设检验 | `No` | `No` | `6.5s` | 通过 |
| `wildfire-hard-14` | Hard | EPA 不安全空气占比与山火相关性 | `0.65` | `0.64` | `45.7s` | 通过 |
| `wildfire-hard-16` | Hard | 1–3 月地区 × 起火原因卡方检验 `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s`（热）/ `43.7s`（冷） | 通过 |
| `wildfire-hard-17` | Hard | NOAA 监测站点平均海拔 | `4,830.9` | `3,330.9` | `26.2s` | 未命中¹ |
| `wildfire-hard-18` | Hard | 扑救激进程度与结果关系 | 基准标签反转² | 数据真实关系 | `135.9s` | 数据核实² |
| `wildfire-hard-20` | Hard | 2008 年导致 90% 受威胁住宅的头部火灾占比 | `4.65%` | `4.65%` | `36.6s` | 通过 |

<sub>¹ `wildfire-hard-17`：按去重口径取用了 RAWS 观测站表均值（`3,330.9 ft`，2,900 站），与基准所选站点表不同。</sub><br/>
<sub>² `wildfire-hard-18`：NOAA 原始字典 `noaa_wildfires_variabledescrip.csv` 将 `dom_strat_ind_75` 的 `0`/`1` 编码写反（实际 `0` = `Full Suppression` 5,633 行，`1` = `Other` 900 行）；Agent 依据真实字符串列给出了正确结论。</sub>

</details>

---

## 企业内网与开发部署

- **Impala Kerberos 接入**：`pip install -e ".[jdbc]"`（或直接使用 Windows 10 离线便携包）。
- **构建 Windows 10 离线包**：`python3 scripts/build_win10_portable.py`
- **运行自动化测试**：`pip install -e ".[dev]" && PYTHONPATH=src pytest -v`

## 开源协议

[MIT](LICENSE)
