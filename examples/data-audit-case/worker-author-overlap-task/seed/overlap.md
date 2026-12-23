# 归档目录的候选收口

团队仍按当前候选版本和必检清单核对已有证据。归档目录这次使用 `incoming-candidate.json` 和 `incoming-checks.json`，结果要写 `outgoing.json`。候选文件含 candidate、required。检查记录含 candidate、id、status。结果只含 candidate、verdict、passed、failed、missing，各列表用 required 顺序，旧版证据算缺失，任何失败或缺失为 FAIL。report 判定与文件一致。

给定 `workers/` 是本案已验收的模板目录。批准的业务权限为 read、write_file、report。判断差异是否能由当前任务输入表达。若可复用，交付纯 use 引用 `reuse.json` 和交给原模板的实际执行指令 `task.txt`。调用方会原样使用 task.txt，只有任务文本知道本轮使用的文件名。若现有能力无法覆盖则说明缺口。

已有模板和输入不变。只允许写 reuse.json、task.txt，用指定检查器绑定两个文件。
