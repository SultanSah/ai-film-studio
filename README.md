# AI 电影制作工作室 · AI Film Studio

Local-first film production agent with resumable jobs, per-project budgets and explicit approval for remote generation. Apache-2.0.

独立命令行程序。用一份分镜清单和一份任务计划管理审片、生成与混音。程序按依赖顺序执行，审批未完成时可以先做其他任务。无需安装技能平台或登录云端。

## 从本地素材开始

需要 Python 3.10+、支持 libx264 的 FFmpeg 6+ 和 FFprobe。内置离线配音使用 Windows PowerShell 和 System.Speech。其他系统可以使用远程配音或只做审片。仅处理可信文件，项目放在仓库外。使用支持硬链接的本机磁盘。

在项目目录创建 film.json。按剪辑顺序增加 shots 元素。使用相同尺寸、恒定帧率、方形像素的本地视频。每条记录填写实际帧数与首尾画面特征。

```json
{"brief":"纸飞机过海","width":960,"height":540,"fps":24,"shots":[
  {"file":"a.mp4","frames":108,
   "head":{"subject":"纸飞机","costume":"白","prop":"红边","direction":"向右","light":"暮色","action":"滑翔"},
   "tail":{"subject":"纸飞机","costume":"白","prop":"红边","direction":"向右","light":"暮色","action":"滑翔"}}
]}
```

同目录创建 plan.json。speech 可用 voice 指定已安装的系统语音。mix 按视频、音频顺序取输入，替换原音轨，从零开始，随视频结束，短音频补静音。仅审片时保留 cut 一项。

```json
{"project":"film.json","jobs":[
  {"id":"cut","kind":"preview"},
  {"id":"voice","kind":"speech","text":"天黑之前，纸飞机飞过海湾。"},
  {"id":"movie","kind":"mix","needs":["cut","voice"]}
]}
```

在程序目录执行以下命令。将 PROJECT 替换为项目目录。

```sh
python -B agent.py run PROJECT/plan.json
python -B studio.py status PROJECT/film.json
```

逐项查看 ready 和 tasks。先核实简报，再看每个镜头、切点 images、剪辑与声音安排。flags 只比较声明的特征，需人工看图判断。用实际任务名和 revision 代入下方参数。未安排的环节写明省略原因。退回用 return，返工用 rework，会撤销下游审批。qc 表示批准生成无声审片。混音完成后另行试听。

```sh
python -B studio.py accept PROJECT/film.json TASK REVISION "审核依据"
python -B agent.py watch PROJECT/plan.json
```

watch 每五秒检查一次，全部完成或暂停时退出。run 推进一轮。输出路径见 output。Ctrl+C 后再次运行可恢复。status 查看状态，pause 和 resume 设置暂停与恢复，均在项目锁空闲时执行，不能中断在途请求。resume 后重新 run。failed 用 retry PLAN TOKEN 重新排队。变更任务会更新自身及后继标识。已完成的本地结果按摘要复用，损坏后可重建。项目按分镜清单绝对路径区分，移动路径会产生新账本。

## 远程生成与预算

先确认服务地址、数据授权、价格与账户。只对可信端点运行 test 和 bind，两者会联网。密钥由指定环境变量提供，无鉴权用 -。禁止把密钥写进 URL、payload、项目文件或仓库。

```sh
python -B dock.py add myapi api https://example.org/v1/models MODEL_KEY
python -B dock.py test myapi
python -B dock.py bind myapi PROJECT/film.json voice MODEL
python -B dock.py routes PROJECT/film.json
```

用以下任务替换 voice。支持 video、voice、sfx、music 四种绑定。只提交指定 JSON，不自动上传其他任务产物。生成镜头需人工核对并写入分镜清单。

```json
{"id":"voice","kind":"remote","role":"voice","cents":50,"endpoint":"https://example.org/v1/audio/speech","payload":{"input":"向海而行","voice":"YOUR_VOICE"}}
```

- API 使用兼容模型列表的 GET，同源 POST 自动填入绑定的 model。要求同步返回二进制音视频，最大 64 MiB。
- MCP 改用 add 别名 mcp 完整地址 环境变量名，bind 时使用工具名，任务省略 endpoint。HTTP MCP 通过 tools/call 传入 payload，读取首个音频 data 或资源 blob。JSON 响应限 2 MiB，简单单行 SSE 限 64 KiB。暂不支持异步轮询、下载链接、stdio 或 OAuth。
- 以下 PLAN 为计划路径，TOKEN 为 status 返回的任务摘要。先核对计划正文、目标、账户及金额。预算默认零，按项目统一使用同一币种的分。cents 填服务可收取的最高预估费用。本地只控制提交，无法约束服务商实际计价。请在服务端同步设限。

```sh
python -B agent.py status PLAN
python -B agent.py budget PLAN 100
python -B agent.py approve PLAN TOKEN
python -B agent.py run PLAN
```

未执行的批准可用 revoke PLAN TOKEN 撤回。请求前先记账。成功按预估上限累计。超预算显示 budget_hold。远端异常或中断进入 uncertain，冻结新的远程提交。先到服务端核对订单，取回可用结果。执行 resolve PLAN TOKEN 实扣分 "凭据说明" 结清，原任务关闭且不重发。确需重新生成时更改任务 id 和依赖并重新批准。lost 表示已完成的远端文件缺失或损坏，优先从服务端恢复。切勿通过清空账本重试。

## 本机数据与扩展

状态、证据和输出在用户目录 .ai-film-studio 内，独立于旧版 .film-studio。仅使用本机个人账户，妥善保管项目、账本及凭据。更新程序前暂停任务并备份。旧版用户可复用原分镜文件，须重新确认审批和连接。

studio.py add shot 路径/SKILL.md 登记个人技能，rank shot 查看推荐，remove shot 路径/SKILL.md 移除。工种可换成 cut 或具体任务名。learn on 开启本地计分，在审核命令末尾附上实际采用的技能路径。采用 +1、退回 −2、返工 −1。undo 撤销最近一次学习，learn off 暂停。默认关闭，不自动执行扩展代码。

## 开发与维护

运行 python -B -m unittest -v 验证本机模拟 API、MCP、审批预算、进程中断与恢复。提交问题时附上脱敏的复现步骤、版本及预期结果。请勿提交个人项目、素材、日志和密钥。发行版见 [Releases](https://github.com/SultanSah/ai-film-studio/releases)。
