-- 【模拟样例】高风险客户贷款（备份，内容已改为城市分布）
-- 口径说明：按客户所在城市统计客户数，与风险无关
SELECT
  城市,
  COUNT(*) AS 客户数
FROM customers
GROUP BY 城市
ORDER BY 客户数 DESC;
