-- 【模拟样例】月度经营分析合集（多个查询）

-- 1) 各城市贷款投放
-- 口径说明：按客户城市统计贷款笔数与贷款金额
SELECT c.城市, COUNT(*) AS 贷款笔数, SUM(l.贷款金额) AS 贷款金额合计
FROM loans l
JOIN customers c ON l.客户编号 = c.客户编号
GROUP BY c.城市;

-- 2) 产品结构
-- 口径说明：按产品名称统计贷款笔数占比
SELECT 产品名称, COUNT(*) AS 贷款笔数,
       COUNT(*) * 1.0 / SUM(COUNT(*)) OVER () AS 笔数占比
FROM loans
GROUP BY 产品名称;

-- 3) 逾期迁徙
-- 口径说明：逾期迁徙率 = 上月正常、本月变为逾期的贷款笔数 / 上月正常贷款笔数
-- 本样例数据没有月度快照，仅保留口径定义，用当前状态近似：
-- 近似逾期迁徙率 ≈ 当前逾期贷款笔数 / (当前正常贷款笔数 + 当前逾期贷款笔数)
SELECT
  COUNT(*) FILTER (WHERE 贷款状态 = '逾期') * 1.0
    / NULLIF(COUNT(*) FILTER (WHERE 贷款状态 IN ('正常', '逾期')), 0) AS 近似逾期迁徙率
FROM loans;

-- 4) 还款笔数
-- 口径说明：按还款月份统计还款笔数
SELECT substr(还款日期, 1, 7) AS 还款月份, COUNT(*) AS 还款笔数
FROM payments
GROUP BY substr(还款日期, 1, 7);
