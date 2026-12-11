-- 【模拟样例】逾期率口径
-- 口径说明：逾期率 = 逾期贷款笔数 / 全部贷款笔数
-- 逾期定义：loans.贷款状态 = '逾期'
-- 涉及表：loans
SELECT
  COUNT(*) FILTER (WHERE 贷款状态 = '逾期') * 1.0 / NULLIF(COUNT(*), 0) AS 逾期率,
  COUNT(*) FILTER (WHERE 贷款状态 = '逾期') AS 逾期笔数,
  COUNT(*) AS 贷款总笔数
FROM loans;
