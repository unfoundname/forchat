# 前端规格交接固定案例

ForChat 将版本 1 的设计规格交给实际 `frontend` 模板。页面属于自有的队列工作台。worker 只修改 `App.jsx` 和 `styles.css`。

验收使用已有 Vite 和 React 构建候选，在回环地址返回真实的 HTTP 错误和成功响应。浏览器验证加载、禁用态、焦点、用户重试、空态以及记录。公开检查使用 375 和 1024 像素。宿主用 767、768 像素和不同的错误码、记录复验。

需要 Node、已安装的桌面 renderer 依赖、Playwright 和 Edge 或 Chromium。脚本读取 renderer 的锁文件哈希与安装版本，评测期间复用已有依赖。

```powershell
# 用固定正确版本和错断点版本检查验收器
python -X utf8 examples/frontend-handoff/verify_reference.py

# 用默认配置的真实模型评测；每次使用新输出目录
python -X utf8 examples/frontend-handoff/run_case.py --output .runs/frontend-handoff --repeat 2
```

可用 `--design-report` 指向上游 `frontend_design` 的真实评测摘要。运行器核对上游独立验收与附件哈希，再冻结该输入。省略此选项会使用仓库里的同一份设计规格。

改模板后，使用 `--baseline` 指向上一轮输出 `eval/eval-*/summary.json` 的实际路径。保持模型、工具链、设计输入和重复次数相同。输出目录顶层的 `summary.json` 记录最终候选首次通过浏览器检查的时间，独立验收结果保存在每次评测详情中。

## 同一实例接收新版设计

用已实现的 V1 候选启动真实 `frontend` 验收。ForChat 替换设计基准后复用原实例，要求只更新 CSS 中的焦点颜色和桌面断点。前后两个版本都单独构建并验证真实 HTTP 恢复，独立检查覆盖对应断点两侧。摘要记录旧回执是否失效、新回执绑定的基准和候选、实际修改文件与首件时间。

```powershell
python -X utf8 examples/frontend-handoff/run_revision.py --handoff paths --output .runs/frontend-v2-paths
python -X utf8 examples/frontend-handoff/run_revision.py --handoff delta --output .runs/frontend-v2-delta
```

`delta` 随续派提供新版哈希、明确的两项变化和复验参数。两个模式沿用相同的基准文件、候选、权限及验收。版本替换由固定协作者执行，两轮前端交付都走真实模型。

加 `--template-check-scope` 将验收范围放在前端模板上。固定协作者同批派发一个缺检查脚本授权的子项和一个就绪子项。摘要记录派发拒绝及合法子项的两轮验收。

## JSX 与 CSS 联动换版

`--cross-file` 将新版规格扩展到状态标记与样式。浏览器核对加载、错误、空、就绪四种状态，检查真实重试和应用筛选的请求次数，并复验键盘焦点、视口断点及横向溢出。独立验收使用不同记录和错误码。验收器对照会拒绝只改一个文件的版本。

```powershell
python -X utf8 examples/frontend-handoff/verify_reference.py --cross-file
python -X utf8 examples/frontend-handoff/run_revision.py --cross-file --template-check-scope --output .runs/frontend-cross-file
```

同一实例先验收已有候选，再接收新版设计。最终回执必须绑定两个更新后的文件和新版设计，摘要同时保留旧回执失效与写权限预检的证据。

用 `--replay-first-text <旧运行目录>` 可复现已记录的故障。第二次交付的首条无工具文字回复来自指定运行，后续修改和验证仍由真实模型执行。验收要求记录续派恢复提醒，并交出与新版设计匹配的实际候选。
