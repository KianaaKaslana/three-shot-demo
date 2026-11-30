import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Literal

from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from media import assemble, check_keyframe, render_reference, render_shot


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"
PLAN = OUTPUT / "storyboard.json"
DEFAULT_LLM_MODEL = "gpt-6.2-sol"
MAX_SHOTS = 8
SCENE_WORDS = {"客厅": "living_room", "街道": "street", "公园": "park"}
ACTION_WORDS = {"举杯": "raise_cup", "散步": "walk", "挥手": "wave"}


class Character(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=24)
    body: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    scarf: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    reference: Literal["character.png"] = "character.png"
    description: str | None = Field(default=None, min_length=1, max_length=160)


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^S[0-9]{2}$")
    scene: Literal["living_room", "street", "park"]
    action: Literal["raise_cup", "walk", "wave"]
    seconds: int = Field(ge=1, le=4, strict=True)
    description: str | None = Field(default=None, min_length=1, max_length=180)


class Storyboard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character: Character
    shots: list[Shot] = Field(min_length=1, max_length=MAX_SHOTS)

    @model_validator(mode="after")
    def validate_shot_order(self):
        expected_ids = [f"S{index:02d}" for index in range(1, len(self.shots) + 1)]
        if [shot.id for shot in self.shots] != expected_ids:
            raise ValueError("镜头编号必须从 S01 开始、按顺序连续编号")
        return self


def match_word(line, choices):
    matches = [value for word, value in choices.items() if word in line]
    if len(matches) != 1:
        raise ValueError(f"每行需要一个关键词（{'、'.join(choices)}）\n{line}")
    return matches[0]


def plan_offline(script_text):
    lines = [line.strip() for line in script_text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= MAX_SHOTS:
        raise ValueError(f"离线剧本需要 1 到 {MAX_SHOTS} 个非空行，每行写一个镜头")
    shots = [
        {"id": f"S{index:02d}", "scene": match_word(line, SCENE_WORDS),
         "action": match_word(line, ACTION_WORDS), "seconds": 2}
        for index, line in enumerate(lines, start=1)
    ]
    return Storyboard.model_validate({
        "character": {"name": "Milo", "body": "#3B82F6", "scarf": "#FACC15"},
        "shots": shots,
    })


def request_storyboard(client, api_mode, model, instructions, script_text):
    if api_mode == "chat_completions":
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": instructions},
                {"role": "user", "content": script_text},
            ],
        )
        if not getattr(response, "choices", None):
            raise ValueError("接口没有返回 Chat Completions 的 choices，请检查中转站的 Base URL 和接口类型。")
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ValueError("模型回复因长度限制被截断。")
        return choice.message.content, getattr(response, "model", None) or model

    response = client.responses.create(
        model=model,
        instructions=instructions,
        input=script_text,
        text={"format": {"type": "json_object"}},
        max_output_tokens=2048,
        store=False,
    )
    if getattr(response, "status", None) != "completed":
        raise ValueError("接口没有返回完整的 Responses API 结果，请检查地址、接口类型或输出限制。")
    return response.output_text, getattr(response, "model", None) or model


