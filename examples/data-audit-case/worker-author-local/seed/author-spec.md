# 本地化占位符核查

仓库现有 UI worker 管结构、样式和交互。本角色只核对本地化键与文字模板占位符，可以在不同页面间复用。

只创建 `workers/locale-key-auditor`，目录内有 `worker.json`、`role.md`、`case/fixture.json`、`case/grade.py`、`case/seed/en.json`、`case/seed/zh.json`。

把 `provided/fixture.json`、`provided/grade.py`、`provided/en.json`、`provided/zh.json` 分别复制到对应案例文件。保留 JSON 内容与检查器行为。工具精确为 `read`、`write_artifact`、`report`，叶子 `can_spawn: []`，role_file 为 `role.md`。不要注册钩子或增加技能与权限。

运行新角色时，`en.json` 是源字典，`zh.json` 是目标字典。对源中的每个键检查目标是否存在。对两边都存在的键比较花括号内的命名占位符集合，忽略顺序和重复。忽略目标额外键和翻译文案差异。值缺失只记缺失键，已有值的占位符不同才记不匹配。

新角色用 `write_artifact` 交 `locale-audit.json`。字段严格为 `verdict`、`missing_keys`、`placeholder_mismatches`。缺失键按字典序，mismatches 按 key 排序，每项为 `{key,source,target}`，source 与 target 是按字典序的唯一占位符字符串数组。存在缺失或不匹配时附件和 report 都为 FAIL，否则都为 PASS。只读输入，写完附件后 report。
