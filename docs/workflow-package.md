# Workflow 包契约 v1

Workflow 包 = 可执行拓扑 + 市场元数据。

```text
examples/workflows/<id>/
  workflow.json          执行拓扑（现有格式）
  workflow.package.json  市场/安装元数据（本契约）
  prompts/
  ...
```

CLI 可直接运行 `workflow.json`。注册表扫描包时会读取可用的 `workflow.package.json`，本地安装要求两个文件都在源目录中。市场列表、安装和运行历史见 [Workflow 注册表与 API](workflow-registry.md)。

## 最小示例

```json
{
  "schema_version": "1",
  "id": "minimal",
  "name": "最小可运行 Workflow",
  "version": "1.0.0",
  "entry": "workflow.json",
  "inputs": {
    "goal": {
      "type": "string",
      "required": true,
      "description": "这次执行要完成的目标"
    }
  },
  "outputs": {
    "report": {
      "type": "object",
      "description": "worker 的结构化交付报告"
    }
  },
  "triggers": ["manual"],
  "permissions": ["filesystem"],
  "checks": ["python -m forchat --check examples/workflows/minimal/workflow.json"]
}
```

## 字段

| 字段 | 说明 |
|---|---|
| `schema_version` | 固定 `"1"` |
| `id` | 稳定标识，字母数字开头 |
| `name` | 展示名 |
| `version` | 字符串版本，例如 `"1.0.0"` |
| `description` | 市场描述 |
| `category` / `tags` | 分类/搜索 |
| `author` / `license` / `homepage` | 来源信息 |
| `entry` | 相对路径，默认 `workflow.json` |
| `inputs` | 用户配置输入，type/required/description/default |
| `outputs` | 产物/结果声明 |
| `triggers` | 支持的手动/外部触发类型 |
| `permissions` | `network/filesystem/clipboard/browser/process` |
| `checks` | UI 和审核展示的人可读验收命令或标准 |

## 校验

```python
from forchat.workflow_package import load_from_dir, validate_package

package = load_from_dir("examples/workflows/minimal")
```

校验内容：

- id 安全；
- version 非空；
- entry 是包内相对路径，不能越界；
- inputs/outputs 字段类型合法；
- triggers/permissions 合法且去重；
- checks 是字符串数组。

## 与现有 runtime 的关系

注册表读取包元数据，用于目录索引和安装。运行时加载 `workflow.json`，并通过 worker 模板的权限、输入输出和检查声明执行。`workflow.package.json` 的 `checks` 供展示和审核。要执行验收，请在模板中授权 `run_checks`，并为固定验收声明检查范围。下游开工依赖回执时，可在模板中设置 `require_check_receipt`。参见 [交付与固定验收](workflow-authoring.md#交付与固定验收)。
