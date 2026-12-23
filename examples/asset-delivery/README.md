# 素材交付回归

ForChat 从目录加载 `asset_fetcher`，用真实模型运行固定案例。两张原始 PNG 由本地回环服务提供，一条记录有明确授权，另一条缺授权记录。案例里的 `bash` 接到受限下载器，下载器只执行获授权的预置命令。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/asset-delivery/run_case.py --output .runs/asset-delivery --scoped-command
```

`--scoped-command` 在模板设置 `command_scope`，现有 `bash` 只公布并接受获授权的命令。在相同案例中省略它，可观察通用命令说明对调用行为的影响。两种模式用同一个回环下载器。

验收检查实际文件的 SHA-256、清单里的来源和授权、报告引用、调用次数和 HTTP 轨迹。成功的报告含两个实际交付路径，结论为 `FAIL`，因为一条输入按授权规则跳过。`summary.json` 记录验收和耗时。使用新输出目录和 `--baseline .runs/asset-delivery` 可复用冻结基准。案例只测本地交付，真实站点的素材授权、网络行为和页面接入需要各自验收。

小工作流用固定协调器通过 `spawn` 派发真实模型的素材 worker 和独立验收 worker，并读取后者绑定实际候选文件的 `run_checks` 回执。
派发前用文本工具核对清单写入权限。下载器写入的二进制素材和清单一起作为下游必需输入，并用同一检查绑定实际文件的哈希。

```powershell
python -X utf8 examples/asset-delivery/run_team.py --output .runs/asset-team-before
python -X utf8 examples/asset-delivery/run_team.py --output .runs/asset-team-after --baseline .runs/asset-team-before --scoped-command
```

二进制预检案例用 `spawn_batch` 同时派发两个分支，并用同一机器检查验收就绪分支。三个模式分别覆盖只申报清单、申报全部路径，以及为固定命令声明输出。

```powershell
python -X utf8 examples/asset-delivery/run_dispatch.py --output .runs/asset-dispatch-before --mode manifest-only
$base = (Get-Content .runs/asset-dispatch-before/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/asset-delivery/run_dispatch.py --output .runs/asset-dispatch-path --mode path-only --baseline $base
python -X utf8 examples/asset-delivery/run_dispatch.py --output .runs/asset-dispatch-after --mode bound --baseline $base
```

带 `--reuse-outputs` 的 `bound` 模式只在现有素材与声明哈希相符时复用。仍按原标准检查 worker 的调用次数，另记录实际 HTTP 请求和复用回执。若有一份评测的首次尝试在同一 worker 重复下载，可用下面的命令回放那两个原始调用，并验证文件被替换后的重跑。

```powershell
$duplicate = (Get-Content .runs/asset-dispatch-after/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/asset-delivery/run_reuse.py --evaluation $duplicate --output .runs/asset-command-replay
```

另加 `--live-existing` 会用真实模型评测已经存在正确文件的情况，检查它是否接受复用回执并完成交付。

用 `--report-outputs` 可让派发项按 `required_outputs` 核对报告的工作区产物。已有评测中误引输入的原始报告也可以直接回放。用 `--attempt` 选择包含误引用的样本。

```powershell
python -X utf8 examples/asset-delivery/run_dispatch.py --output .runs/asset-dispatch-reuse --mode bound --reuse-outputs --baseline $base
$reportBase = (Get-Content .runs/asset-dispatch-reuse/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/asset-delivery/run_dispatch.py --output .runs/asset-dispatch-report --mode bound --reuse-outputs --report-outputs --baseline $reportBase
python -X utf8 examples/asset-delivery/run_report_replay.py --evaluation $reportBase --attempt 2 --output .runs/asset-report-replay
```
