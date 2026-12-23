# V5 的 Worker 库

## 选择依据

协调者先确定要交回的用户结果，再看本层能调用哪些模板。一个人能交付完整结果时，把相关状态与验收项放在一起。能凭共用接口、样例和独立文件并行交付时，再拆成不同的 Work。用户只需提交需求和验收目标。

工作流中有 6 个实现选项，另有主控与独验。模板能重复使用。一个运行实例由一次派工创建，后续修复沿用原 Work 和实例。模板说明和技能由作者声明。要判断专长是否带来实际收益，需在相同模型、版本、工具、任务和预算下，比较首次独验、有效返修、时间和费用。不同轮次的实例编号没有可比性。

## 42 个原模板的处理

以下为 5.1.0 发布时对仓库自带模板的检查。按原模板展开下属引用、工具、技能和提示词后，36 个可用基础工具加载，另 6 个需要相应 MCP 工具。18 个有标注原模板名称的评测样例。这些数字反映配置与案例覆盖情况，不代表实测成功率。安装的扩展可以改变实际清单。

### 5 个模板已提供需求开发专长

| 库模板 | V5 派工名 | 保留的经验和调整 |
| --- | --- | --- |
| [frontend](../../../extensions/official_workers/workers/frontend/worker.json) | `page` | 交付完整界面与状态，挂载前端设计技能。去掉特定框架、素材清单和预设组件划分 |
| [backend](../../../extensions/official_workers/workers/backend/worker.json) | `service` | 从实际调用到持久化读回，按场景核对错误和恢复。沿用项目选定的协议与工具栈 |
| [server_validator](../../../extensions/official_workers/workers/server_validator/worker.json) | `test` | 交付能证伪的集成断言，不限定 HTTP，也不签发独验结论 |
| [doc_editor](../../../extensions/paper/workers/doc_editor/worker.json) | `docs` | 面向读者验证步骤、路径、参数及限制。项目文档不依赖原版的论文 MCP |
| [fixer](../../../extensions/official_workers/workers/fixer/worker.json) | `repair` | 按根因复现和回归，挂载故障诊断技能。原负责人仍在时由其续修 |

这些角色继续支持原工作流的普通 `use`。在 V5 中只读取它们声明的专长，使用相同的工作树、提交、自测、验收和交付规则。

### 6 个模板的职责已有对应入口

| 原模板 | 在 V5 中的安排 |
| --- | --- |
| `coder` | 通用实现沿用 `work`，没有额外的代码作者层级 |
| `reviewer` | 使用本工作流自己的只读独验模板，保留独立回执和当前候选约束 |
| `ui_scaffold` | 项目初始化和依赖由主控处理，脚本与配置随对应的产品需求交付 |
| `workbench` | 项目构建、打包和验包由主控执行，不另派命令执行者 |
| `delivery_integrator` | 直属负责人通过 `wait` 收集提交、合并与联调 |
| `delivery_closer` | 主控核对当前候选、独验与交付产物后签发 |

### 9 个界面专项模板保留原场景

| 原模板 | 进入通用开发前要处理的限制 |
| --- | --- |
| `frontend_design` | 旧模板依赖设计 MCP。通用页面直接加载已有的前端设计技能 |
| `ui_page_lead` | 原下属结构绑定组件、组装和修复，通用页面按需要自行决定粒度 |
| `ui_component` | 精细复刻依赖组件规格、裁图与文件归属。普通控件不单独立项 |
| `ui_page_assembler` | 依赖已有页面桩和组件交接。通用页面由负责人完成接线 |
| `ui_planner`、`ui_refs` | 适用于已有站点、页面地图和参考素材，不能要求所有新项目具备这些输入 |
| `ui_acceptance` | 专属的评审与返修循环不叠加到通用独验上 |
| `layout_inspector`、`visual_critic` | 适用于精细布局测量或视觉审查。V5 保留实拍和读图，按整页效果核对 |

### 22 个模板按用途保留

| 原模板 | 适用范围 |
| --- | --- |
| `code_grapher`、`code_reviewer` | 分别需要代码图谱与审查 MCP，适合专项影响分析或代码复核 |
| `security_reviewer`、`project_verification` | 需要明确的授权、冻结候选和项目验收约束 |
| `asset_fetcher`、`skill_scout` | 素材来源与许可核验、技能发现，需要各自的资源与工具边界 |
| `meta_analyst`、`worker_author`、`workflow_author`、`validator` | 工作流需求分析、模板编写和配置验证 |
| `paper_planner`、`paper_reviewer`、`citation_checker`、`cnki_scout` | 论文规划、评审、引文核实与文献检索 |
| `file_scout`、`insight_synth` | 本地论文材料检索与研究综合，依赖论文 MCP |
| `audio_experimenter`、`baseline_runner`、`data_auditor`、`dcase_planner`、`metric_auditor`、`repro_checker` | 数据集检查、音频实验、基线复现、实验规划与指标审计 |

## 增加或调整一个选项

1. 在原库模板的 `worker.json` 中声明 `capability`。用 `description` 简述适合交付什么以及不应接什么，用 `role` 写专门的做法和检验依据，按需填写 `skills`。专长不能携带工具授权、下属名单或执行钩子。
2. 在工作流 `workers` 中定义本地派工名。例如 `"page": {"use":"frontend","specialize":"work"}` 把库内专长加到本地执行模板上。普通 `use` 继续沿用原模板。专长只影响被选中的实例。
3. 在允许使用它的协调模板的 `can_spawn` 加入该名称。首个实现选项用于兼容省略 `template` 的请求。专长默认继承基础实现的选择范围，独验只开放给主控。达到深度上限时派工工具和可选清单同时收起。
4. 检查 `GET /workflows/<id>/definition` 的生效配置。执行前冻结提示词、工具和技能，恢复时沿用快照。派工记录中的 `template`、`parent`、`work_id` 和交付轮次可用于核对实际选择及返修。

跨层派工、只读复验和运行快照的验证见 [Worker 库回归用例](../../../tests/test_requirement_library.py)。
