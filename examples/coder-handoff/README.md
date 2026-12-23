# Coder 续派回归

案例在新建的本地 Git 仓库中准备一个含空格的 worktree，使用 catalog 中的 `coder`。固定协调器走 ForChat 的 `spawn`、`read_worker_report` 和 `send_worker`。第一份提交经过独立检查后，同一实例收到第二版需求。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/coder-handoff/run_case.py --output .runs/coder-handoff
```

每次选择新目录。验收读取 Git 提交中的原始字节，核对两个提交的实际改动与回执哈希，重新运行冻结检查器，并确认第一版回执在需求换版后失效。`summary.json` 记录分支、提交、验收、轮数和每次交付耗时。
