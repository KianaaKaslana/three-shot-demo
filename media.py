import math
import subprocess
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont


SIZE = (640, 360)
INK = "#101827"
PAPER = "#F8FAFC"
SCENES = {
    "living_room": ("LIVING ROOM", "#292544", "#514466"),
    "street": ("CITY STREET", "#283047", "#485978"),
    "park": ("CITY PARK", "#1F403C", "#3A6457"),
}
ACTIONS = {"raise_cup": "Raise a cup", "walk": "Take a walk", "wave": "Wave hello"}
FONTS = {size: ImageFont.load_default(size=size) for size in (13, 20)}


@lru_cache(maxsize=2)
def character_label_font(ascii_only):
    if not ascii_only:
        for font_name in ("msyh.ttc", "NotoSansCJK-Regular.ttc", "PingFang.ttc"):
            try:
                return ImageFont.truetype(font_name, size=13)
            except OSError:
                continue
    return FONTS[13]


def ffmpeg(*args, data=None):
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
         "-y", *map(str, args)],
        input=data, capture_output=True, check=False,
    )
    if result.returncode:
        raise OSError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout


def draw_character(draw, x, y, body, scarf, action, phase):
    lift = math.sin(math.pi * phase)
    walk = math.sin(math.tau * phase * 2) if action == "walk" else 0
    draw.ellipse((x - 61, y + 88, x + 61, y + 104), fill="#20283C")
    for sign in (-1, 1):
        leg = x + 23 * sign
        foot = leg + int(14 * walk * sign)
        draw.line((leg, y + 59, foot, y + 90), fill=INK, width=13)
        draw.rounded_rectangle((foot - 12, y + 86, foot + 12, y + 96), 4, fill=INK)
    draw.line((x - 39, y + 26, x - 55, y + 56), fill=INK, width=13)
    hand_y = y + 55
    if action == "raise_cup":
        hand_y -= int(61 * lift)
    if action == "wave":
        hand_y -= int(lift * (81 + 13 * math.sin(math.tau * phase * 3)))
    draw.line((x + 39, y + 27, x + 62, hand_y), fill=INK, width=13)
    draw.ellipse((x + 54, hand_y - 8, x + 70, hand_y + 8), fill=body, outline=INK, width=3)
    if action == "raise_cup":
        draw.rounded_rectangle((x + 58, hand_y - 23, x + 76, hand_y + 1), 4, fill=PAPER)
        draw.arc((x + 69, hand_y - 19, x + 84, hand_y - 4), -90, 90, fill=PAPER, width=3)
    draw.rounded_rectangle((x - 42, y + 12, x + 42, y + 70), 15, fill=body, outline=INK, width=4)
    draw.ellipse((x - 5, y + 41, x + 5, y + 51), fill=PAPER)
    draw.line((x, y - 45, x, y - 62), fill=INK, width=4)
    draw.ellipse((x - 5, y - 67, x + 5, y - 57), fill=scarf)
    draw.rounded_rectangle((x - 48, y - 49, x + 48, y + 11), 17, fill=body, outline=INK, width=4)
    draw.rounded_rectangle((x - 34, y - 35, x + 34, y - 3), 10, fill=INK)
    for offset in (-16, 16):
        draw.ellipse((x + offset - 4, y - 22, x + offset + 4, y - 14), fill=PAPER)
    draw.rounded_rectangle((x - 35, y + 7, x + 35, y + 20), 5, fill=scarf, outline=INK, width=2)
    draw.rounded_rectangle((x + 23, y + 16, x + 40, y + 36), 4, fill=scarf, outline=INK, width=2)


