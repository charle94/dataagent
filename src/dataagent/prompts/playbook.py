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
            out.append(p.relative_to(directory).as_posix())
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
            "   - 若该表在 `ontology/` 中尚无定义，按 `skills/progressive_ontology.md` 规范抽样验证主键/枚举/关联后，"
            "用 `write_file` 沉淀到 `ontology/drafts/table_<表名>.yaml`；跨表专题指标写到 `ontology/drafts/metric_<指标名>.yaml`。\n"
            "   - 本体只沉淀经数据验证的稳定结构、关系、口径与踩坑经验（`lessons`：脏值、格式陷阱、报错教训），**不要把易过期的查询快照数字写进本体**。\n"
            "3. **一条高质量 SQL 算清结果**：合并必要的维度与汇总（善用 `WITH` CTE），尽量用 1～2 条只读 SQL 拿到完整结论，避免碎片化反复查询。\n"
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
        f"- 可用数据表 ({len(tables)}): {', '.join(tables[:40]) if tables else '（尚未检测到表，可先 run_sql 执行 SHOW TABLES）'}",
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
