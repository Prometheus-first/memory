# Memory · 对话 Agent 的长期记忆系统

Memory 是一个可嵌入 Python 应用的长期记忆库，自带本地可视化工作台。它把分散在多次对话里的消息串成事件树，记录事情的进展和用户偏好的变化。

**主 Agent 负责对话，检索子 Agent 按需查找往事。** 无论记忆库有多大，每轮对话最多带回 5 条动态记忆。你可以在工作台逐条查看它们的来源和原话。

[快速开始](#快速开始) · [系统架构](#系统架构) · [接入模型](#接入模型) · [Python 接口](#python-接口) · [设计图册](docs/design.md)

![主 Agent 根据近期对话决定是否需要回忆。程序检索、排序，子 Agent 筛选，程序复核后把原文依据交给主 Agent](docs/diagrams/chat-recall.svg)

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
| 记录自己的内容 | 切到「我的空间」，点击「录入记录」并保存，再点「立即整理」。整理后的事件才能被长期检索找到。 |
| 和带记忆的 Agent 聊天 | [接入模型](#接入模型)后，进入「对话」。离线版用本地规则演示记忆流程，不生成聊天回复。 |

## 系统架构

系统把**必须遵守的规则**和**会随时间变化的经历**分开管理。两层记忆各有自己的写入权限，底层保留可核查的原始记录。

![双层记忆架构原图。永固层和动态层参与记忆唤醒，交互产生的新记录经整理回到动态层](docs/diagrams/architecture.svg)

*上图是最初的架构设计。当前版本把多级目录用于动态层，永固层按规则名管理版本。*

| 组成 | 谁来写入 | 如何影响对话 |
| --- | --- | --- |
| **永固层** | 由人植入规则，同名更新保留旧版本 | 当前生效的规则随每轮对话传给主 Agent。程序会从检索结果中过滤掉与规则同名的动态事实。 |
| **动态层** | 模型或本地规则从原文中提取事件 | 当新旧偏好使用相同的属性名时，新值生效，旧值仍可用于历史查询。 |
| **原始记录** | 手动录入的消息、成功完成的对话 | 保存来源、角色和时间。分类调整只更新目录和索引，原话与已写入的事件保持不变。 |

### 一条消息如何成为记忆

![记忆写入流程。原始记录经回顾后判断是否有用，再提取事件、分类、关联已有事件并建立索引](docs/diagrams/ingestion.svg)

**保存和整理分开进行。** 一条原文可以提取出 0 到 3 个事件。整理时，程序核对摘录是否逐字来自原文，并检查关联的事件编号。校验失败会回滚该批次，原文留在队列里，可以直接重试。

**分类回答“这属于哪一类”，事件树回答“这件事后来怎样了”。** 分类可以随新资料调整。同一件事的后续可以挂在已有节点下，相关但独立的事件可以互相链接。[查看事件树与索引设计](docs/design.md#事件树与索引)

### 一次对话如何唤醒记忆

主 Agent 先看当前消息、永固规则和最近 **5 轮**对话，每条历史消息最多取前 700 个字符。上下文足够时直接回复。需要往事时，它生成检索词，让只读的检索子 Agent 在独立上下文中筛选候选事件。

程序用 SQLite FTS5、近期事件和事件关联查找候选，每轮最多选出 **18 条**，可以补查一次。主 Agent 最多收到 **5 条**带来源的摘录，整个动态记忆包不超过 **1,500 个字符**。没有可靠依据时，提示词要求模型说明不确定性或追问。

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
memory.review(scope)

for question in ("弹琴", "我以前喜欢弹琴吗？"):
    result = memory.recall(scope, question, force=True)
    for item in result["packet"]["evidence"]:
        status = "历史" if item["historical"] else "当前"
        print(question, status, item["quote"])
```

第一次查询只返回当前偏好。第二次查询会同时返回新旧两条记录，旧记录带有 `historical=True`。这里的 `force=True` 跳过是否需要检索的判断，`recall()` 返回依据，回复由调用方生成。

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

服务运行时每 10 分钟检查一次，默认在本地时间 04:00–04:59 按空间整理待处理记录。一次手动整理最多处理 10 批，定时整理最多处理 100 批，每批至多 6 条原文。其余记录继续排队。

| 启动参数 | 用途 |
| --- | --- |
| `--hour 22` / `--no-schedule` | 改为晚上 10 点整理，或关闭自动整理 |
| `--port 0 --open` | 自动选择空闲端口并打开浏览器 |
| `--no-demo` | 在新库中跳过示例数据 |
| `--db PATH` | 指定数据库文件，覆盖默认的分库路径 |

Windows 启动脚本检测到 `model.local.json` 会进入模型版。通过终端临时设置密钥时，请在同一终端启动。要单独运行离线版，请在未设置 `MEMORY_LLM_CONFIG` 和 `MEMORY_BASE_URL` 的终端执行 `python -B app.py --open`。备份前先停止服务，再完整复制 `data/`。

</details>

[存储与版本](bot_memory/storage.py) · [事件整理](bot_memory/review.py) · [检索与排序](bot_memory/retrieval.py) · [对话调度](bot_memory/chat.py) · [本地服务](app.py)

```sh
python -B -m unittest -v
python -B benchmark.py
```

测试和基准使用临时数据库。基准脚本写入 50,000 条合成事件，测量本地检索耗时，不包含外部模型延迟。
