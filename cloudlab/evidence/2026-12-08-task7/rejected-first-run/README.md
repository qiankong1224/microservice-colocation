# 本轮不作为最终报告验收通过

run_id：coloc-6478bd1c0490。原始运行时检查仅验证结构化营收字段，因此记录中保留`status=ok/valid=true`。后续人工复核发现：日报把20条明细称作20笔订单，实际完成订单是13笔；区域报告的南北合计占比也有舍入错误。

权威补充为`narrative-audit.json`中的`overall_acceptance=false`。原始JSON、日志和报告保留，不改写为修复后的结果；最终验收必须使用相邻`accepted/`目录。