def plan_with_llm(script_text):
    load_dotenv(ROOT / ".env")
    relay_url = os.getenv("LLM_BASE_URL", "").strip()
    relay_model = os.getenv("LLM_MODEL", "").strip()
    if relay_url or relay_model or os.getenv("LLM_API_KEY", "").strip():
        if not relay_url:
            raise ValueError("使用中转站时，请在 .env 填写 LLM_BASE_URL。")
        key_variable = "LLM_API_KEY"
        model = relay_model
        if not model:
            raise ValueError("使用中转站时，请在 .env 填写中转站支持的 LLM_MODEL。")
        api_mode = os.getenv("LLM_API_MODE", "").strip().lower() or "chat_completions"
        if api_mode not in {"chat_completions", "responses"}:
            raise ValueError("LLM_API_MODE 只能是 chat_completions 或 responses。")
    else:
        key_variable = "OPENAI_API_KEY"
        model = os.getenv("OPENAI_MODEL", "").strip() or DEFAULT_LLM_MODEL
        api_mode = "responses"
    api_key = os.getenv(key_variable, "").strip()
    if not api_key:
        raise ValueError(f"缺少 {key_variable}。请在项目的 .env 中填写对应的密钥。")
    schema = json.dumps(Storyboard.model_json_schema(), ensure_ascii=False)
    instructions = f"""
将用户剧本拆成 1 到 {MAX_SHOTS} 个镜头，只返回一个符合下方结构的 JSON 对象，不加 Markdown 或解释。
按剧情节拍选择镜头数：简短动作可以只用一个镜头，有多个场景或重要动作时再增加。剧本指定了范围内的镜头数时按指定数量拆分。
保留剧情顺序，镜头编号从 S01 开始连续递增，时长为 1 到 4 秒的整数。未指定时长时每个镜头用 2 秒。

找出推动剧情的主要角色，在 character.name 中优先保留剧本中的名字。未命名时用剧本中的身份或称呼；没有明确主角时填「无明确主角」。
在 character.description 中用一句话记录剧本明确给出的身份和外观信息。body 和 scarf 是预设动画的机身和围巾色值；
剧本明确写了角色的主要配色或围巾颜色时使用相应色值，否则分别用 #3B82F6 和 #FACC15。reference 为 character.png。

在每个镜头的 description 中写出故事中实际看到的画面或动作，包括超出动画预设的细节。描述使用剧本的语言，保留剧情事实。
scene 和 action 只供预设动画使用，分别选最接近的 living_room（客厅）、street（街道）、park（公园）
和 raise_cup（举杯）、walk（散步）、wave（挥手）。它们可以是近似，description 应保留原剧情。

分镜 JSON Schema：
{schema}
""".strip()
    try:
        with OpenAI(api_key=api_key, base_url=relay_url or None, timeout=45.0, max_retries=0) as client:
            content, response_model = request_storyboard(client, api_mode, model, instructions, script_text)
    except AuthenticationError as error:
        raise ValueError(f"模型 API 鉴权失败，请检查 {key_variable}。") from error
    except APITimeoutError as error:
        raise ValueError("模型 API 请求超时，请稍后重新运行 plan。") from error
    except APIConnectionError as error:
        raise ValueError("无法连接模型 API，请检查网络和接口地址。") from error
    except APIStatusError as error:
        raise ValueError(f"模型 API 请求失败（HTTP {error.status_code}），请检查接口地址、模型权限和账户配额。") from error

    if not isinstance(content, str) or not content.strip():
        raise ValueError("模型没有返回分镜 JSON。")
    content = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        content = fenced.group(1)
    try:
        storyboard = Storyboard.model_validate_json(content)
    except ValidationError as error:
        raise ValueError(f"模型返回的 JSON 未通过分镜校验。\n{error}") from error
    if not storyboard.character.description or any(not shot.description for shot in storyboard.shots):
        raise ValueError("模型返回的分镜缺少主角或镜头的 description。")
    print(f"已通过模型 {response_model} 拆分剧本（{api_mode}）")
    return storyboard


