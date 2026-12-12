import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from flask import Flask, request, jsonify, send_file, after_this_request
from flask_cors import CORS
from werkzeug.utils import secure_filename
import imageio_ffmpeg

app = Flask(__name__)

# ==============================================================================
# SECURITY CONFIG: ONLY ALLOW REQUESTS FROM THIS FRONTEND WEBSITE
# ==============================================================================
ALLOWED_ORIGIN = "https://max-tiktok-video-upload-4k.onrender.com"

# Maximum upload limit (e.g., 250 MB for Render free-tier stability)
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024

ALLOWED_EXTENSIONS = {"mp4", "mov", "mkv", "m4v", "webm"}

# Strict CORS policy allowing ONLY your frontend domain
CORS(
    app,
    resources={
        r"/*": {
            "origins": [ALLOWED_ORIGIN],
            "methods": ["GET", "POST", "OPTIONS"],
            "allow_headers": ["Content-Type", "Authorization"],
        }
    },
)


def get_ffmpeg_binary() -> str:
    """Use system ffmpeg (preinstalled on Render native Python) or fallback to imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def is_allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def is_request_from_allowed_website() -> bool:
    """Strictly verify Origin or Referer header matches ALLOWED_ORIGIN."""
    origin = (request.headers.get("Origin") or "").rstrip("/")
    referer = request.headers.get("Referer") or ""

    if origin:
        return origin == ALLOWED_ORIGIN
    if referer:
        return referer.startswith(ALLOWED_ORIGIN + "/") or referer == ALLOWED_ORIGIN
    return False


@app.before_request
def enforce_frontend_only():
    # Allow Render's internal health-check probe on GET / (when no Origin/Referer is sent)
    if request.path == "/" and request.method == "GET":
        origin = request.headers.get("Origin")
        referer = request.headers.get("Referer")
        if not origin and not referer:
            return None  # Render internal health check

    # For all API calls and browser requests, enforce ALLOWED_ORIGIN strictly
    if not is_request_from_allowed_website():
        return (
            jsonify(
                {
                    "error": "Forbidden: This backend only accepts requests from "
                    + ALLOWED_ORIGIN
                }
            ),
            403,
        )


@app.errorhandler(413)
def file_too_large(_error):
    return jsonify({"error": "File is too large. Maximum supported size is 250 MB."}), 413


@app.route("/", methods=["GET"])
def health_check():
    return jsonify(
        {
            "status": "online",
            "service": "MAX VIDEO OPTIMIZER Backend",
            "allowed_origin": ALLOWED_ORIGIN,
        }
    ), 200


@app.route("/api/process", methods=["POST", "OPTIONS"])
def process_video():
    if request.method == "OPTIONS":
        return ("", 204)

    if "video" not in request.files:
        return jsonify({"error": "Missing 'video' file field in multipart/form-data."}), 400

    uploaded_file = request.files["video"]
    if not uploaded_file or uploaded_file.filename == "":
        return jsonify({"error": "No video file selected."}), 400

    safe_name = secure_filename(uploaded_file.filename) or "input_video.mp4"
    if not is_allowed_file(safe_name):
        return (
            jsonify(
                {
                    "error": "Unsupported file format. Allowed: MP4, MOV, MKV, M4V, WEBM."
                }
            ),
            400,
        )

    mode = (request.form.get("mode") or "original").strip().lower()
    resolution = (request.form.get("resolution") or "original").strip().lower()
    fps = (request.form.get("fps") or "original").strip().lower()
    codec = (request.form.get("codec") or "auto").strip().lower()
    bitrate = (request.form.get("bitrate") or "auto").strip()
    audio = (request.form.get("audio") or "copy").strip().lower()

    work_dir = tempfile.mkdtemp(prefix="max_opt_")
    input_path = os.path.join(work_dir, safe_name)
    output_path = os.path.join(work_dir, "MAX_Optimized_Video.mp4")

    @after_this_request
    def cleanup_temp_files(response):
        try:
            shutil.rmtree(work_dir, ignore_errors=True)
        except Exception:
            pass
        return response

    try:
        uploaded_file.save(input_path)
        if not os.path.exists(input_path) or os.path.getsize(input_path) == 0:
            return jsonify({"error": "Uploaded file is empty."}), 400

        ffmpeg_bin = get_ffmpeg_binary()
        ext = Path(safe_name).suffix.lower()

        if mode == "original":
            # Mode A: Preserve original stream without unnecessary re-encoding
            cmd = [
                ffmpeg_bin,
                "-y",
                "-i",
                input_path,
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                output_path,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)

            # Fallback if input container (e.g., MKV/WEBM with VP9/Opus) cannot stream-copy into MP4
            if proc.returncode != 0:
                fallback_cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    input_path,
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-threads",
                    "2",
                    "-movflags",
                    "+faststart",
                    output_path,
                ]
                proc = subprocess.run(
                    fallback_cmd, capture_output=True, text=True, timeout=240
                )

        elif mode == "smart":
            # Mode B: Smart Container Optimization (FastStart + clean metadata + genpts)
            if ext in {".mp4", ".mov", ".m4v"}:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-fflags",
                    "+genpts",
                    "-i",
                    input_path,
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    "-map_metadata",
                    "-1",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "copy",
                    "-movflags",
                    "+faststart",
                    output_path,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
                if proc.returncode != 0:
                    # Retry converting audio to AAC if audio codec wasn't MP4-compatible
                    cmd_aac = [
                        ffmpeg_bin,
                        "-y",
                        "-fflags",
                        "+genpts",
                        "-i",
                        input_path,
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a?",
                        "-map_metadata",
                        "-1",
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-movflags",
                        "+faststart",
                        output_path,
                    ]
                    proc = subprocess.run(
                        cmd_aac, capture_output=True, text=True, timeout=240
                    )
            else:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    input_path,
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    "-map_metadata",
                    "-1",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-threads",
                    "2",
                    "-movflags",
                    "+faststart",
                    output_path,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)

        else:
            # Mode C: Custom Export
            cmd = [ffmpeg_bin, "-y", "-i", input_path, "-map", "0:v:0", "-map", "0:a?"]

            needs_video_encode = (
                resolution != "original"
                or fps != "original"
                or codec != "auto"
                or bitrate != "auto"
            )

            vf_filters = []
            res_map = {"2160p": 3840, "1440p": 2560, "1080p": 1920, "720p": 1280}
            if resolution in res_map:
                long_side = res_map[resolution]
                vf_filters.append(
                    f"scale='if(gt(iw,ih),{long_side},-2)':'if(gt(iw,ih),-2,{long_side})'"
                )

            if vf_filters:
                cmd.extend(["-vf", ",".join(vf_filters)])

            if fps in {"60", "30", "24"}:
                cmd.extend(["-r", fps])

            if not needs_video_encode and ext in {".mp4", ".mov", ".m4v"}:
                cmd.extend(["-c:v", "copy"])
            else:
                if codec == "h265":
                    cmd.extend(["-c:v", "libx265", "-tag:v", "hvc1", "-preset", "veryfast"])
                elif codec == "vp9":
                    cmd.extend(["-c:v", "libvpx-vp9", "-deadline", "realtime"])
                else:
                    cmd.extend(["-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast"])

                cmd.extend(["-pix_fmt", "yuv420p"])

                if bitrate in {"25M", "18M", "12M", "8M"}:
                    cmd.extend(["-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate])
                else:
                    cmd.extend(["-crf", "18"])

            # Audio settings
            audio_map = {"aac_320": "320k", "aac_192": "192k", "aac_128": "128k"}
            if audio in audio_map:
                cmd.extend(["-c:a", "aac", "-b:a", audio_map[audio]])
            elif not needs_video_encode and ext in {".mp4", ".mov", ".m4v"}:
                cmd.extend(["-c:a", "copy"])
            else:
                cmd.extend(["-c:a", "aac", "-b:a", "192k"])

            cmd.extend(["-threads", "2", "-movflags", "+faststart", output_path])
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)

        if proc.returncode != 0 or not os.path.exists(output_path):
            err_msg = (proc.stderr or "FFmpeg processing failed.")[-350:]
            return jsonify({"error": f"Video processing error: {err_msg}"}), 500

        return send_file(
            output_path,
            mimetype="video/mp4",
            as_attachment=True,
            download_name="MAX_Optimized_Video.mp4",
        )

    except subprocess.TimeoutExpired:
        return jsonify({"error": "Processing timed out. Try a shorter video or Original/Smart mode."}), 504
    except Exception as exc:
        return jsonify({"error": f"Server error: {str(exc)}"}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
