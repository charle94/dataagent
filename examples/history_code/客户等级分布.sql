-- 【模拟样例】客户等级分布
-- 口径说明：客户等级取自 customers.客户等级（A/B/C），按等级统计客户数与平均风险评分
SELECT
  客户等级,
  COUNT(*) AS 客户数,
  AVG(风险评分) AS 平均风险评分
FROM customers
GROUP BY 客户等级
ORDER BY 客户等级;
