# Paper Research Workflow

一个简单但可迭代的论文研究 workflow，先跑通“检索 → 证据 → 思考 → 写作 → 引用 → 审稿”。

## 结构

```text
root
├─ paper_planner
├─ cnki_scout      ─┐ 并行
├─ file_scout      ─┘
├─ insight_synth
├─ doc_editor
├─ citation_checker
└─ paper_reviewer
```

全部 worker：

```text
max_rounds = 1000
max_steps = 10000
shared_workspace = true
```

## 设计参考

- [STORM](https://github.com/stanford-oval/storm)：先做多视角提问，再做检索、提纲和带引用长文；
- [GPT Researcher](https://github.com/assafelovic/gpt-researcher)：planner + 并行 research + publisher；
- [PaperQA](https://github.com/Future-House/paper-qa)：科学文档 RAG，答案必须带 citation；
- [AI-Scientist](https://github.com/SakanaAI/AI-Scientist)：从想法到实验/论文/评审的闭环思路。

这里不复制它们的代码，只采用共同模式：

```text
plan → parallel evidence gathering → synthesis → outline → draft → citation audit → review loop
```

## 证据优先

- 本地文件优先；
- 外部文献必须标记 `verified` / `metadata-only` / `unverified`；
- 没有来源的断言标 `hypothesis`；
- FAIL 后回到补证据或定向修改，不一次判死。

## 运行

```powershell
python -m forchat --serve 8123
```

在 ForChat 里选择 `paper` workflow，输入主题和本地目录。

## 当前限制

- CNKI 需要用户自己的 MCP；未配置时只走公开检索；
- PDF 文本抽取依赖可用的 PDF 解析器；
- 暂不自动投稿、不登录知网、不抓取付费全文。
