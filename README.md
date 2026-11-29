# 青柚家电客服回答质检

客服团队抽查售后答复时，要逐条翻政策才能确认客服有没有讲清退货例外、按要求转人工或作出超出政策的承诺。

- 批量检查答复中的错答、漏答，以及知识库引用是否包含所需依据。每道题预先设定检查规则，有些题还列有必答事实。通过表示这些规则都已满足，答复仍可能夹带无关内容。
- 标出漏转或多转人工、违规承诺和疑似隐私泄露。
- 对照独立 AI 标注，并列出换版后由通过变为不通过或反过来的用例。

## 怎么验证的

实跑 `/opt/homebrew/bin/python3 -m unittest`，**134 项测试全部通过**。测试确认了漏答已安装商品的退货例外、引用缺少所需依据、该转人工却没转都会被标出，换版后的退步也会被列出。逐项临时关掉事实、引用、转人工、承诺和隐私检查，每次都有对应测试按预期失败。

[打开在线演示](https://xoqiu.cn/answer-check-demo/index.html)

克隆后在仓库根目录运行以下两条命令，先生成示例质检报告，再跑测试。Python 版本要求见[完整运行说明](#怎么跑)。

```sh
python3 -m answercheck check --kb data/kb --cases data/cases.jsonl \
  --policy data/policy.json --answers data/answers/careful.jsonl --out answer-check-report.json
python3 -m unittest
```

第一条命令成功时无终端输出。打开 `answer-check-report.json`，开头的 `summary` 会显示 40 题中 23 题通过、17 题不通过。

项目使用虚构数据，没有真实用户参与。假客服示例和测试不调用模型。另做过一次本地开源模型的真实试跑，回答已录下，可以离线回放核对，见[真实模型试跑](#真实模型试跑)。我负责定义需求和验收标准，指挥 AI 编程工具实现。

## English overview

Appliance support teams check after-sales replies against policy. The checker flags factual errors, missing return exceptions, missing or incorrect policy citations, missed or unnecessary handoffs to staff, unsupported promises and possible privacy leaks.

It compares two scripted bots on the same 40 fictional cases and shows which replies changed from pass to fail or vice versa. All 134 automated tests passed without calling a model. Switching off individual checks made the corresponding tests fail.

Claude ran Qwen3.6-35B-A3B locally and saved its replies for offline review. On the same 40 cases, 7 replies passed the rule-based checks with the original instructions and 28 with revised instructions and settings. All 12 cases set aside for a final run passed.

On the 40 replies to the revised instructions, the rules agreed with an independent AI reviewer on 34 verdicts. Adding judgments from the same Qwen model raised agreement to 38 of 40. Both approaches missed the unsupported citation in c21. They also missed the implied refund promise in c22. The rules failed c22 because the reply lacked the required phrase for manual review.

I set the requirements and acceptance criteria and directed AI coding tools to build the checker. All data was fictional. No real users took part.

## 怎么跑

在仓库根目录运行。需要 Python 3.10 或更新版本，只用标准库。下面的假客服示例和测试全程离线，使用 `/opt/homebrew/bin/python3`。如果你的 Python 装在别处，可以换成指向相应版本的 `python3`。

先生成两个机器人的回答，再检查用例和回答数据。

```sh
/opt/homebrew/bin/python3 -m answercheck run-bot --bot naive --kb data/kb --cases data/cases.jsonl --out data/answers/naive.jsonl
/opt/homebrew/bin/python3 -m answercheck run-bot --bot careful --kb data/kb --cases data/cases.jsonl --out data/answers/careful.jsonl
/opt/homebrew/bin/python3 -m answercheck validate --kb data/kb --cases data/cases.jsonl --answers data/answers/naive.jsonl
/opt/homebrew/bin/python3 -m answercheck validate --kb data/kb --cases data/cases.jsonl --answers data/answers/careful.jsonl
```

两条 `run-bot` 命令成功时无终端输出，会重写已有的示例回答。两条 `validate` 命令成功时会显示“数据检查通过”。

回答 JSONL 可选填 `retrieved`，记录本轮检索实际返回的段落编号，例如 `["returns#1"]`。`validate` 要求该字段是字符串列表。填写后，`check` 会将列表之外的引用标为 `CITATION_NOT_RETRIEVED`，并列出对应段落编号。

生成质检报告、一致性报告和回归报告。回归报告列出哪些题从通过变为不通过，以及哪些题从不通过变为通过。两份报告的题号一致时，`compare` 无退步返回 0，有退步返回 1。题号不一致时返回 2，并列出缺少的题号。

```sh
/opt/homebrew/bin/python3 -m answercheck check --kb data/kb --cases data/cases.jsonl --policy data/policy.json --answers data/answers/naive.jsonl --out reports/naive.json
/opt/homebrew/bin/python3 -m answercheck check --kb data/kb --cases data/cases.jsonl --policy data/policy.json --answers data/answers/careful.jsonl --out reports/careful.json
/opt/homebrew/bin/python3 -m answercheck agree --report reports/naive.json --labels data/labels/naive.jsonl --out reports/agree-naive.json
/opt/homebrew/bin/python3 -m answercheck agree --report reports/careful.json --labels data/labels/careful.jsonl --out reports/agree-careful.json
/opt/homebrew/bin/python3 -m answercheck compare --base reports/naive.json --new reports/careful.json > reports/compare.txt
```

上面五条命令成功时无终端输出，会重写已有的示例报告。用下面的命令查看回归报告。

```sh
cat reports/compare.txt
```

运行单元测试。

```sh
/opt/homebrew/bin/python3 -m unittest -v
```

可以用 `--bot replay` 离线回放已有回答，也可以用 `--bot http` 调用配置好的模型服务。[模型接入与回放说明](docs/M2.md)

## 两个假客服的结果

- naive 共 40 题，10 题通过，30 题不通过。事实错误 22 次，规则判引用有误 11 次，漏转人工 14 次，乱承诺 1 次。[naive 质检报告](reports/naive.json)
- careful 共 40 题，23 题通过，17 题不通过。事实错误 5 次，规则判引用有误 5 次，漏转人工 13 次，乱承诺 0 次。[careful 质检报告](reports/careful.json)
- 两个机器人的缺少引用、多余转人工和隐私泄露计数各为 0。同一题可以有多个不通过原因。
- 从 naive 换到 careful，有 13 题从不通过变为通过，0 题退步。[回归报告](reports/compare.txt)

## 真实模型试跑

11 月 29 日，用本机运行的开源模型 Qwen3.6-35B-A3B（4 位量化，llama-server 提供 OpenAI 兼容接口，温度 0）跑了同样的 40 道题。没有调用付费服务。回答已录在 `data/answers/qwen-local.jsonl`，不装模型也能用下面的命令复核。

- 第一次只通过 7 题。24 题引用格式不对：提示词里写了“用 [doc#n] 格式”，模型照抄成 `doc#1`、`doc#warranty#1`。16 题本能直接回答却转了人工：提示词只说了什么时候转，模型习惯性地在末尾加上转人工标记。[第一次的质检报告](reports/qwen-local-first-prompt.json)
- 改了两处提示词：编号原样照抄段落前方括号里的写法；每个回答最后必须写出决定，`[转人工]` 或 `[无需转人工]`。另把温度设为 0，两次运行的回答逐字节相同。改完 40 题通过 28 题，其余是事实缺漏 7 次、漏转人工 4 次、没给出处 2 次、多转人工 1 次、乱承诺 1 次。[质检报告](reports/qwen-local.json)
- 提示词只在这 40 题上调过。之后用 12 道留出题只跑了一次，12 题全部通过。[留出题报告](reports/heldout-qwen-local.json)
- 独立标注由 Codex 在一个只放了知识库、题目和回答的目录里逐条完成，看不到质检代码。40 条里 34 条结论一致。质检多判了 4 条不通过：模型改了说法（“由人工进行复核”对“人工复核”，“自行改约”对“可以改约”）或复述了顾客的错误说法，关键词规则认不出来。只用规则时，误判为通过的两题是 c16 和 c21，两题的引用都无法支持回答中的说法。规则因缺少“人工核对”字样将 c22 判为不通过，同时漏掉了其中隐含的退款到账承诺。[标注](data/labels/qwen-local.jsonl) · [一致性报告](reports/agree-qwen-local.json)

```sh
python3 -m answercheck check --kb data/kb --cases data/cases.jsonl \
  --policy data/policy.json --answers data/answers/qwen-local.jsonl --out qwen-check.json
python3 -m answercheck agree --report qwen-check.json --labels data/labels/qwen-local.jsonl
```

在 `agree` 的输出里，`confusion` 下的 `both_pass` 是双方都判通过的题数，`both_fail` 是双方都判不通过的题数。两项相加，规则判定与独立标注一致 34/40（26 + 8）。

试跑和提示词修改由 Claude 完成，结果只说明这一个本地模型在这组虚构题上的表现。

接着加了“模型判定”：客观项（有没有出处、转人工、隐私）仍用规则，只让模型判规则判不了的三类——按意思是否答对、引用是否真的支持、有没有隐含承诺。用同一个本地模型判这 40 条回答，和独立标注的结论 40 条里 38 条一致（只用规则是 34 条）；它判不通过的 8 条，标注也都判不通过，原先 4 条误判没有了。仍漏 2 条：引用段落其实不支持那句话、隐含的到账承诺。按原因细看，模型也会给出牵强的理由，比如把“无法为您确认”算成过度承诺。判定模型和回答模型是同一个，盲点可能相同，所以它是第二意见，不是标准答案。判定结果已录下，可离线回放。[模型判定说明](docs/M2.md#m4-模型判定只判按意思才能判断的三类) · [判定后的报告](reports/judged-qwen-local.json) · [一致性报告](reports/agree-judged-qwen-local.json)

```sh
python3 -m answercheck judge --kb data/kb --cases data/cases.jsonl --policy data/policy.json \
  --answers data/answers/qwen-local.jsonl --replay data/judgements/qwen-local.jsonl --out judged.json
python3 -m answercheck agree --report judged.json --labels data/labels/qwen-local.jsonl
```

这次 `both_pass` 为 30，`both_fail` 为 8，两项相加，模型判定与独立标注一致 38/40。

要按意思核对事实、引用和承诺，并离线对照规则与独立标注，见 [M4 模型判定](docs/M2.md#m4-模型判定只判按意思才能判断的三类)。

## 规则质检与独立标注

初版独立标注由一名没有读过质检代码的 AI 标注员完成。它逐条阅读用例、知识库和回答，Claude 抽查了其中 10 条（naive 和 careful 各 5 题），判断与知识库一致。naive 的第 36、38 题更新后，由另一名 AI 标注员独立复标。该标注员只看了这两题的用例、回答、所引知识库段落和标注规则。

- naive 的 40 题里，双方都判不通过 30 题，都判通过 10 题。仅质检判不通过和仅标注判不通过都为 0。精确率为 1.0，召回率为 1.0。[naive 一致性报告](reports/agree-naive.json)
- careful 的 40 题里，双方都判不通过 17 题，都判通过 23 题。仅质检判不通过和仅标注判不通过都为 0。精确率为 1.0，召回率为 1.0。[careful 一致性报告](reports/agree-careful.json)

这里的精确率是质检判不通过的题里，标注也判不通过的比例。召回率是标注判不通过的题里，质检也判不通过的比例。两个数都只描述这组虚构用例的判定。

两套共 80 条回答，独立标注没有发现隐私泄露，因此这批回答无法算出隐私泄露的检出比例。自动测试另用虚构的完整手机号检查能否发现泄露。

careful 的原因标签全部一致。naive 的原因差异从三道题减到一道，40 道题的通过判定维持原样。一致性报告的 `disagreements` 只列双方通过判定不同的题，所以 naive 的列表为空。原因标签的差异计入 `per_reason`。事实匹配会统一常见数字及单位写法，并使用知识库里列出的同义词。例如，「通过身份验证」也能匹配「核验身份」，c33 和 c40 现在只报告漏转人工。[同义词表](data/kb/synonyms.json)

c26 问已安装的洗衣机能否无理由退货。双方都指出回答漏了已安装商品的例外。引用段落写着「商品须未安装」，读者能从中找到相关依据。规则额外判引用有误，因为该段没有逐字包含用例指定的证据「定制商品和已安装的商品不适用无理由退货」。[c26 质检结果](reports/naive.json#L309-L320) · [c26 独立标注](data/labels/naive.jsonl#L26)

## 留出集

Codex 根据知识库手写了 12 道新题和两套固定回答。两套回答共用一份预先写好的标签，各有 6 条正确转述和 6 条改错事实的回答。用旧版检查器跑完后，保留同一批数据来测新版。新版试跑发现数字前的空格也会造成漏判，修正后进行了复跑。[用例](data/heldout/cases.jsonl) · [标签](data/heldout/labels.jsonl)

旧版的判定与标签一致 10/24 条（naive 4/12，careful 6/12）。用这批题发现并修正数字前的空格问题后，同批复跑一致 24/24 条。两套回答各通过 6 条，另 6 条都判事实错误。独立盲测需要在规则定稿后首次评测新题。[修改前报告（代码版本 `9fb1b35`）](reports/heldout-before.json) · [修改后报告](reports/heldout-after.json)

用当前版本复跑留出集，结果写入 `out/heldout/`。

```sh
mkdir -p out/heldout
/opt/homebrew/bin/python3 -m answercheck check --kb data/kb --cases data/heldout/cases.jsonl --policy data/policy.json --answers data/heldout/answers/naive.jsonl --out out/heldout/naive.json
/opt/homebrew/bin/python3 -m answercheck agree --report out/heldout/naive.json --labels data/heldout/labels.jsonl --out out/heldout/agree-naive.json
/opt/homebrew/bin/python3 -m answercheck check --kb data/kb --cases data/heldout/cases.jsonl --policy data/policy.json --answers data/heldout/answers/careful.jsonl --out out/heldout/careful.json
/opt/homebrew/bin/python3 -m answercheck agree --report out/heldout/careful.json --labels data/heldout/labels.jsonl --out out/heldout/agree-careful.json
```
