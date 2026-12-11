-- 【模拟样例】报表导出 final v3
-- 口径说明：件均贷款金额 = 贷款金额合计 / 贷款笔数，按产品名称分组
-- 用途：产品维度的平均单笔放款规模
SELECT
  产品名称,
  SUM(贷款金额) * 1.0 / NULLIF(COUNT(*), 0) AS 件均贷款金额,
  COUNT(*) AS 贷款笔数
FROM loans
GROUP BY 产品名称;
