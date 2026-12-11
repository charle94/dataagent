-- 【模拟样例】临时查询 07
-- 口径说明：M1 逾期 = 贷款状态为「逾期」且逾期未还的还款笔数较少的情形，本样例简化为
-- 按客户统计其名下逾期贷款笔数，逾期贷款笔数 >= 2 的客户记为「多次逾期客户」
SELECT
  c.客户编号,
  c.客户姓名,
  COUNT(*) FILTER (WHERE l.贷款状态 = '逾期') AS 逾期贷款笔数
FROM customers c
JOIN loans l ON c.客户编号 = l.客户编号
GROUP BY c.客户编号, c.客户姓名
HAVING COUNT(*) FILTER (WHERE l.贷款状态 = '逾期') >= 2;
