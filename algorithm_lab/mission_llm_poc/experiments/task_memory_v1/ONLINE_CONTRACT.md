# 多轮清单编辑 · 模型边界 R1

仅生成文本草稿。不请求模型、不访问文件、不创建会话、不产生动作或执行授权。适用于已载入可信目录的离线进程。Python 3.10+，仅依赖标准库、同包 task_memory 和现有 intent_recognizer。上游从算法包导入；固定副本时应记录源提交、LF 摘要，严格限制相对导入重定向，不能从算法工作区临时加载。

## 请求

```python
from uavswarm_llm_lab.task_memory import Scene, Task
from uavswarm_llm_lab.task_memory_model import build_messages, output_schema, parse_reply

scene = Scene(catalog_data)  # 可信青岚目录完整对象，包含角色列表
before = Task()  # 首轮；后续只传本任务最后一次已采纳 Task
text = "先巡检测控塔，再核对滨河体育场。"
messages = build_messages(scene, before, text)
schema = output_schema()
# 下行为手写的接口测试输入，并非一次推理。
raw = '{"edits":[{"op":"append","ids":[2,4]}]}'
decision = parse_reply(scene, before, text, raw)
```

- 上述编号只适用于仓库的 qinglan-city-entities-v1 目录顺序。模型输入只含目录编号、名称、别名、可选资格、上一版 t/r/x/only、本轮原话；编号从 1 开始，不传位置、过往原话、未采纳提案、评测标签、未来事件。系统提示沿用 delta_clarify_v5（独立图书馆格式示例）。
- 建议 Runtime 以 127.0.0.1:18116 的 qwen3.5-4b-q4-lab 进行本地推理，4096 上下文、temperature=0、seed=11、max_tokens=160、stream=false，15 秒超时；response_format.type=json_schema，json_schema 内为 name、strict=true、schema=output_schema()。调用者核验模型身份、完整结束、长度和错误情况，再传 assistant.content **原字符串**。不要提取 JSON 片段、去掉额外字段、预先解析后重编码或补答。
- 对空白、超过 512 字符的输入或非法上一版，build_messages 抛 ValueError。每轮调用使用同一个已确认快照、同一目录和原话；Runtime 绑定会话、任务、目录指纹、版本和本轮请求 ID。确认前复核，拒绝过期回复、串会话及重复采纳。新输入作废旧的待采纳草稿。不能把模型结果塞入 TaskMemory.confirm，它只认自己最近生成的 Preview 原对象。规则回退也必须以同一已确认快照为准。

## 回答与处置

模型只提议 edits，1–3 个编辑。append 新建或尾部追加，prioritize 把一个已有项提到最前，swap 交换已有两项，only 限定范围，exclude 排除，reference 设参照并排除，restore 恢复一项非参照的排除项，clarify 请求澄清。swap 和 clarify 必须单独出现且 ids 为空。单轮最多一种主要操作，可以额外注明不同对象的参照和排除。序号对应上一版目标顺序，不等于目录编号。列表更新保留未涉及的约束，only 不得擅自解除。

| decision.status | candidate | 使用 |
| --- | --- | --- |
| proposed | Task | MODEL_PROPOSED。仅供展示和人工采纳，as_dict() 给出 targets、reference_only、excluded_targets、only_listed_targets。 |
| clarify | None | MODEL_CLARIFY。模型明确选择追问，question 是程序生成的通用问句，不代表模型原文。 |
| rejected | None | 整条不采纳，reason_code 记录结构、限制或依据冲突。不把拒绝记成主动追问。 |

不信任模型输出：重复键、非整数、越界、重复编辑、冲突角色、额外字段、部分非法编辑、缺少本轮文本依据等均整体拒绝。语义检查为保守的有限中文句式，不是通用语言理解或安全保证；可能拒绝自洽的口语。不得用规则结果篡改模型原答。Runtime 独立报告是否调用、最终采纳来源与降级原因。若确实由规则兜底，intent_source=rules，fallback_reason 记实际原因。所有预览 execution_authorized=false；未确认、澄清、拒绝不得推进版本。

## 可离线复核的最小序列

以下为手写正反例，不是模型成绩。第一轮从空清单开始，每次 proposed 为下一轮显式采纳，其他情况维持原版。

| 本轮原话 | 单个 op / ids | 期望 |
| --- | --- | --- |
| 先巡检测控塔，再核对滨河体育场。 | append [2,4] | t=[2,4] |
| 现在体育场优先，测控塔也保留。 | prioritize [4] | t=[4,2] |
| 只核对那个。 | clarify [] | clarify；仍为 [4,2] |
| 第二项只拿来认位置，核对名单里去掉它。 | reference [1] | rejected；上一版第二项是 2 不是 1 |
| 不对，测控塔这次只用来定位，不用核对。 | reference [2] | t=[4], r=x=[2] |
| 再加上园区跑道。 | append [1] | t=[4,1], r=x=[2] |
| 顺序对调。 | swap [] | t=[1,4], r=x=[2] |

在 mission_llm_poc 目录设置 PYTHONPATH=src 后运行：
`python -B -X utf8 -m unittest discover -s tests -p "test_task_memory*.py"`。
测试加载仓库同版青岚目录，无需模型、HTTP、启动服务或本地评测结果。