def plan(script, *, offline=False):
    script_text = script.read_text(encoding="utf-8-sig").strip()
    if not script_text:
        raise ValueError("剧本文件为空")
    if offline:
        storyboard = plan_offline(script_text)
        print("使用本地关键词规则拆分剧本")
    else:
        storyboard = plan_with_llm(script_text)
    OUTPUT.mkdir(exist_ok=True)
    PLAN.write_text(storyboard.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    render_reference(storyboard.character, OUTPUT / storyboard.character.reference)
    print(f"分镜已写入 {PLAN}")


def open_database():
    OUTPUT.mkdir(exist_ok=True)
    db = sqlite3.connect(OUTPUT / "workflow.sqlite3")
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, check_enabled INTEGER NOT NULL, storyboard TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shots (
            run_id TEXT REFERENCES runs(id), shot_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending', attempt INTEGER NOT NULL DEFAULT 0,
            clip TEXT, reason TEXT, PRIMARY KEY(run_id, shot_id)
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, run_id TEXT REFERENCES runs(id), shot_id TEXT, attempt INTEGER,
            time_utc TEXT, tool TEXT, details TEXT
        );
    """)
    return db


def record(db, run_id, shot_id, attempt, tool, details, *, status=None, clip=None, reason=None):
    with db:
        if status is not None:
            db.execute("""
                UPDATE shots SET status=?, attempt=?, clip=?, reason=? WHERE run_id=? AND shot_id=?
            """, (status, attempt, clip, reason, run_id, shot_id))
        db.execute("""
            INSERT INTO events(run_id, shot_id, attempt, time_utc, tool, details) VALUES (?, ?, ?, ?, ?, ?)
        """, (run_id, shot_id, attempt, datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
              tool, json.dumps(details, ensure_ascii=False)))
    print(f"[{run_id}] {shot_id or 'film'} #{attempt or '-'} {tool}"
          f"{' → ' + status if status else ''}{' / ' + reason if reason else ''}")


def get_run(db, run_id):
    row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise ValueError(f"找不到运行 {run_id}，请先执行 run")
    return Storyboard.model_validate_json(row["storyboard"]), bool(row["check_enabled"])


def prepare_run(db, run_id, without_check):
    active = db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone()
    if active:
        storyboard, check_enabled = get_run(db, run_id)
        if without_check and check_enabled:
            raise ValueError("已有运行启用了自检。请换一个运行名称来关闭自检")
        return storyboard, check_enabled
    if not PLAN.exists():
        plan(ROOT / "story.txt", offline=True)
    storyboard = Storyboard.model_validate_json(PLAN.read_text(encoding="utf-8-sig"))
    with db:
        db.execute("INSERT INTO runs VALUES (?, ?, ?)", (run_id, not without_check, storyboard.model_dump_json()))
        db.executemany("INSERT INTO shots(run_id, shot_id) VALUES (?, ?)",
                       [(run_id, shot.id) for shot in storyboard.shots])
    return storyboard, not without_check


def poll_video(shot_id, attempt, poll_number):
    if shot_id == "S03" and attempt == 1 and poll_number == 1:
        raise TimeoutError("模拟查询超时")
    return "queued" if poll_number == 1 else "ready"


def generate_video(db, run_id, shot, character, attempt, path):
    # A local stand-in for a provider's submit, poll and download API.
    job_id = f"{run_id}-{shot.id}-{attempt}"
    record(db, run_id, shot.id, attempt, "submit_video",
           {"job_id": job_id, "model": "local-renderer", "shot": shot.model_dump(),
            "character": character.model_dump()}, status="generating")
    for poll_number in range(1, 4):
        try:
            progress = poll_video(shot.id, attempt, poll_number)
        except TimeoutError:
            record(db, run_id, shot.id, attempt, "retry_poll",
                   {"job_id": job_id, "label": "api_timeout", "poll": poll_number})
            continue
        record(db, run_id, shot.id, attempt, "poll_video",
               {"job_id": job_id, "progress": progress, "poll": poll_number})
        if progress == "ready":
            break
    else:
        raise TimeoutError(f"job {job_id} polling exhausted")
    started = perf_counter()
    media = render_shot(shot, character, attempt, path)
    record(db, run_id, shot.id, attempt, "download_video",
           {"job_id": job_id, "elapsed_ms": round((perf_counter() - started) * 1000),
            "cost_cny": 0, **media}, status="generated", clip=relative(path))


def relative(path):
    return path.relative_to(ROOT).as_posix()


def shot_rows(db, run_id):
    return db.execute("SELECT * FROM shots WHERE run_id=? ORDER BY shot_id", (run_id,)).fetchall()


def process_shot(db, run_id, shot, character, check_enabled, max_attempts, previous_attempt):
    folder = OUTPUT / run_id / "clips"
    folder.mkdir(parents=True, exist_ok=True)
    for attempt in range(previous_attempt + 1, previous_attempt + max_attempts + 1):
        path = folder / f"{shot.id}-attempt-{attempt}.mp4"
        try:
            generate_video(db, run_id, shot, character, attempt, path)
            if check_enabled:
                result = check_keyframe(shot, character, path)
                result["keyframe"] = relative(Path(result["keyframe"]))
                reason = " / ".join(result["reasons"])
                record(db, run_id, shot.id, attempt, "check_keyframe", result,
                       status="accepted" if result["passed"] else "rejected",
                       clip=relative(path), reason=reason or None)
                if not result["passed"]:
                    if attempt < previous_attempt + max_attempts:
                        record(db, run_id, shot.id, attempt, "retry_shot",
                               {"label": "appearance_mismatch", "next_attempt": attempt + 1})
                    continue
            record(db, run_id, shot.id, attempt, "complete_shot",
                   {"clip": relative(path)}, status="succeeded", clip=relative(path))
            return
        except OSError as error:
            label = "api_timeout" if isinstance(error, TimeoutError) else "media_error"
            record(db, run_id, shot.id, attempt, "technical_failure",
                   {"label": label}, status="failed", reason=str(error))
            return


def event_lines(db, run_id):
    rows = db.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))
    for row in rows:
        event = dict(row)
        event["details"] = json.loads(event["details"])
        yield json.dumps(event, ensure_ascii=False)


def finish(db, run_id, storyboard):
    rows = shot_rows(db, run_id)
    folder = OUTPUT / run_id
    ready = all(row["status"] == "succeeded" for row in rows)
    if ready:
        film = folder / "film.mp4"
        clips = [ROOT / row["clip"] for row in rows]
        try:
            assemble(storyboard.shots, clips, film)
        except OSError as error:
            record(db, run_id, None, None, "assemble_failed", {"reason": str(error)})
            ready = False
        else:
            record(db, run_id, None, None, "assemble",
                   {"clips": [row["clip"] for row in rows], "film": relative(film),
                    "resolution": "640x360", "fps": 24,
                    "seconds": sum(shot.seconds for shot in storyboard.shots)})
            print(f"成片 {film}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "trace.jsonl").write_text("\n".join(event_lines(db, run_id)) + "\n", encoding="utf-8")
    if not ready:
        print("本次运行未完成，可用 status 查看各镜头状态。")
    return 0 if ready else 1


def run_id_arg(value):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value) or value in {"con", "nul", "prn", "aux"}:
        raise argparse.ArgumentTypeError("运行名称请使用小写字母开头的字母、数字或连字符")
    return value


def main():
    cli = argparse.ArgumentParser(description="分镜视频工作流演示")
    commands = cli.add_subparsers(dest="command", required=True)
    plan_cli = commands.add_parser("plan", help=f"从剧本提取主角并拆成 1 到 {MAX_SHOTS} 个镜头")
    plan_cli.add_argument("--script", type=Path, default=ROOT / "story.txt")
    plan_cli.add_argument("--offline", action="store_true", help="使用本地关键词规则")
    run_cli = commands.add_parser("run")
    run_cli.add_argument("run_id", type=run_id_arg)
    run_cli.add_argument("--without-check", action="store_true")
    run_cli.add_argument("--attempts-per-shot", type=int, choices=(1, 2), default=2)
    for command in ("status", "trace"):
        commands.add_parser(command).add_argument("run_id", type=run_id_arg)
    retry_cli = commands.add_parser("retry")
    retry_cli.add_argument("run_id", type=run_id_arg)
    retry_cli.add_argument("shot_id", metavar="SHOT_ID")
    args = cli.parse_args()
    try:
        if args.command == "plan":
            plan(args.script, offline=args.offline)
            return 0
        with closing(open_database()) as db:
            if args.command == "run":
                storyboard, check_enabled = prepare_run(db, args.run_id, args.without_check)
                for shot, row in zip(storyboard.shots, shot_rows(db, args.run_id)):
                    if row["status"] != "succeeded":
                        process_shot(db, args.run_id, shot, storyboard.character, check_enabled,
                                     args.attempts_per_shot, row["attempt"])
                return finish(db, args.run_id, storyboard)
            storyboard, check_enabled = get_run(db, args.run_id)
            rows = shot_rows(db, args.run_id)
            if args.command == "status":
                print(f"自检 {'开启' if check_enabled else '关闭'}")
                for row in rows:
                    print(f"{row['shot_id']}  {row['status']}  尝试 {row['attempt']} 次"
                          f"{'  ' + row['reason'] if row['reason'] else ''}")
            elif args.command == "trace":
                for line in event_lines(db, args.run_id):
                    print(line)
            elif args.command == "retry":
                for shot, row in zip(storyboard.shots, rows):
                    if shot.id == args.shot_id:
                        if row["status"] == "succeeded":
                            raise ValueError(f"{shot.id} 已通过")
                        process_shot(db, args.run_id, shot, storyboard.character, check_enabled, 1, row["attempt"])
                        return finish(db, args.run_id, storyboard)
                available_ids = "、".join(shot.id for shot in storyboard.shots)
                raise ValueError(f"运行 {args.run_id} 中没有镜头 {args.shot_id}。可选镜头：{available_ids}")
    except (ValueError, OSError) as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
