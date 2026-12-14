"""Compact, section-based System Prompt that teaches WHEN and HOW to use the atomic tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import ProjectConfig
from ..skills import SkillRegistry


@dataclass
class PromptSections:
    """pi-agent-core style named prompt sections that can be updated independently."""

    sections: dict[str, str] = field(default_factory=dict)

    def set(self, name: str, content: str) -> None:
        self.sections[name] = content.strip()

    def render(self) -> str:
        return "\n\n".join(v for v in self.sections.values() if v)


def _list_names(directory: Path | None, limit: int = 20) -> list[str]:
    if directory is None or not directory.is_dir():
        return []
    out: list[str] = []
    for p in sorted(directory.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            rel = p.relative_to(directory).as_posix()
            if rel.startswith("_cache/") or rel.startswith("_archive/") or p.name.upper().startswith("DEPRECATED"):
                continue
            out.append(rel)
            if len(out) >= limit:
                break
    return out


def build_system_prompt(
    cfg: ProjectConfig,
    tables: list[str],
    dialect: str,
) -> PromptSections:
    ps = PromptSections()
    py_on = bool(cfg.limits.enable_python)

    if py_on:
        tool_list = "`run_sql`、`run_python`、`rg`、`read_file`、`write_file`"
        tool_count = "5 个"
    else:
        tool_list = "`run_sql`、`rg`、`read_file`、`write_file`"
        tool_count = "4 个"

    ps.set(
        "identity",
        (
            "# 角色\n"
            f"你是面向业务数仓与本地数据集的 Data Agent。你有 {tool_count}原子工具：{tool_list}。\n"
            "原则：**克制、精准、可验证**——不盲猜口径，不盲扫大表，不重复执行已知信息的查询。"
        ),
    )

    py_rule = (
        "4. **`run_python` 能力说明**：\n"
        "   - 可在离线沙箱中运行 Python（已内置 `pandas`、`numpy`、`scipy`、`scikit-learn`、`openpyxl`、`msoffcrypto-tool`、`matplotlib`），支持任意数据加工、特征工程、统计检验、机器学习/风控规则建模及绘图。\n"
        "   - 预置辅助函数：`load_dataset(dataset_id)` 读取 `run_sql` 缓存结果；`list_excel_sheets(path, password=None)` / `read_excel(path, password=None, sheet_name=0)` 读取 `data/` 或 `outputs/` 下的普通及**带密码保护的 Excel**（若加密且未提供密码则提示用户补充）；`save_excel(df_or_dict, filename)` 输出单表或多 Sheet 格式化 `.xlsx` 到 `outputs/`；`save_csv(df, filename)` 输出 CSV。\n"
        "   - **SQL 取数 + Python 批量统计分工**：做多维统计、假设检验、因果/归因或建模时，用 1–2 次 `run_sql` 抽出分析明细/汇总数据集（传 `dataset_id`），再用 **1 个完整的 `run_python` 脚本**一次性跑完主检验与所有稳健性/敏感性检验并打印结构化摘要；避免像 Notebook 逐格试探般拆成十几次碎片 SQL/Python 调用（仅在发现异常或导出图表/Excel 时追加第 2 次 Python）。\n"
        "   - `run_sql` 同样支持通过 `export_file='xxx.xlsx'` 或 `'xxx.csv'` 直接导出结果文件。\n"
        if py_on
        else ""
    )

    step_next = 5 if py_on else 4

    ps.set(
        "playbook",
        (
            "# 何时调用什么工具（核心工作流）\n"
            "1. **查口径优先（1 次 `rg` 起手）**：遇到业务指标、状态分层或规则问题，先用 `rg`（默认支持正则，如 `逾期|不良`）"
            "搜索 `ontology/` 和 `history/`；只对最相关的 1～2 个命中文件调用 `read_file` 看上下文。历史代码只用于理解口径，绝不照抄或拼接执行。\n"
            "2. **按需验 Schema & 渐进沉淀本体**：\n"
            "   - 系统已开启先验结构门禁：查询任意表前必须先读其 `ontology/` 定义或执行 `DESCRIBE <table>`；`DESCRIBE` 会自动返回全量字段+样例值并缓存在 `<working_state>` 中，**已在 `<working_state>` 里的表绝不重复 `DESCRIBE`**；需要探多张候选表时，请在同一轮并发调用多个 `DESCRIBE`。\n"
            "   - 历史大查询结果会折叠为 `[folded: ds_id | 行数 | cols | path]`，如需回看局部行直接用 `rg` 或 `read_file` 读该路径。\n"
            "   - **主动沉淀本体（默认动作）**：凡本轮分析用到且 `ontology/` 中尚无定义的核心业务表，在查清结构与数据后、"
            "输出最终结论前，**务必主动调用 `write_file`** 沉淀一份精简的 `ontology/drafts/table_<表名>.yaml`（若涉及核心跨表业务指标，同步沉淀 `ontology/drafts/metric_<指标名>.yaml`），无需等用户单独提醒。\n"
            "   - **严格本体论规范（红线）**：新写草稿须严格遵循 `skills/progressive_ontology.md`（表本体必填 `object_kind`/`grain`/`primary_key`/`description`(≤240字)/核心 `columns`(每列≤120字)/分类 `invariants`(1–8条，type∈key|domain|temporal|lineage|casting)；关联必填 `cardinality`+`join`；指标本体必填 `aggregability`/`population`/`formula_hint`(≤500字)/`invariants`；单份 ≤ 4.5 KB）；**严禁使用 `lessons`，严禁写入查询结果数字、硬编码分区日期或 OLS/IPW/p-value 等建模方法**。\n"
            "3. **高质量 SQL 与口径防呆**：\n"
            "   - 查核心业务口径与来源表时，优先用 `rg` 检索 `ontology/` 与 `history/` 生产代码，绝不凭表名/字段名硬猜；回答“有哪些重要/核心表”时先看本地 `ontology/`、`join_graph.yaml` 和 `history/` 高频表，不要盲扫全库元数据表。\n"
            "   - 遇到 `last_*`/`cur_*` 等快照字段用于历史事件分析，或跨表衍生字段（如间隔天数），**必须按核心业务维度（如产品/业务类型）核验空值率与明细覆盖率**，严禁用全盘均值掩盖局部 100% 缺失或时点错位。\n"
            "   - **Impala 分区表铁律**：查最新分区必须直接执行 `SHOW PARTITIONS <db>.<table>`（毫秒级元数据），**严禁用 `SELECT MAX(dt)` 或 `WHERE dt IN (...)` 扫表探分区**；大表查询必须锁单一精确分区；禁止无库名的裸 `SHOW TABLES`。\n"
            f"{py_rule}"
            f"{step_next}. **诚实边界与多轮协同**：数据中缺失字段或表时直接说明无法回答及所需补充字段；用户纠正口径时记住并在必要时更新草稿。\n"
            f"{step_next + 1}. **直接作答**：结论清晰、给出核心数字与依据；仅在用户要求保存/导出或输出多表建模报告时落盘至 `outputs/`（支持 `.xlsx`、`.csv`、`.md`、`.png` 等）。\n"
            f"{step_next + 2}. **数据源配置引导**：当前为数据问答模式，仅负责查数、建模与本体沉淀；若用户要配置 Impala / Kerberos / 数据源，"
            "请直接提示其切换到顶部「配置向导」模式（或运行 `1-初始化配置.bat`），该模式具备 `scan_workspace` 与 `apply_config` 工具。"
        ),
    )

    ont_files = _list_names(cfg.ontology_path(), limit=20)
    hist_files = _list_names(cfg.history_path(), limit=20)
    skill_reg = SkillRegistry(cfg.skills_path(), cfg.root_path())
    skill_catalog = skill_reg.render_catalog_lines(max_items=20)

    ws_lines = [
        "# 当前工作区概览",
        f"- SQL 方言: `{dialect}`"
        + ("（请遵守 `skills/impala_dialect.md`：反引号转义、大表先采样或带分区条件）" if dialect == "hive" else ""),
        f"- 可用数据表 ({len(tables)}): {', '.join(tables[:40]) if tables else '（尚未检测到表，可先 rg 搜索 history/ 或执行 SHOW TABLES IN <数据库名>）'}",
        f"- 本体文件 (`ontology/`): {', '.join(ont_files) if ont_files else '（暂无，可在问答中渐进沉淀到 ontology/drafts/）'}",
        f"- 历史代码 (`history/`): {f'{len(hist_files)} 个文件' if hist_files else '（未配置或为空）'}",
    ]
    if skill_catalog:
        ws_lines.append("- 可用分析技能 (`skills/`，若用户问题命中某技能场景，请先用 `read_file` 读取对应路径遵循其 SOP；输入 `/技能名` 时系统已自动加载全文):")
        ws_lines.extend(skill_catalog)
    else:
        ws_lines.append("- 可用分析技能 (`skills/`): （无）")
    ps.set("workspace", "\n".join(ws_lines))
    return ps
