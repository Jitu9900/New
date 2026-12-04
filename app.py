import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse, quote

from flask import Flask, Response, request, send_from_directory, stream_with_context

app = Flask(__name__)
BASE_URL = "https://bridgetosuccess.learncentre.tech/public/study_api_sprint13_security_promo/"
STUDYTREND_PROXY = "http://20.235.56.94:8080"
USER_ID = "12644"
YOUTUBE_API = "https://ytdownload-gamma-sage.vercel.app/api/video/download.py"
PDF_BASE = "https://bridgetosuccess.learncentre.tech/public/storage/pdf/"

def decode_query():
    raw = request.args.get("q", "")
    if not raw or len(raw) > 12000:
        return {}
    try:
        raw += "=" * ((4 - len(raw) % 4) % 4)
        return json.loads(base64.urlsafe_b64decode(raw.encode()).decode("utf-8"))
    except Exception:
        return {}

def wrapped(data):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"d": base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")}

def json_response(data, status=200):
    response = Response(json.dumps(wrapped(data), ensure_ascii=False), status=status, mimetype="application/json")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response

def api_call(fields):
    body = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL, data=body,
        headers={
            "User-Agent": "okhttp/5.3.2",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json"
        },
        method="POST"
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({
        "http": STUDYTREND_PROXY,
        "https": STUDYTREND_PROXY
    }))
    try:
        with opener.open(req, timeout=30) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            return {"success": 0, "error": "invalid_upstream_response"}
        return parsed
    except urllib.error.HTTPError as e:
        try:
            parsed = json.loads(e.read().decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {"success": 0, "error": "upstream_http_" + str(e.code)}
        except Exception:
            return {"success": 0, "error": "upstream_http_" + str(e.code)}
    except Exception as e:
        return {"success": 0, "error": "studytrend_request_failed: " + str(e)[:180]}

def youtube_id(value):
    s = str(value or "").strip()
    m = re.search(r"(?:youtube\.com/(?:[^/]+/.+/|(?:v|e(?:mbed)?)/|.*[?&]v=)|youtu\.be/)([^\"&?/\s]{11})", s, re.I)
    if m:
        return m.group(1)
    return s if re.fullmatch(r"[A-Za-z0-9_-]{11}", s) else None

def video_info(value):
    vid = youtube_id(value)
    if not vid:
        return None
    url = YOUTUBE_API + "?" + urllib.parse.urlencode({"url": "https://youtu.be/" + vid})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("streams"), list) else None
    except Exception:
        return None

def build_formats(data):
    streams = data.get("streams", [])
    audios = [s for s in streams if s.get("type") == "audio" and s.get("url")]
    best_audio = max(audios, key=lambda s: int(s.get("bitrate") or s.get("filesize") or 0), default=None)
    result = []
    for s in streams:
        if s.get("type") != "video" or not s.get("url") or not s.get("height"):
            continue
        muxed = bool(s.get("has_audio"))
        result.append({
            "fid": str(s.get("format_id") or ""),
            "h": int(s.get("height") or 0),
            "e": str(s.get("ext") or "mp4"),
            "fps": int(s.get("fps") or 0),
            "s": int(s.get("filesize") or 0),
            "a": bool(muxed or best_audio),
            "vUrl": s.get("url"),
            "aUrl": None if muxed else (best_audio.get("url") if best_audio else None)
        })
    return sorted(result, key=lambda f: f["h"], reverse=True)

def choose_stream(formats, quality):
    if not formats:
        return None
    ordered = sorted(formats, key=lambda f: f["h"])
    eligible = [f for f in ordered if f["h"] <= quality]
    return eligible[-1] if eligible else ordered[0]

def allowed_media_url(url):
    try:
        u = urlparse(url)
        return u.scheme == "https" and (
            u.hostname == "bridgetosuccess.learncentre.tech" or
            u.hostname == "googlevideo.com" or
            (u.hostname or "").endswith(".googlevideo.com")
        )
    except Exception:
        return False

