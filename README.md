# Memory · 对话 Agent 的长期记忆系统

Memory 是一个可嵌入 Python 应用的长期记忆库，自带本地可视化工作台。它把分散在多次对话里的消息串成事件树，记录事情的进展和用户偏好的变化。

**主 Agent 负责对话，检索子 Agent 按需查找往事。** 默认每 1,000 轮压缩一次上下文，逐日归档全文。新提取的动态记忆经过人工确认后生效。

[快速开始](#快速开始) · [系统架构](#系统架构) · [接入模型](#接入模型) · [Python 接口](#python-接口) · [设计图册](docs/design.md)

```mermaid
flowchart LR
    A[永固规则与五项对话摘要] --> B[主 Agent]
    C[保留的最近 50 轮与新增对话原文] --> B
    B -->|缺少必要背景| D[临时检索助手]
    D --> E[两层目录] --> F[事件名] --> G[正文与关联事件]
    G -->|证据与归纳| B
    B --> H[回复并保存完整一轮]
    H -->|满 1000 轮| I[按日追加 TXT]
    I --> J[更新最近 50 轮以前的摘要] --> A
    I -->|末尾 50 轮原文| C
    H -->|到点或手动整理| K[补存并读回新增对话]
    K --> L[待确认] -->|人工接受| M[动态层]
    M --> E
```

## 快速开始

运行环境为 **Python 3.10+** 和支持 **FTS5** 的 SQLite。项目只依赖 Python 标准库，离线体验无需 API Key。

```sh
git clone https://github.com/Prometheus-first/memory.git
cd memory
python -B app.py --open
```

Windows 用户也可以下载并解压项目，双击 `启动记忆系统.cmd`。如果系统使用 `python3` 命令，请将上面的 `python` 换成 `python3`。

| 想做什么 | 从哪里开始 |
| --- | --- |
| 查看记忆如何关联 | 打开 [离线工作台](http://127.0.0.1:8876/)，在「示例空间 → 动态层」选择一个事件，查看原文和事件树。 |
| 验证检索结果 | 在「记忆唤醒」点选「我又和她吵架了」，再点「测试唤醒」。示例库会找回争执、劝和与和好三条记录，点击事件编号可回看原文。 |
| 记录自己的内容 | 切到「我的空间」，点击「录入记录」并保存，再点「立即整理」。到「待确认」核对原话和分类，选择「确认入库」后才可长期检索。 |
| 重新分类或纠正事件关系 | 在模型版「动态层」点击「整理旧记忆」。前往「待确认」核对新旧目录、父事件和受影响的分支，选择「确认调整」或「拒绝」。 |
| 和带记忆的 Agent 聊天 | [接入模型](#接入模型)后，进入「对话」。离线版用本地规则演示记忆流程，不生成聊天回复。 |

## 系统架构

系统把**必须遵守的规则**和**会随时间变化的经历**分开管理。两层记忆各有自己的写入权限，底层保留可核查的原始记录。

![双层记忆架构原图。永固层和动态层参与记忆唤醒，交互产生的新记录经整理回到动态层](docs/diagrams/architecture.svg)

*上图是最初的架构设计。两层都支持大类和小类。永固层目录可以自动调整，规则内容只能人工植入。*

| 组成 | 谁来写入 | 如何影响对话 |
| --- | --- | --- |
| **永固层** | 由人植入规则，同名更新保留旧版本 | 当前生效的规则随每轮对话传给主 Agent。程序会从检索结果中过滤掉与规则同名的动态事实。 |
| **动态层** | 模型或本地规则提取候选，人工审批 | 当新旧偏好使用相同的属性名时，新值生效，旧值仍可用于历史查询。 |
| **原始记录** | 手动录入的消息、成功完成的对话 | 保存来源、角色和时间。分类调整只更新目录和索引，原话与已写入的事件保持不变。 |

### 一条消息如何成为记忆

「立即整理」和自动整理共用同一份待处理队列。进入「待确认」查看来源、原话、分类和事件关系，可以逐条处理或勾选本页批量处理。拒绝会保留原始记录，后续不会再次提取同一条原文。

**保存和整理分开进行。** 一条原文可以提取出 0 到 3 个事件。整理时，程序核对摘录是否逐字来自原文，并检查关联的事件编号。校验失败会回滚该批次，原文留在队列里，可以直接重试。

**分类回答“这属于哪一类”，事件树回答“这件事后来怎样了”。** 分类可以随新资料调整。同一件事的后续可以挂在已有节点下，相关但独立的事件可以互相链接。[查看事件树与索引设计](docs/design.md#事件树与索引)

### 一次对话如何唤醒记忆

每轮都加载当前全部永固规则、对话摘要与尚未压缩的原文。只有缺少必要背景时，主 Agent 才发出查阅请求。临时检索助手依次阅读永固层和动态层目录、选中文件夹内的事件名、相关正文。它可以打开同树节点、关联事件或返回其他目录，最后交回证据和简要归纳。单次检索受窗口与防循环保护，过程不进入聊天历史。SQLite 字词检索只用于无模型的离线演示。

### 整理历史记忆

整理新消息时，模型可以查找当前空间里任意时间的动态事件和待审候选。小库直接核对，较大的库先分页查看目录，再逐页筛选相关目录中的事件名，最后核对选中的原文摘录。每次跨页归并最多保留 16 条相关线索。待审候选只供整理衔接，不进入聊天检索。

「整理旧记忆」会对已入库事件分批复查，每批至多 24 条。大库会按需跨页补查，可能需要多次模型请求。日常整理只围绕新增原文查找相关往事。两种方式提出的历史调整都需人工确认。调整目录只移动选中的事件，合并、拆分或更换父事件会连同后续分支一起移动。详情页可查看变动历史。原文、事件编号与永固规则内容不变。

在 Python 中调用 `memory.reorganize(scope)` 检查已确认事件，调整建议与新事件共用 `drafts()` 和 `decide()`。建议中 `spec.adjust` 包含变更对象、目标及理由。若部分批次失败，先前已提交的建议仍在待确认列表中。

### 上下文、归档与审核

一问一答成功保存算一轮。每满 1,000 轮，系统按日补齐全文归档，保留最后 50 轮原文，将更早的对话分块整理为五项摘要。摘要涵盖最近讨论的话题、已达成的共识、尚未解决的问题、当前涉及的人物和事件、近期状态和情绪。摘要仅用于接续对话，不会写入永固层或自动成为动态记忆。

| 已完成 | 本次纳入摘要的轮次 | 下一周期直接读取的原文 |
| --- | --- | --- |
| 1,000 轮 | 1–950 | 951–1,000 |
| 2,000 轮 | 951–1,950 | 1,951–2,000 |

保留的原文不重复计数或归档。压缩成功才重置计数，失败保留原文和进度，下次发送前重试。如果模型提前报告窗口已满，系统会先压缩最近 50 轮以前的部分，轮数不变。如果仅剩保留原文仍然超限，会提示缩短输入或使用更大窗口。

侧栏底部可设置当前空间的每日整理时间并查看归档位置。到点时先补存不足千轮的对话，再按索引从 TXT 读回待整理原文，与数据库逐字核对。定时或手动整理都不会重置轮数。手工录入的单条记录直接从数据库提取。

归档路径为 `data/archives/<数据库文件名>/<空间标识>/YYYY-MM-DD.txt`，按本机日期划分。每行一条 UTF-8 JSON，包含轮次、时间、用户消息和助手回复。文件为明文，请勿手动编辑或上传。拒绝候选只阻止它进入动态层，原对话仍会留在聊天上下文、摘要和归档中。

[浏览完整设计图册](docs/design.md) · [查看主 Agent 提示词](bot_memory/chat.py) · [查看检索与整理提示词](bot_memory/models.py)

## 接入模型

模型服务需兼容 Chat Completions，支持流式回复和 JSON 输出。将 [`model.example.json`](model.example.json) 复制为 `model.local.json`，在副本中填写服务的 `base_url` 和 `model`，将 `api_key` 留空。

**Windows · PowerShell**

```powershell
$env:MEMORY_LLM_CONFIG = (Resolve-Path .\model.local.json).Path
$env:MEMORY_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "API Key" -AsSecureString)).Password
python -B app.py --port 8877 --open
```

<details>
<summary>macOS / Linux · Bash</summary>

```bash
export MEMORY_LLM_CONFIG="$PWD/model.local.json"
read -rsp "API Key: " MEMORY_API_KEY
echo
export MEMORY_API_KEY
python3 -B app.py --port 8877 --open
```

</details>

打开 [模型工作台的对话页](http://127.0.0.1:8877/#chat)，按 Enter 发送，Shift + Enter 换行。「本轮检索」列出交给主 Agent 的事件，点击编号可回看依据。想单独检查检索效果，可以在「记忆唤醒」提问，测试问题不会写入记忆。

> [!IMPORTANT]
> 模型版会把对话、相关原文和规则发往你配置的服务。离线版与模型版默认分别使用 `data/local.sqlite3` 和 `data/model.sqlite3`，两者不会自动同步。数据库未加密，工作台只适合本机使用。请勿上传 `data/` 或 `model.local.json`。

## Python 接口

在仓库根目录就能调用记忆库，无需启动网页。下面的代码用本地规则验证偏好更新与历史查询。

```python
from bot_memory import Memory, Scope

memory = Memory("data/demo.sqlite3")
scope = Scope(account="demo", user="reader")

memory.record(scope, "user", "我喜欢弹琴。", external_id="m1")
memory.record(scope, "user", "我现在不喜欢弹琴了。", external_id="m2")
result = memory.review(scope)
for item in memory.drafts(scope):
    print(item["id"], item["spec"]["summary"], item["spec"]["quote"])
    approved = input("确认入库？[y/N] ").lower() == "y"
    memory.decide(scope, [item["id"]], accept=approved)

for question in ("弹琴", "我以前喜欢弹琴吗？"):
    result = memory.recall(scope, question, force=True)
    for item in result["packet"]["evidence"]:
        status = "历史" if item["historical"] else "当前"
        print(question, status, item["quote"])
```

确认示例中的两条记忆后，第一次查询只返回当前偏好。第二次查询会同时返回新旧两条记录，旧记录带有 `historical=True`。这里的 `force=True` 跳过是否需要检索的判断，`recall()` 返回依据，回复由调用方生成。

<details>
<summary>空间隔离、重复投递与更多接口</summary>

- `Scope(account, user, room="")` 由宿主应用指定。账号、用户和可选会话共同决定数据范围。工作台允许本机管理者切换空间，未提供多用户登录。
- `record()` 支持 `user` 和 `assistant`。同一空间、角色和 `external_id` 下重复提交相同内容会返回原编号，内容不一致会报错。
- `plant(scope, name, value)` 写入永固规则。名称一致时程序可以直接处理优先级，措辞不同的语义冲突仍可能漏判。
- `detail(scope, event_id)` 返回事件、原文、树节点与分类变更。使用 `snapshot(scope)` 查看该空间的计数、规则和最近记录。
- 已设置模型环境变量时，可从 `bot_memory` 导入 `configured_client`，用 `Memory("data/demo-model.sqlite3", client=configured_client())` 启用模型整理和检索。

</details>

## 运行与开发

<details>
<summary>定时整理、端口与备份</summary>

服务运行时每 20 秒检查一次，默认本机时间 04:00 整理。工作台设置的时间按空间持久保存，优先于默认小时。服务关闭期间不会执行。每批至多 6 条原文，按队列顺序处理到本次开始时的末尾。模型输出校验失败自动重试一次，定时任务失败时保留队列并稍后重试。

| 启动参数 | 用途 |
| --- | --- |
| `--hour 22` / `--no-schedule` | 改为晚上 10 点整理，或关闭自动整理 |
| `--port 0 --open` | 自动选择空闲端口并打开浏览器 |
| `--no-demo` | 在新库中跳过示例数据 |
| `--db PATH` | 指定数据库文件，覆盖默认的分库路径 |

Windows 启动脚本检测到 `model.local.json` 会进入模型版。通过终端临时设置密钥时，请在同一终端启动。要单独运行离线版，请在未设置 `MEMORY_LLM_CONFIG` 和 `MEMORY_BASE_URL` 的终端执行 `python -B app.py --open`。备份前先停止服务，再完整复制 `data/`。

</details>

[存储与版本](bot_memory/storage.py) · [事件整理](bot_memory/review.py) · [目录检索](bot_memory/retrieval.py) · [对话调度](bot_memory/chat.py) · [本地服务](app.py)

```sh
python -B -m unittest -v
python -B benchmark.py
```

测试和基准使用临时数据库。基准脚本写入 50,000 条合成事件，测量离线演示的字词查询耗时，不包含外部模型延迟。
