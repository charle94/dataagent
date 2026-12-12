---
name: scorecard-ml
description: 二分类风控/转化建模与评分卡评估（特征清洗、IV/特征重要性、逻辑回归/树模型、AUC/KS/ROC 曲线与 Excel 报告）。
---

# 二分类建模与评分卡评估 SOP

当用户要求基于数据表或加密 Excel 训练风控评分卡、违约预测、流失/转化二分类模型并评估效果时，严格按以下流程执行：

## 1. 数据准备与泄漏检查
- 明确 **目标变量 `y`（0/1）**、正样本率（Bad Rate）以及样本时间范围。
- **严防数据泄漏**：剔除 ID 列、目标衍生列以及放款/转化之后才产生的事后字段；若存在时间字段，优先采用 **时间外切分（OOT / Out-of-Time）**，否则使用分层抽样（`StratifiedKFold` 或 `train_test_split(..., stratify=y)`）。

## 2. Python 端到端建模（`run_python`）
1. **缺失值与编码**：数值特征中位数填充（必要时保留缺失指示符），类别特征做安全 One-Hot / 频次编码（仅在训练集 `fit`，防止验证集泄漏）。
2. **基线与主模型**：
   - 使用 `scikit-learn` 训练 `LogisticRegression`（可解释评分卡基线，带 `StandardScaler` 与 `class_weight='balanced'` 选项）以及可选 `GradientBoostingClassifier` / `HistGradientBoostingClassifier` 对照。
3. **核心评估指标（训练集 vs 验证集/OOT 同口径对比）**：
   - **AUC**、**KS 统计量**（及最大 KS 对应分位点）、**Gini**、精确率/召回率与 **Top 10% / Top 20% Lift（提升度）**。
   - 检查是否存在明显过拟合（如 `Train AUC - Test AUC > 0.05` 时明确提示）。
4. **可解释性输出**：输出 Top 15 特征系数 / 特征重要性，以及按预测概率十分位（Decile 1–10）分箱的样本数、坏账率、累计捕获率表。

## 3. 图表与 Excel 交付
- 绘制双联图（左：ROC 曲线标注 AUC；右：KS 曲线标注最大 KS 值与阈值），保存为 `outputs/scorecard_roc_ks.png`。
- 导出格式化多 Sheet 报告 `outputs/scorecard_evaluation.xlsx`（Sheet 1：`模型指标总览`、Sheet 2：`十分位分箱表`、Sheet 3：`特征权重与重要性`）。

## 4. 结论输出结构
- **核心指标卡**：样本量、正样本率、Train/Test 的 AUC、KS、Top 10% Lift。
- **核心驱动特征**：列出 Top 5 正向/负向核心特征及业务含义。
- **稳健性提示**：说明切分方式、过拟合检查结果与模型落地建议。
