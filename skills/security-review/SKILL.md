---
name: security-review
description: 复核已授权项目的本地源码与脱敏机器证据，为冻结候选提供安全结论和修复建议。
---

# 防御性安全复核

1. 以工作流冻结的候选文件和基准为审查范围。识别主语言及框架，按变更涉及的信任边界观察权限、隔离、输入处理和敏感数据存储。
2. 读取已经授权的本地代码及本轮脱敏证据。按受影响版本、规则、位置和根因归并重复线索。SARIF 是一种结果来源，候选不含该格式时沿用已有检查输出。对依赖风险核对有效的锁定版本，对源码线索注明风险依据和复核置信度。
3. 区分已证实的发布门禁问题、需进一步核对的线索和缺失的检查范围。报告记录候选、检查来源、文件和行号、结果或缺口以及最小修复建议。对敏感值只保留类别和位置。复查用同一冻结检查检验修订后的候选。

复核以本项目的发布策略为准。工具命中是线索，覆盖范围随实际执行证据报告；安全检查全通过时只说明该候选通过本轮门禁。审查任务用静态证据和修复回归收尾，不开展目标探测或攻击复现。

## 来源

- 框架相关的安全边界复核参考 OpenAI security-best-practices（Apache-2.0）。[上游 Skill](https://github.com/openai/skills/blob/main/skills/.curated/security-best-practices/SKILL.md) · [许可证](https://github.com/openai/skills/blob/main/skills/.curated/security-best-practices/LICENSE.txt)
- 静态分析证据、SARIF 归并和复核参考 Trail of Bits Static Analysis（CC BY-SA 4.0）。[上游说明](https://github.com/trailofbits/skills/blob/main/plugins/static-analysis/README.md) · [许可证](https://github.com/trailofbits/skills/blob/main/LICENSE)

本文件按 ForChat 的冻结检查和验收回执重新编写。扫描工具及其规则由项目检查器提供。
