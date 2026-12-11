# 【模拟样例】2024Q2 脚本
# 口径说明：回款率 = 实际还款金额合计 / 对应贷款的贷款金额合计
# 注意：同一贷款可能有多笔还款，先按贷款汇总还款再相除
SQL = """
SELECT
  l.贷款编号,
  l.贷款金额,
  COALESCE(SUM(p.还款金额), 0) AS 实际还款金额,
  COALESCE(SUM(p.还款金额), 0) * 1.0 / NULLIF(l.贷款金额, 0) AS 回款率
FROM loans l
LEFT JOIN payments p ON p.贷款编号 = l.贷款编号
GROUP BY l.贷款编号, l.贷款金额
"""