def make_frame(shot, name, body, scarf, phase):
    place, wall, floor = SCENES[shot.scene]
    frame = Image.new("RGB", SIZE, wall)
    draw = ImageDraw.Draw(frame)
    draw.rectangle((0, 236, 640, 360), fill=floor)
    if shot.scene == "living_room":
        draw.rounded_rectangle((413, 58, 554, 190), 15, fill="#9385A8")
        draw.rectangle((425, 72, 542, 177), fill="#CFBBD2")
        draw.line((484, 72, 484, 177), fill=wall, width=6)
        draw.line((425, 124, 542, 124), fill=wall, width=6)
    elif shot.scene == "street":
        for x, height in ((8, 97), (88, 145), (414, 124), (484, 160), (562, 115)):
            draw.rectangle((x, 236 - height, x + 57, 236), fill="#3D4760")
            for row in range(250 - height, 220, 22):
                draw.rectangle((x + 10, row, x + 20, row + 7), fill="#8C91A4")
                draw.rectangle((x + 33, row, x + 43, row + 7), fill="#8C91A4")
    elif shot.scene == "park":
        for x, y in ((125, 174), (445, 182), (532, 154), (587, 182)):
            draw.rectangle((x - 5, y, x + 5, 242), fill="#827264")
            draw.ellipse((x - 29, y - 49, x + 29, y + 16), fill="#64957A")
    position = int(219 + 175 * phase) if shot.action == "walk" else 320
    draw_character(draw, position, 165, body, scarf, shot.action, phase)
    draw.rounded_rectangle((24, 24, 223, 78), radius=12, fill=INK)
    draw.text((38, 33), f"{shot.id}   /   {place}", fill="#BFCADC", font=FONTS[13])
    draw.text((38, 50), ACTIONS[shot.action], fill=PAPER, font=FONTS[20])
    draw.text((25, 320), name, fill=PAPER, font=character_label_font(name.isascii()))
    draw.rounded_rectangle((25, 343, 615, 346), radius=2, fill="#98A4AC")
    draw.rounded_rectangle((25, 343, 28 + int(587 * phase), 346), radius=2, fill=PAPER)
    return frame


def render_reference(character, path):
    frame = Image.new("RGB", (360, 255), "#292544")
    draw = ImageDraw.Draw(frame)
    draw.text((20, 15), f"{character.name}  /  CHARACTER REFERENCE", fill=PAPER,
              font=character_label_font(character.name.isascii()))
    draw_character(draw, 180, 129, character.body, character.scarf, "", 0)
    frame.save(path)


def render_shot(shot, character, attempt, path):
    body = "#E55867" if shot.id == "S02" and attempt == 1 else character.body
    width, height, fps = {
        "living_room": (640, 360, 15), "street": (480, 270, 12), "park": (768, 432, 20),
    }[shot.scene]
    frame_count = round(fps * (shot.seconds + 0.25))
    frames = bytearray()
    for index in range(frame_count):
        phase = min(1, index / (fps * shot.seconds))
        frame = make_frame(shot, character.name, body, character.scarf, phase)
        frames.extend(frame.resize((width, height), Image.Resampling.BILINEAR).tobytes())
    ffmpeg("-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
           "-framerate", fps, "-i", "pipe:0", "-an", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", path, data=frames)
    return {"resolution": f"{width}x{height}", "fps": fps, "raw_seconds": frame_count / fps}


def check_keyframe(shot, character, path):
    keyframe = path.with_suffix(".png")
    frame_bytes = ffmpeg("-ss", shot.seconds / 2, "-i", path,
                         "-frames:v", 1, "-c:v", "png", "-f", "image2pipe", "pipe:1")
    keyframe.write_bytes(frame_bytes)
    with Image.open(BytesIO(frame_bytes)) as frame:
        preview = frame.convert("RGB").resize((160, 90))
    colors = tuple(preview.get_flattened_data()) if hasattr(preview, "get_flattened_data") else tuple(preview.getdata())
    missing = []
    for label, color in (("body", character.body), ("scarf", character.scarf)):
        rgb = bytes.fromhex(color[1:])
        matches = sum(all(abs(actual - expected) <= 28 for actual, expected in zip(pixel, rgb))
                      for pixel in colors)
        if matches < 12:
            missing.append(f"{label} color {color} missing in keyframe")
    return {"passed": not missing, "reasons": missing, "keyframe": str(keyframe)}


def assemble(shots, clips, destination):
    inputs = [arg for clip in clips for arg in ("-i", clip)]
    filters = [
        f"[{index}:v]scale=640:360:force_original_aspect_ratio=decrease,"
        "pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p,"
        f"tpad=stop_mode=clone:stop_duration={shot.seconds},"
        f"trim=duration={shot.seconds},setpts=PTS-STARTPTS[v{index}]"
        for index, shot in enumerate(shots)
    ]
    streams = "".join(f"[v{index}]" for index in range(len(shots)))
    filters.append(f"{streams}concat=n={len(shots)}:v=1:a=0[out]")
    temporary = Path(destination).with_suffix(".tmp.mp4")
    ffmpeg(*inputs, "-filter_complex_threads", 1, "-filter_complex", ";".join(filters),
           "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", temporary)
    temporary.replace(destination)
