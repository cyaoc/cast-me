# 终端脚本

`cast_me.py` 打开 Codex 原版的终端界面，并在里面加载 CastMe skill。成图保存到本仓库的 `output/` 目录，并去掉 C2PA 元数据。不需要往 Codex 里安装 skill。

## 环境要求

- [Codex CLI](https://github.com/openai/codex)，已用 ChatGPT 账号登录。出图用的是 Codex 内置的图像工具，不需要 `OPENAI_API_KEY`。测试版本为 codex-cli 0.180.0。
- Python 3.9 及以上，无第三方依赖。

## 用法

用一张或多张人物照片加一句需求，开始新会话：

```bash
scripts/cast_me.py photo.jpg "做一张社交头像"
```

第一次运行时，Codex 会弹出一次 `Hooks need review`，选 `2. Trust all and continue`。这四个 hook 都是本脚本自己，用来记住会话、保存图片、告诉模型图片在哪。不批准的话，图不会存进会话目录，会话也没法用脚本继续或清理。仓库换了位置会再问一次。

Codex 会按 skill 的流程一次问一个问题，在输入框里回答即可，比如 `A` 或 `A＋采用推荐默认值`。界面就是 Codex 自己的，常用操作：

| 想做什么 | 怎么做 |
| --- | --- |
| 打断这一轮 | 按 Esc。已经生成的图照常保存，被打断的那条仍留在对话里，直接补一句就行 |
| 撤回一条消息，改完重发 | 停下后按 Esc、Esc、Enter，那条消息会回到输入框 |
| 工作中插话 | 打字后按 Enter 立刻插进去；按 Tab 则排队到这一轮结束再发，Alt+↑ 取回来改 |
| 换模型和推理强度 | `/model` |
| 离开 | `/quit`，或空闲时按 Ctrl+C（工作中按是打断） |

中途想补照片，把照片文件拖进输入框即可。补的照片不会复制进会话目录，所以别移动原文件。

撤回**第一条**消息时，照片不会跟着回来，要把照片文件重新拖进输入框。只是想改需求的话，按一次 Esc 再补一句更省事，照片还在。

在任意目录下继续最近用过的会话：

```bash
scripts/cast_me.py
```

改完后清理会话：

```bash
scripts/cast_me.py --forget                    # 最近用过的会话
scripts/cast_me.py --forget 20261114-140847    # 指定会话：output/ 下的目录名，或完整路径
scripts/cast_me.py --forget --all              # output/ 下的所有会话
```

会话名就是 `output/` 下的目录名，用 `ls output/` 查看。

想回到更早的某个会话，传它的目录。之后它就成了「最近用过的」，再运行不用加参数：

```bash
scripts/cast_me.py --out output/20261114-140847
```

新会话也可以加 `--out DIR`，把会话放在指定目录。

在界面里用 `/new`、`/fork`、`/btw` 等开过几个对话时，下次继续的是你最后发过消息的那个。想回到别的，在界面里用 `/resume` 选。

## 模型

默认模型和推理强度放在 `~/.codex/cast-me.config.toml`，只对本脚本打开的会话有效，不影响平时用的 Codex。第一次运行时，脚本把 [`cast-me.config.toml`](cast-me.config.toml) 复制过去作为初始值，之后不再改动。

更换用界面里的 `/model`，可选的模型由 Codex 提供：选好后按 Enter 会存成新的默认值，按 `s` 只在这次打开期间有效。出图由 Codex 内置的图像工具完成，不受这个设置影响。

想恢复初始值，删掉 `~/.codex/cast-me.config.toml` 再运行即可。hook 的批准记录也在这个文件里，所以会再问一次。

## 会话目录

每个会话在 `output/` 下有自己的目录，会话需要的文件都在里面：

```text
output/20261114-140847/
├── .cast-me-session   Codex 会话 id，目录靠它找到自己的会话；在界面里用过 /new、/clear、/fork 时有多行
├── input-1.jpg        传入照片的副本
└── exec-….png         生成的图，已去掉 C2PA 和 XMP
```

会话开始后，原始照片可以随意移动或删除，因为 Codex 用的是目录里的副本。整个仓库也可以搬位置，因为每次发消息都会告诉 Codex 会话目录和 skill 现在在哪。

`output/` 已加入 `.gitignore`。里面是个人照片，不能提交。

## 隐私与清理

Codex 会在 `~/.codex/sessions/` 里保存每个会话的记录，其中有你的照片，以及每张生成图未去 C2PA 的原版。发过的话不会记进 Codex 的全局历史 `~/.codex/history.jsonl`。还在修改时不要清理：对话就存在这份记录里，继续会话要靠它。

`--forget` 一次清理一个会话：默认是最近用过的那个，也可以跟会话名指定。它会：

- 通过 `codex delete` 删除 Codex 为这个会话保存的全部数据，包括会话记录和 Codex 数据库里的相关内容。在界面里用 `/new`、`/clear`、`/fork` 开出来的对话也一起删；
- 删除目录里的照片副本 `input-N`；
- 删除 `.cast-me-session`。之后这个会话就无法继续了。

在界面里用 `/delete` 只会删掉 Codex 的记录，目录里的照片副本还在，仍要用 `--forget` 清理。

生成的图会保留。其他会话不受影响。注意：不带会话名再运行一次 `--forget`，会清理下一个最近用过的会话。

`--forget --all` 对 `output/` 下的每个会话做同样的清理。动手前会先检查所有目录的会话记录，只要有一份不对就一个都不删。某个会话删除失败时，它的照片副本和还没删掉的对话会保留，可以再次清理；其他会话照常清理，最后以非零状态退出。用 `--out` 放在 `output/` 以外的会话不在 `--all` 范围内，需要用 `--forget <完整路径>` 单独清理。

这些会话关闭了 Codex 的长期记忆，照片内容不会进入 `~/.codex/memories`。

有一处 `--forget` 清不掉：在界面里用 Ctrl+V 粘贴的照片，Codex 会在系统临时文件夹留一份。想避免就拖照片文件进去，不要粘贴。

## 工作原理

- **加载 skill**：会话开始时，脚本把 `skills/cast-me/SKILL.md` 作为开发者指令传给 Codex，并告诉它 `references/` 的位置。`references/` 的修改立即生效。`SKILL.md` 的修改对新会话生效；旧会话继续用开始时的那份，直到对话太长、被 Codex 自动压缩，才换成最近一次打开时的版本。
- **隔离**：每次打开都会带上以下 Codex 设置：关闭已安装 skill 列表，不读项目里的 `AGENTS.md`，不把会话写进长期记忆，沙盒只读。“不读取已有记忆”这一项放在 `cast-me.config.toml` 里，因为从命令行传，Codex 每次都会在右下角提示警告。全局的 `~/.codex/AGENTS.md` 仍会加载，Codex 没有提供关闭它的开关。
- **hook**：界面开着时，Codex 会在四个时刻运行 `cast_me.py --hook`：会话开始时记下会话 id；发出消息时告诉模型文件在哪；一轮结束或被打断时保存图片。
- **图片**：Codex 固定把生成的图存到 `~/.codex/generated_images/<会话 id>/`，这个位置无法配置。脚本把新的 PNG 复制到会话目录，并用 `strip_png_c2pa.py` 处理。Codex 那边的原图留到界面关闭才删，因为界面里的链接指向它。所以不想要的图，等退出后再从会话目录里删，不然会被重新复制过来。

## 限制

- 会话不能跨电脑。对话记录在本机的 `~/.codex` 里，把 `output/` 拷到别的电脑，图还在，但会话接不上。
- 退出时 Codex 会提示用 `codex resume` 继续，不要用它，用 `scripts/cast_me.py`。直接 `codex resume` 打开的会话不会把图存进会话目录。
- 在界面里用 `/fork`、`/side` 或 `/btw` 之后，如果一句话没发就离开，会留下一个脚本不知道的空分叉，`--forget` 会因此报 `failed to delete session`，会话原样保留。用下面的命令找到空分叉，文件名末尾那串就是它的 id，用 `codex delete <id>` 删掉后再 `--forget`：

  ```bash
  grep -rl "\"forked_from_id\":\"$(head -1 output/20261114-140847/.cast-me-session)" ~/.codex/sessions
  ```

- 脚本只能在终端窗口里用，不能接管道或放进后台运行，因为 Codex 的界面需要真正的终端。

## strip_png_c2pa.py

从 PNG 中删除 C2PA 清单（`caBX` 数据块）、全部 XMP，以及同名的 `.c2pa` 附属文件。会先校验 PNG 结构，再原地改写文件。也可以单独使用：

```bash
python3 scripts/strip_png_c2pa.py image.png
python3 scripts/strip_png_c2pa.py some/folder   # 递归处理目录里的所有 PNG
```
