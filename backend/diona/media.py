"""Creative production: FFmpeg rendering plus replaceable image / speech providers."""
import base64
import shutil
import subprocess
import tempfile
import textwrap
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from .config import get_settings
from .integrations.base import call
from .models import Asset, Content, Usage
from .security import sign

SIZES = {"reel": (1080, 1920), "story": (1080, 1920), "short": (1080, 1920), "video": (1920, 1080),
         "carousel": (1080, 1350), "post": (1080, 1350)}


def media_root() -> Path:
    root = Path(get_settings().data_dir).resolve() / "media"
    root.mkdir(parents=True, exist_ok=True)
    return root


def public_url(path: str) -> str:
    """Time-limited URL a platform can fetch: S3 if configured, otherwise signed by this app."""
    s = get_settings()
    name = Path(path).name
    if s.s3_bucket:
        import boto3
        s3 = boto3.client("s3", endpoint_url=s.s3_endpoint_url or None, region_name=s.s3_region or None)
        s3.upload_file(path, s.s3_bucket, f"media/{name}")
        return s3.generate_presigned_url("get_object", Params={"Bucket": s.s3_bucket, "Key": f"media/{name}"},
                                         ExpiresIn=3600)
    return f"{s.public_base_url}/api/media/{name}?token={sign({'f': name}, 3600, 'media')}"


def _run(args: list[str]):
    proc = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-nostdin", *args],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-500:]}")


def _caption_filter(tmp: Path, index: int, caption: str, width: int) -> str:
    if not caption:
        return ""
    size = width // 18
    textfile = tmp / f"c{index}.txt"  # textfile avoids filter-string injection
    textfile.write_text("\n".join(textwrap.wrap(caption, 28)))
    return (f",drawtext=fontfile={get_settings().font_file}:textfile={textfile}:expansion=none:"
            f"fontsize={size}:fontcolor=white:line_spacing=14:box=1:boxcolor=black@0.45:boxborderw=28:"
            f"x=(w-text_w)/2:y=h-text_h-h/8")


def tts(db: Session, text: str, out: Path) -> bool:
    s = get_settings()
    if not (s.openai_api_key and s.openai_tts_model and text.strip()):
        return False
    r = call("POST", "https://api.openai.com/v1/audio/speech",
             headers={"Authorization": f"Bearer {s.openai_api_key}"},
             json={"model": s.openai_tts_model, "voice": s.openai_tts_voice, "input": text})
    out.write_bytes(r.content)
    db.add(Usage(agent="PIXEL", provider="openai", model=s.openai_tts_model, cost_usd=s.tts_cost_usd))
    return True


def generate_image(db: Session, prompt: str) -> Asset:
    """Generated images start unapproved: the founder confirms them before use."""
    s = get_settings()
    if s.openai_api_key and s.openai_image_model:
        r = call("POST", "https://api.openai.com/v1/images/generations",
                 headers={"Authorization": f"Bearer {s.openai_api_key}"},
                 json={"model": s.openai_image_model, "prompt": prompt, "size": "1024x1536"})
        data, provider, model = base64.b64decode(r.json()["data"][0]["b64_json"]), "openai", s.openai_image_model
    elif s.fal_api_key and s.fal_image_model:
        r = call("POST", f"https://fal.run/{s.fal_image_model}",
                 headers={"Authorization": f"Key {s.fal_api_key}"}, json={"prompt": prompt})
        data = call("GET", r.json()["images"][0]["url"]).content
        provider, model = "fal", s.fal_image_model
    else:
        raise LookupError("no image generation provider is configured")
    path = media_root() / f"{uuid.uuid4().hex}.png"
    path.write_bytes(data)
    asset = Asset(filename=prompt[:100], path=str(path), kind="image", rights=f"AI generated ({provider})")
    db.add(asset)
    db.add(Usage(agent="PIXEL", provider=provider, model=model, cost_usd=s.image_cost_usd))
    db.flush()
    return asset


def render(db: Session, content: Content) -> list[str]:
    if content.format == "text":
        return []
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is not installed")
    if not content.scenes:
        raise ValueError("content has no scenes")
    width, height = SIZES[content.format]
    fit = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
           f"setsar=1")
    is_video = content.format in ("reel", "story", "short", "video")
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        outputs, segments, srt, clock = [], [], [], 0.0
        for i, scene in enumerate(content.scenes[:10]):
            asset = db.get(Asset, scene["asset_id"]) if scene.get("asset_id") else None
            if scene.get("asset_id") and (not asset or not asset.approved):
                raise ValueError(f"asset {scene.get('asset_id')} is not approved for use")
            seconds = max(1.0, min(float(scene.get("seconds") or 3), 15))
            caption = scene.get("caption", "")
            if asset and asset.kind == "video":
                source = ["-t", str(seconds), "-i", asset.path]
            elif asset:
                source = ["-loop", "1", "-t", str(seconds), "-i", asset.path]
            else:  # typographic card in brand dark
                source = ["-f", "lavfi", "-t", str(seconds), "-i", f"color=c=0x14101f:s={width}x{height}"]
            vf = fit + _caption_filter(tmp, i, caption, width)
            if not is_video:
                out = media_root() / f"{uuid.uuid4().hex}.jpg"
                _run([*source, "-vf", vf, "-frames:v", "1", "-q:v", "2", str(out)])
                outputs.append(str(out))
                if content.format == "post":
                    break
                continue
            voice = tmp / f"v{i}.mp3"
            if tts(db, scene.get("voiceover", ""), voice):
                audio = ["-i", str(voice)]
            else:
                audio = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
            segment = tmp / f"s{i}.mp4"
            _run([*source, *audio, "-map", "0:v", "-map", "1:a", "-vf", f"{vf},fps=30,format=yuv420p",
                  "-af", "apad", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-ar", "44100",
                  "-ac", "2", "-t", str(seconds), str(segment)])
            segments.append(segment)
            if caption:
                stamp = lambda t: f"00:{int(t // 60):02}:{int(t % 60):02},{int(t * 1000 % 1000):03}"
                srt.append(f"{len(srt) + 1}\n{stamp(clock)} --> {stamp(clock + seconds)}\n{caption}\n")
            clock += seconds
        if is_video:
            listing = tmp / "list.txt"
            listing.write_text("".join(f"file '{s}'\n" for s in segments))
            out = media_root() / f"{uuid.uuid4().hex}.mp4"
            _run(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out)])
            out.with_suffix(".srt").write_text("\n".join(srt))
            outputs = [str(out)]
    content.files, content.status = outputs, "rendered"
    return outputs
