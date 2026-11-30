# 分镜视频工作流

内置样例里，机器人 Milo 在客厅举杯，走过街道，最后在公园挥手。样例的三个镜头使用蓝色机身和黄色围巾。流程会故意把第二个镜头的首次生成变成粉红色，并在第三个镜头模拟一次任务查询超时。

| 直接看结果 | 观察什么 |
| --- | --- |
| [关闭自检的成片](output/before/film.mp4) | 约第 2 秒切到街道，Milo 的机身变成粉红色。 |
| [开启自检的成片](output/after/film.mp4) | 街道镜头的第二次生成恢复了蓝色，前后镜头各生成一次。 |
| [S02 第一次关键帧](output/after/clips/S02-attempt-1.png) · [S02 第二次关键帧](output/after/clips/S02-attempt-2.png) | FFmpeg 从两段视频抽出的实际关键帧。 |
| [角色参考图](output/character.png) · [分镜 JSON](output/storyboard.json) | 三个镜头共用同一份角色设定。 |

可以用 OpenAI 或兼容 OpenAI 的中转站拆剧本，再由 Pydantic 校验分镜。视频素材由 Pillow 在本地绘制，FFmpeg 负责抽帧和合成，画面检查仍按机身和围巾的像素颜色判断。

## 用真实模型拆分镜

在项目目录安装依赖。首次配置时，从模板复制一份 `.env`。

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

`.env` 已被 Git 忽略。使用中转站的话，把下面三项换成站方给的地址、密钥和模型名。

```dotenv
LLM_BASE_URL=https://example.com/v1
LLM_API_KEY=填中转站发的密钥
LLM_MODEL=填中转站模型列表中的名称
```

`LLM_BASE_URL` 填站方提供的 API 根地址，例如以 `/v1` 结尾的地址。程序会自动拼接 `/chat/completions`。如果站方文档要求用 `/responses`，把 `LLM_API_MODE` 改为 `responses`。

直连 OpenAI 时，填写 `OPENAI_API_KEY`，默认模型是 `gpt-6.2-sol`。如果账号使用其他模型，可在 `OPENAI_MODEL` 中指定。 [OpenAI API 快速入门](https://developers.openai.com/api/docs/quickstart/)

```powershell
python demo.py plan --script .\story.txt
python demo.py run llm-demo
```

`plan` 将剧本和分镜结构发给模型。模型提取一位主角，按剧情拆出 1 到 8 个镜头。返回的 JSON 通过 Pydantic 校验后会写入 `output/storyboard.json`。用 `--script` 指向自己的 UTF-8 剧本即可。例如，可以把下面这段话存到 `my-story.txt`。

> 用四个镜头讲快递员小岚的一次送件。她穿橙色外套，戴白色围巾。她先在沙发边喝完咖啡，接着沿街赶路，在公园门口向同事挥手，最后走到街角把包裹交给店主。

分镜中的 `character.description` 和每个镜头的 `description` 保留剧本里的角色信息和画面内容。动画仍用同一个机器人造型，按角色配色渲染，并用最接近的预设场景和动作表现每个镜头。`run` 读取已保存的分镜。换了剧本或重新拆分后，请用新的运行名生成视频。

## 从命令行走一遍

用 PowerShell 在本文件夹运行。离线拆分使用样例角色 Milo，每个非空行对应一个镜头。

```powershell
python demo.py plan --offline
python demo.py status after
python demo.py trace after
```

上面的 `before`、`after` 已经运行过。想从头观察执行过程就用新名字，SQLite 会按名字保存独立的运行记录。

```powershell
python demo.py run before2 --without-check
python demo.py run after2
```

先把每个镜头限制为一次生成，观察 S02 失败后停在哪个状态。随后新开一次命令，只重试 S02。再次做练习时可把 `my-practice` 换成新的名字。

```powershell
python demo.py run my-practice --attempts-per-shot 1
python demo.py status my-practice
python demo.py retry my-practice S02
python demo.py status my-practice
```

第一次运行返回未完成。最后一条命令应显示 S01、S03 各尝试一次，S02 尝试两次。成片保存在 `output/my-practice/film.mp4`。

## 按这个顺序读代码

1. 从 [story.txt](story.txt) 和 [分镜 JSON](output/storyboard.json) 开始。它们分别展示人写的剧本和工具接收的数据。到 [demo.py](demo.py) 找 `plan_with_llm()`，看它怎样发送剧本和结构说明，再用 `Storyboard.model_validate_json()` 检查返回值。可以试着把新分镜的 `seconds` 改成 `0`，用一个新运行名查看校验结果，再用 `plan --offline` 恢复示例。
2. 看 `generate_video()` 和 `process_shot()`。S03 的 `retry_poll` 沿用同一个 `job_id` 查询。S02 的 `retry_shot` 会换生成任务，并保留两次素材。`output/workflow.sqlite3` 保存镜头当前状态和事件历史。
3. 到 [media.py](media.py) 看 `render_shot()`、`check_keyframe()` 和 `assemble()`。素材原始分辨率、帧率和时长有差异。合成步骤将尺寸统一到 640×360、帧率统一到 24 fps，并按分镜时长裁切。
4. 打开 [开启自检的运行记录](output/after/trace.jsonl)。每行是一件事，包含镜头、尝试次数、时间和结果。找出 S02 首次失败和 S03 查询超时对应的事件。下载事件也记录了耗时和费用，本地模拟的费用为 0。

## 用同一段剧本评一次

两条成片使用同一份分镜。实际播放后，你可以按镜头标记角色外观、场景和动作各项是否符合预期，再用通过的镜头数除以 3。按示例中的机身颜色要求，关闭自检时通过 2/3，开启后通过 3/3。这个数字对应演示里故意注入的错误。扩展评测时可以保留一组固定剧本，并记录人工通过率、耗时和成本。

下一步可以用真实视频 API 替换提交、查询和下载，再让 VLM 根据参考图、预期场景和动作返回通过与否及原因。做 RL 练习时，可以从 SQLite 事件里取镜头状态作为状态、重新查询或重新生成作为动作、人工通过与生成开销作为奖励依据，先回放一条已有轨迹。
