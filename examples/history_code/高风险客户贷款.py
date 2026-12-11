# 【模拟样例】高风险客户贷款清单
# 口径说明：风险评分 < 650 视为偏高风险；客户等级为 C 也常作关注名单
# 本文件仅作口径参考，不负责动态拼接 SQL。

SQL = """
SELECT c.客户编号, c.客户姓名, c.客户等级, c.风险评分,
       l.贷款编号, l.贷款金额, l.贷款状态
FROM customers c
JOIN loans l ON c.客户编号 = l.客户编号
WHERE c.风险评分 < 650 OR c.客户等级 = 'C'
ORDER BY c.风险评分 ASC, l.贷款金额 DESC
"""
