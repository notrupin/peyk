"""Local media inspection helpers for Shad upload payloads (image, audio, video, GIF)."""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from typing import Any

try:
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
except Exception:
    GdkPixbuf = None  # type: ignore[assignment]

_GIF_EXTS = frozenset({"gif"})
_IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tiff", "tif"})
_VIDEO_EXTS = frozenset({"mp4", "mkv", "mov", "webm", "avi", "m4v", "3gp", "flv", "wmv"})
_AUDIO_EXTS = frozenset({"ogg", "oga", "opus", "mp3", "wav", "flac", "m4a", "aac", "wma", "amr", "mka"})

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def classify_media_kind(path: Path) -> str:
    """Return candidate Shad `file_inline.type` (`Gif`, `Image`, `Video`, `Music`, or `File`)."""
    ext = path.suffix.lstrip(".").lower()
    if ext in _GIF_EXTS:
        return "Gif"
    if ext in _IMAGE_EXTS:
        return "Image"
    if ext in _VIDEO_EXTS:
        return "Video"
    if ext in _AUDIO_EXTS:
        return "Music"

    guessed_mime, _ = mimetypes.guess_type(path.name)
    if guessed_mime:
        if guessed_mime == "image/gif":
            return "Gif"
        if guessed_mime.startswith("image/") and "svg" not in guessed_mime:
            return "Image"
        if guessed_mime.startswith("video/"):
            return "Video"
        if guessed_mime.startswith("audio/"):
            return "Music"
    return "File"


def extract_image_meta(path: Path, max_side: int = 90) -> tuple[int, int, str]:
    """Return `(width, height, base64_jpeg_thumb)` for image/GIF files via GdkPixbuf."""
    if GdkPixbuf is None:
        return 0, 0, ""
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
        if pb is None:
            return 0, 0, ""
        w = int(pb.get_width())
        h = int(pb.get_height())
        if w <= 0 or h <= 0:
            return 0, 0, ""
        if w > max_side or h > max_side:
            scale = max_side / max(w, h)
            tw = max(1, int(round(w * scale)))
            th = max(1, int(round(h * scale)))
            thumb_pb = pb.scale_simple(tw, th, GdkPixbuf.InterpType.BILINEAR)
        else:
            thumb_pb = pb
        thumb_b64 = ""
        if thumb_pb is not None:
            ok, buf = thumb_pb.save_to_bufferv("jpeg", ["quality"], ["55"])
            if ok and buf:
                thumb_b64 = base64.b64encode(buf).decode("ascii")
        return w, h, thumb_b64
    except Exception:
        return 0, 0, ""


def make_jpeg_thumb_bytes(path: Path, *, max_dim: int = 160, quality: int = 75) -> bytes:
    """Scale an image to a JPEG thumbnail byte buffer."""
    if GdkPixbuf is None:
        return b""
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), max_dim, max_dim, True)
        if pb is None:
            return b""
        ok, buf = pb.save_to_bufferv("jpeg", ["quality"], [str(quality)])
        return bytes(buf) if ok and buf else b""
    except Exception:
        return b""


