# 飞书群聊触发本地 Codex 检视 PR

[图文说明与新机部署](https://candanzg.github.io/notes/tools/feishu-codex-pr-review.html#setup) · [表情同步排查](https://candanzg.github.io/notes/tools/feishu-codex-pr-review.html#feedback)

在飞书群里真正 @本人 或 @所有人，附上 `vllm-gr#1358` 或完整的 GitHub PR 链接。脚本每分钟查一次，把命中的请求交给指定的本地 Codex 对话。发给对话的内容只有一行。

```text
review pr: https://github.com/vllm-project/vllm-gr/pull/1358
```

脚本固定处理 `vllm-project/vllm-gr`，默认核对 GitHub 账号 `candanzg` 的结果。**持续监听、单次运行和实验模式会实际投递任务。** 目标对话可能发布 GitHub 评论，脚本会在飞书原消息上添加或撤回自己的表情。群里无需添加机器人。

## Windows 新机部署

### 1. 下载脚本

准备 Git for Windows（含 Git Credential Manager）、Python 3.10 或更高版本、Node.js 和支持 `queue` 的 Codex 桌面端。Python 代码只用标准库。以下命令在 PowerShell 里运行。若已有 notes 仓库，直接进入最新的 `tools\feishu-pr-review` 目录即可。

```powershell
git clone --depth 1 --filter=blob:none --sparse https://github.com/candanzg/notes.git
git -C notes sparse-checkout set tools/feishu-pr-review
Set-Location .\notes\tools\feishu-pr-review
python -B -m unittest discover
```

### 2. 准备登录

安装飞书 CLI 后，如果终端还找不到 `lark-cli`，重新打开 PowerShell 并回到脚本目录。已有应用配置时跳过 `config init`。使用收到群聊提及的本人账号登录。

```powershell
npx @larksuite/cli@latest install
lark-cli config init
lark-cli auth login --scope "search:message im:message.group_msg:get_as_user im:chat:read im:message.reactions:read im:message.reactions:write_only"
```

飞书应用需启用机器人能力，并具备消息搜索、群消息和群信息读取、表情读写权限。租户可能要求管理员审批。长期运行还需允许刷新用户凭证。

```powershell
git credential-manager github list
```

若列表里没有目标账号，再运行 `git credential-manager github login --username candanzg --browser`。脚本非交互地复用 Git 凭据，只对 GitHub 执行读取请求。使用其他账号时，调整 `desktop.py` 的 `REVIEWER`，并同步修改桌面对话里的检视规则和 GitHub 授权。不要把令牌放进脚本或提交到仓库。

### 3. 绑定目标对话并只读检查

登录 Codex 桌面端，打开或新建专用检视对话，例如 **PR Review/Repair**。确认对话所在工作区有你自己的 `AGENTS.md` 检视规则，能用对应 GitHub 账号检视和评论。个人规则、登录信息和对话 ID 不随脚本分发。

```powershell
python watch.py setup
python watch.py doctor
python watch.py scan --hours 2
```

- `setup` 提示粘贴这台机器的对话 UUID，也接受 `codex://threads/` 开头的对话链接。可在目标对话中请 Codex 告诉你当前会话 UUID。只保存到本机，换对话时重跑一次。
- `doctor` 检查对话 ID 格式、桌面 CLI 的 `queue` 支持、飞书提及搜索和认证后的 GitHub 读取。请自行对照显示的目标 ID。它不向会话发消息，也不测试发布评论或修改表情的权限。
- `scan` 只显示匹配情况，不推进进度、不投递、不改表情。未配置对话时也可以预览。输出含群信息，不要公开粘贴原始输出。
- 若无法自动定位 Codex 桌面 CLI，可在当前 PowerShell 设置 `$env:FEISHU_REVIEW_CODEX_EXE` 为支持 `queue` 的桌面版 `codex.exe` 完整路径。

### 4. 选择首次启动方式

**换机先停旧机。** 在旧机检查 `python watch.py status`，等已有检视和表情同步完成，按 Ctrl+C 停止。两台电脑没有共享去重记录。新机先用 `scan` 看近期是否有尚未处理的请求。

| 希望处理的范围 | 启动命令 |
| --- | --- |
| 默认首次回查两小时，再每分钟监听 | `python watch.py watch --all-groups` |
| 旧机已处理完近期请求，新机只接启动以后的消息 | `python watch.py watch --all-groups --from-now` |
| 只监听指定群，用预览里的真实群 ID 替换示例 | `python watch.py watch --chat-id oc_example` |

`--from-now` 只对从未启动过的监听范围生效，不覆盖已有进度。用它切换机器时，要留意旧机停止到新机启动之间的消息。已有进度时用相同飞书账号、目标对话和群范围重启，从上次成功查询处续查，重叠回查 5 分钟。新提交需要新的群聊请求。

### 5. 日常使用

- 双击 [start-watch.cmd](start-watch.cmd) 监听所有可搜索群，建议为它创建桌面快捷方式。保持窗口打开，Ctrl+C 停止。限定群时用对应的 `--chat-id` 命令启动。不要同时运行两个监听实例。
- `python watch.py status` 查看待投递和待同步数量，以及最近 20 条投递记录。更换提交后会显示「投递 SHA → 实际检视 SHA」。
- [start-trial.cmd](start-trial.cmd) 或 `python watch.py trial` 会真实处理下一条符合规则的消息，等表情同步完成后退出。
- `python watch.py once --hours 2` 会真实处理最近两小时内匹配的请求。`watch`、`trial`、`once` 和 `doctor` 都支持 `--thread` 临时指定对话 UUID，只有 `setup` 保存绑定。

## 识别与完成条件

- 只处理群聊文本和富文本中的真实提及，支持本人 @自己、@所有人，以及飞书展开的 GitHub 链接。单独的 `#1358` 不触发。附加其他说明时应明确要求检视，取消、暂缓或仅供参考的消息跳过。
- 仅投递目标仓库中开放的非草稿 PR，作者可以是自己。同一 PR 同一提交只投递一次。队列状态不明时先核对桌面对话，不会盲目重发。
- 👌 表示已入队。只有同一条消息里的所有 PR 都已核对，才会加 ✅、按表情 ID 撤回脚本加的 👌 并回读确认。手动添加的表情会保留。✅ 表示检视完成，有修改建议也算完成。
- 只认可指定账号在投递后发布的检视，提交必须对应投递版本或核对时的最新版本。普通评论仅当全文为 `/approve` 且提交未变才算完成。GitHub 限流时会等待重试。同步失败不会重新投递检视。
- 账号授权过期时重新登录，再用 `doctor` 检查。若 GitHub 已有评论但表情未换，核对结果作者、提交版本、同条消息里的其他 PR 和表情权限。

## 文件与本地数据

`watch.py` 管理轮询和去重，`feishu.py` 识别消息并调用飞书，`desktop.py` 查询 GitHub 和投递到桌面对话，`feedback.py` 核对检视和替换表情。4 个 `test_*.py` 文件提供离线测试。

对话绑定文件 `thread.txt` 和状态库 `watch.sqlite3` 位于 `%LOCALAPPDATA%\FeishuGrReview`。状态库含投递记录、消息摘要和待同步的消息及表情 ID。不要将这个目录、登录凭据、私人对话链接或群消息交给 Git 管理。

自动投递不替代人工核实。发布者仍需遵守[项目贡献指南](https://github.com/vllm-project/vllm-gr/blob/main/docs/contributing/README.md#ai-usage-policy)的工具披露和验证要求。
