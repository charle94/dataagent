-- 【模拟样例】临时取数脚本 2024-03-11
-- 口径说明：首逾率 = 首期还款即逾期的贷款笔数 / 有还款记录的贷款笔数
-- 首期：同一贷款编号下还款日期最早的一笔还款；该笔 payments.是否逾期 = 1 记为首逾
WITH first_pay AS (
  SELECT 贷款编号, 是否逾期,
         ROW_NUMBER() OVER (PARTITION BY 贷款编号 ORDER BY 还款日期) AS rn
  FROM payments
)
SELECT
  COUNT(*) FILTER (WHERE 是否逾期 = 1) * 1.0 / NULLIF(COUNT(*), 0) AS 首逾率,
  COUNT(*) FILTER (WHERE 是否逾期 = 1) AS 首逾笔数,
  COUNT(*) AS 有还款贷款笔数
FROM first_pay
WHERE rn = 1;
