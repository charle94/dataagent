-- 【模拟样例】还款侧逾期标记与金额
-- 口径说明：payments.是否逾期 = 1 表示该笔还款逾期；还款金额合计用于回款分析
-- 关联：payments.贷款编号 = loans.贷款编号
SELECT
  p.是否逾期,
  COUNT(*) AS 还款笔数,
  SUM(p.还款金额) AS 还款金额合计
FROM payments p
JOIN loans l ON p.贷款编号 = l.贷款编号
GROUP BY p.是否逾期;