def _probe_gst(path: Path) -> tuple[int, str, int, int] | None:
    """Inspect duration (ms), artist tag, and video dimensions via GstPbutils.Discoverer."""
    try:
        import gi

        gi.require_version("Gst", "1.0")
        gi.require_version("GstPbutils", "1.0")
        from gi.repository import Gst, GstPbutils
    except Exception:
        return None

    try:
        ok, _ = Gst.init_check(None)
        if not ok:
            return None
        disc = GstPbutils.Discoverer.new(5 * Gst.SECOND)
        info = disc.discover_uri(path.resolve().as_uri())
        raw_dur = info.get_duration()
        dur_ms = int(raw_dur // Gst.MSECOND) if raw_dur and raw_dur != Gst.CLOCK_TIME_NONE else 0

        artist = ""
        for st in info.get_audio_streams():
            tags = st.get_tags()
            if tags is None:
                continue
            has_val, val = tags.get_string(Gst.TAG_ARTIST)
            if has_val and val and val.strip():
                artist = val.strip()
                break

        vw, vh = 0, 0
        vstreams = info.get_video_streams()
        if vstreams:
            vw = int(vstreams[0].get_width() or 0)
            vh = int(vstreams[0].get_height() or 0)
        return dur_ms, artist, vw, vh
    except Exception:
        return None


def _probe_ffprobe(path: Path) -> tuple[int, str, int, int] | None:
    """Inspect duration (ms), artist tag, and video dimensions via `ffprobe` if installed."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode != 0 or not res.stdout:
            return None
        payload: dict[str, Any] = json.loads(res.stdout)
    except Exception:
        return None

    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []

    dur_sec = 0.0
    for cand in [fmt.get("duration"), *(s.get("duration") for s in streams)]:
        try:
            val = float(cand)
            if val > 0:
                dur_sec = val
                break
        except (TypeError, ValueError):
            continue
    dur_ms = int(round(dur_sec * 1000)) if dur_sec > 0 else 0

    artist = ""
    for tag_holder in [fmt.get("tags"), *(s.get("tags") for s in streams)]:
        if not isinstance(tag_holder, dict):
            continue
        for key in ("artist", "ARTIST", "album_artist", "ALBUM_ARTIST", "performer"):
            val = str(tag_holder.get(key) or "").strip()
            if val:
                artist = val
                break
        if artist:
            break

    vw, vh = 0, 0
    for s in streams:
        if s.get("codec_type") == "video":
            try:
                vw = int(s.get("width") or 0)
                vh = int(s.get("height") or 0)
            except (TypeError, ValueError):
                vw, vh = 0, 0
            if vw > 0 and vh > 0:
                break

    return dur_ms, artist, vw, vh


def _probe_wav_duration_ms(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            hdr = fh.read(12)
            if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
                return 0
            byte_rate = 0
            data_size = 0
            while True:
                chunk_hdr = fh.read(8)
                if len(chunk_hdr) < 8:
                    break
                cid = chunk_hdr[:4]
                csize = struct.unpack("<I", chunk_hdr[4:8])[0]
                if cid == b"fmt " and csize >= 16:
                    fmt_bytes = fh.read(csize)
                    byte_rate = struct.unpack("<I", fmt_bytes[8:12])[0]
                elif cid == b"data":
                    data_size = csize
                    break
                else:
                    fh.seek(csize + (csize & 1), 1)
                    continue
                if csize & 1:
                    fh.seek(1, 1)
            if byte_rate > 0 and data_size > 0:
                return max(1, int(round(data_size * 1000.0 / byte_rate)))
    except OSError:
        return 0
    return 0


def _probe_ogg_duration_ms(path: Path) -> int:
    """Compute OGG (Opus/Vorbis/Speex) duration from first codec header & final page granule."""
    try:
        size = path.stat().st_size
        if size < 32:
            return 0
        with path.open("rb") as fh:
            head = fh.read(min(size, 8192))
            if not head.startswith(b"OggS"):
                return 0
            tail_start = max(0, size - 65536)
            fh.seek(tail_start)
            tail = fh.read()
    except OSError:
        return 0

    sample_rate = 0
    pre_skip = 0
    idx = head.find(b"OpusHead")
    if idx != -1 and idx + 12 <= len(head):
        sample_rate = 48000
        pre_skip = struct.unpack("<H", head[idx + 10 : idx + 12])[0]
    else:
        idx = head.find(b"\x01vorbis")
        if idx != -1 and idx + 16 <= len(head):
            sample_rate = struct.unpack("<I", head[idx + 12 : idx + 16])[0]
        else:
            idx = head.find(b"Speex   ")
            if idx != -1 and idx + 40 <= len(head):
                sample_rate = struct.unpack("<i", head[idx + 36 : idx + 40])[0]

    if sample_rate <= 0:
        return 0

    search_end = len(tail)
    while search_end > 27:
        pos = tail.rfind(b"OggS", 0, search_end)
        if pos == -1:
            break
        if pos + 27 <= len(tail) and tail[pos + 4] == 0:
            segs = tail[pos + 26]
            if pos + 27 + segs <= len(tail):
                granule = struct.unpack("<q", tail[pos + 6 : pos + 14])[0]
                if granule > 0:
                    samples = max(1, granule - pre_skip)
                    return max(1, int(round(samples * 1000.0 / sample_rate)))
        search_end = pos
    return 0


def _probe_gif_duration_ms(path: Path) -> int:
    """Sum Graphics Control Extension frame delays for animated GIFs (`0` if single-frame)."""
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return 0

    pos = 13
    packed = data[10]
    if packed & 0x80:
        pos += 3 * (1 << ((packed & 0x07) + 1))

    frames = 0
    total_ms = 0
    pending_delay_ms = 0
    length = len(data)

    while pos < length:
        intro = data[pos]
        pos += 1
        if intro == 0x3B:  # Trailer
            break
        if intro == 0x21:  # Extension
            if pos >= length:
                break
            label = data[pos]
            pos += 1
            if label == 0xF9 and pos + 5 <= length:
                blk_size = data[pos]
                if blk_size >= 4:
                    delay_cs = struct.unpack("<H", data[pos + 2 : pos + 4])[0]
                    pending_delay_ms = (delay_cs if delay_cs >= 2 else 10) * 10
            while pos < length:
                sz = data[pos]
                pos += 1
                if sz == 0:
                    break
                pos += sz
        elif intro == 0x2C:  # Image Descriptor
            if pos + 9 > length:
                break
            img_packed = data[pos + 8]
            pos += 9
            if img_packed & 0x80:
                pos += 3 * (1 << ((img_packed & 0x07) + 1))
            if pos >= length:
                break
            pos += 1  # LZW minimum code size
            while pos < length:
                sz = data[pos]
                pos += 1
                if sz == 0:
                    break
                pos += sz
            frames += 1
            total_ms += pending_delay_ms or 100
            pending_delay_ms = 0
        else:
            break

    return total_ms if frames >= 2 else 0


def extract_audio_meta(path: Path) -> tuple[int, str]:
    """Extract `(duration_ms, artist)` for audio files cleanly across backends."""
    for probe in (_probe_gst, _probe_ffprobe):
        res = probe(path)
        if res is not None and res[0] > 0:
            return res[0], res[1]

    ext = path.suffix.lstrip(".").lower()
    if ext == "wav":
        return _probe_wav_duration_ms(path), ""
    if ext in ("ogg", "oga", "opus"):
        return _probe_ogg_duration_ms(path), ""
    return 0, ""


def extract_video_thumb_b64(path: Path, max_side: int = 90) -> str:
    """Extract a compact base64 JPEG first-frame thumbnail for a video file."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return ""
    try:
        res = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-y",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({max_side},iw)':-2",
                "-q:v",
                "6",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            capture_output=True,
            timeout=6,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode == 0 and res.stdout:
            return base64.b64encode(res.stdout).decode("ascii")
    except Exception:
        pass
    return ""


def extract_video_meta(path: Path) -> tuple[int, int, int, str]:
    """Return `(width, height, duration_ms, thumb_inline)` for a video file."""
    vw, vh, dur_ms = 0, 0, 0
    for probe in (_probe_gst, _probe_ffprobe):
        res = probe(path)
        if res is not None and res[0] > 0 and res[2] > 0 and res[3] > 0:
            dur_ms, _artist, vw, vh = res
            break
    if dur_ms <= 0 or vw <= 0 or vh <= 0:
        return 0, 0, 0, ""
    thumb_b64 = extract_video_thumb_b64(path)
    return vw, vh, dur_ms, thumb_b64


def extract_gif_duration_ms(path: Path) -> int:
    """Return total GIF animation duration in ms (`0` for static/single-frame GIFs)."""
    dur_ms = _probe_gif_duration_ms(path)
    if dur_ms > 0:
        return dur_ms
    for probe in (_probe_gst, _probe_ffprobe):
        res = probe(path)
        if res is not None and res[0] > 0:
            return res[0]
    return 0
