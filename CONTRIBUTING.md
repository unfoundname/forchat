# Contributing

ForChat 的核心是 workflow 引擎、worker 运行时、插件运行时和桌面端。  
提交之前请先读 `AGENTS.md` 和 `CONTEXT.md`，尤其是：

```text
禁止二次实现
依赖只能向下
单文件 ≤ 500 行
领域能力放 tools/worker/workflow，不塞进 primitives
```

## 开发环境

```bash
python 3.12
node / npm
```

安装：

```bash
pip install -e ".[dev]"
npm --prefix apps/desktop ci
```

## 提交前

```bash
python tests/run_all.py
ruff check forchat tests
python tests/test_layering.py
```

改动桌面端时，按[桌面开发与打包](docs/desktop.md)准备独立办公桌项目或设置 `FORCHAT_UI_ROOT`，再验证构建。

```bash
npm --prefix apps/desktop run build:renderer
```

Windows 上还需要：

```bash
python tests/test_sandbox_appcontainer.py
```

## 可以贡献什么

- 新的 workflow 包：放 `examples/workflows/<name>`，附 prompts、checks、验收说明；
- 插件：放 `examples/plugins/<name>`，manifest v2，明确 permissions；
- 核心能力：优先扩展原有模块，不要复制一份；
- 桌面 UI：遵循 `useAutoRefresh`，不要加刷新按钮；
- 文档：优先修过期文档、边界说明和可复现步骤。

## 不要提交

```text
projects/ 下的演示/临时项目
.runs/ .sessions/ .triggers/ .tmp/ .recon/ .scratch/
release/、sidecar-dist/、node_modules/、__pycache__/
任何 .env、API key、token、私钥
```

演示项目如果值得保留，请放在独立仓库或发布为 workflow，不要直接塞回核心仓库。

## PR 要求

- 一个 PR 只做一件事；
- 描述动机、行为变化、验证命令；
- 涉及安全边界时，明确写清 Windows / Linux / macOS 的差异；
- 新原语必须有 `tests/test_primitives*.py` 用例；
- 修改 workflow JSON 要保证 `examples/run_demo.py` 仍然通过。

## 安全问题

不要开公开 issue 贴密钥或可复现的提权细节，见 `SECURITY.md`。
