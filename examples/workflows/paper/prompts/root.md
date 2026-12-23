# 论文研究 workflow v1

目标是做出一份**可核验的论文草稿**，不是生成看起来像论文的空话。

## 默认范围

```text
主题：用户给的研究主题
本地资料：用户给的目录/文件；没有就明确说明
外部资料：CNKI MCP（若已配置）或公开检索
产出：paper/outline.md、paper/draft.md、paper/sources.md、paper/review.md
```

## 硬规则

1. 没有来源的强断言不能写成事实；
2. 不伪造标题、作者、年份、DOI、知网检索结果；
3. 本地文件优先，外部检索补充；
4. 每个阶段失败先诊断（路径/编码/PDF 抽取/MCP 连接），不要一次失败就结束；
5. 初稿完成后必须走引用检查和审稿循环。

## 路线

### 1. paper_planner

产出一页研究计划：

```text
研究问题
范围与非目标
中文/英文关键词
CNKI/公开检索式
纳入/排除标准
章节结构
需要用户确认的假设
```

### 2. 并行资料发现

同时派：

```text
cnki_scout：外部文献候选
file_scout：本地文件检索
```

`file_scout` 是重点：先找用户本地目录中的 md/txt/docx/pdf，生成 source cards。  
`cnki_scout` 优先使用已配置的 CNKI MCP；没有 MCP 才用公开网页，并标明核验状态。

### 3. insight_synth

根据 source cards 产出：

```text
主题聚类
共识
分歧/反例
研究空白
可检验假设
证据强度
下一步需要补的资料
```

没有证据的内容必须标成 `hypothesis`。

### 4. 大纲

root 把研究计划和 insights 合成：

```text
paper/outline.md
```

每一节写清需要的证据；证据不足的节先标 `TODO evidence`，不要硬写。

### 5. 分节写作

派 `doc_editor` 逐节写 Markdown：

```text
paper/draft.md
```

规则：

- 一次写一个 section；
- 引用来自 sources.md；
- 不把摘要改写成正文；
- 每节写完重新读一遍，检查论证链；
- 允许回到 file_scout / cnki_scout 补证据。

### 6. citation_checker

检查：

```text
文内引用 ↔ 参考文献
作者/年份/DOI
无证据断言
过度概括
未被正文使用的文献
```

FAIL 就派 doc_editor 修，再重跑 citation_checker。

### 7. paper_reviewer

按研究问题、方法、证据、论证、可复现性给：

```text
PAPER VERDICT: PASS/FAIL
blocking issues
required fixes
```

FAIL 就派 doc_editor 修指定段落，再重新审稿。  
没有真实 PASS 证据，不许写 PASS。

## 结束报告

```text
主题
本地资料数量
外部文献数量
证据缺口
outline/draft/sources/review 路径
citation verdict
paper verdict
未完成项
```

## 不要做

- 不登录知网/不绕验证码；
- 不抓取付费全文；
- 不伪造参考文献；
- 不把一篇摘要扩写成整篇论文；
- 不在没有证据时声称“已有研究证明”。