def proxy_file(url, filename, content_type, disposition):
    if not allowed_media_url(url):
        return Response("Invalid file source", status=400)
    headers = {"User-Agent": "Mozilla/5.0"}
    if request.headers.get("Range"):
        headers["Range"] = request.headers["Range"]
    if request.headers.get("If-Range"):
        headers["If-Range"] = request.headers["If-Range"]
    req = urllib.request.Request(url, headers=headers)
    try:
        upstream = urllib.request.urlopen(req, timeout=120)
        if not allowed_media_url(upstream.geturl()):
            upstream.close()
            return Response("Invalid upstream redirect", status=502)
        status = getattr(upstream, "status", 200)
        out_headers = {
            "Content-Type": content_type or upstream.headers.get("Content-Type", "application/octet-stream"),
            "Content-Disposition": disposition + "; filename*=UTF-8''" + quote(filename),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff"
        }
        for key, header in (("Content-Length", "Content-Length"), ("Content-Range", "Content-Range"), ("Accept-Ranges", "Accept-Ranges")):
            value = upstream.headers.get(header)
            if value:
                out_headers[key] = value
        def generate():
            try:
                while True:
                    chunk = upstream.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                upstream.close()
        return Response(stream_with_context(generate()), status=status, headers=out_headers, direct_passthrough=True)
    except urllib.error.HTTPError as e:
        return Response(e.read(), status=e.code, content_type=e.headers.get("Content-Type", "text/plain"))
    except Exception:
        return Response("File proxy failed", status=502)

@app.route("/", methods=["GET"])
def home():
    return send_from_directory(os.path.dirname(__file__), "index.html")

@app.route("/api", methods=["GET", "OPTIONS"])
def api():
    if request.method == "OPTIONS":
        return Response(status=204, headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS"})
    q = decode_query()
    action = q.get("a", "")
    if action == "courses":
        return json_response(api_call({"tag": "allCourses", "isEBook": "0", "userId": USER_ID}))
    if action == "content":
        return json_response(api_call({
            "tag": "getCategoryMixed",
            "courseId": str(q.get("c") or ""),
            "userId": USER_ID,
            "categoryId": str(q.get("k") or "")
        }))
    if action in ("formats", "stream"):
        data = video_info(q.get("v"))
        if not data:
            return json_response({"success": 0, "error": "video_unavailable"}, 502)
        formats = build_formats(data)
        if action == "formats":
            return json_response({
                "success": 1, "id": data.get("id"), "title": data.get("title", ""),
                "duration": data.get("duration", 0), "thumbnail": data.get("thumbnail", ""),
                "formats": formats
            })
        chosen = choose_stream(formats, int(q.get("h") or 720))
        if not chosen:
            return json_response({"success": 0, "error": "no_streams"}, 404)
        return json_response({
            "success": 1, "id": data.get("id"), "title": data.get("title", ""),
            "duration": data.get("duration", 0), "thumbnail": data.get("thumbnail", ""),
            "chosen": chosen, "formats": formats
        })
    return json_response({"success": 0, "error": "unknown_action"}, 400)

@app.route("/api/download", methods=["GET", "OPTIONS"])
def download():
    if request.method == "OPTIONS":
        return Response(status=204, headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS"})
    q = decode_query()
    action = q.get("a", "")
    if action == "dl_video":
        data = video_info(q.get("v"))
        if not data:
            return json_response({"success": 0, "error": "video_unavailable"}, 502)
        formats = build_formats(data)
        target = next((f for f in formats if f["fid"] == str(q.get("f") or "")), None)
        if target and target.get("aUrl"):
            muxed = [f for f in formats if not f.get("aUrl") and f["h"] <= target["h"]]
            target = max(muxed, key=lambda f: f["h"], default=None)
        if not target or not target.get("vUrl"):
            return json_response({"success": 0, "error": "no_single_file_audio_format"}, 422)
        title = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", str(data.get("title") or "video"))
        title = re.sub(r"\s+", " ", title).strip()[:120] or "video"
        ext = re.sub(r"[^a-z0-9]", "", str(target.get("e") or "mp4"), flags=re.I) or "mp4"
        return proxy_file(target["vUrl"], title + " - " + str(target["h"]) + "p." + ext, "application/octet-stream", "attachment")
    if action in ("pdf_view", "dl_pdf"):
        file = str(q.get("f") or "")
        if not re.fullmatch(r"[a-z0-9]+\.pdf", file, re.I):
            return Response("Invalid PDF file", status=400)
        return proxy_file(PDF_BASE + file, file, "application/pdf", "inline" if action == "pdf_view" else "attachment")
    return json_response({"success": 0, "error": "unknown_action"}, 400)