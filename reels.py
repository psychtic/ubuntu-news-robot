"""Facebook Reels, with your approval first.

  python reels.py send   send each new video in the reels/ folder to Telegram
  python reels.py post   post the ONE reel you approved

To add a reel: put name.mp4 and name.txt (the caption) in the reels/ folder.
Veto window (same setting as the news posts, "veto_hours" in voice.json):
a reel posts by itself when the time is up unless you tap Reject.
The timer never releases a reel during quiet hours.
"""

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import post_to_facebook as pf
import telegram_approval as ta

REELS = ta.BASE / "reels"


def now():
    return datetime.now(timezone.utc).isoformat()


def send_video(token, chat_id, path, caption, buttons):
    """Upload a video to your Telegram chat (Telegram allows bots up to 50 MB)."""
    boundary = "----ubuntureel" + os.urandom(8).hex()
    fields = {"chat_id": str(chat_id), "caption": caption[:1024], "supports_streaming": "true",
              "reply_markup": json.dumps({"inline_keyboard": [buttons]})}
    body = b""
    for name, value in fields.items():
        body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, name, value)).encode("utf-8")
    body += ('--%s\r\nContent-Disposition: form-data; name="video"; filename="reel.mp4"\r\n'
             "Content-Type: video/mp4\r\n\r\n" % boundary).encode("utf-8")
    body += path.read_bytes() + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    request = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendVideo" % token, data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read().decode("utf-8"))["result"]
    except urllib.error.HTTPError as error:
        raise RuntimeError("Telegram said: %s" % error.read().decode("utf-8", "replace")[:200])
    except OSError:
        raise RuntimeError("Could not reach Telegram.")


def do_send():
    token, chat_id = ta.load_config()
    queue = ta.load_queue()
    known = {item["id"] for item in queue["items"]}
    schedule = ta.load_schedule()
    veto = schedule["mode"] == "veto"
    for video in sorted(REELS.glob("*.mp4")):
        rid = "v" + hashlib.sha1(video.name.encode("utf-8")).hexdigest()[:8]
        if rid in known:
            continue
        text = video.with_suffix(".txt")
        if not text.exists():
            print("Skipped %s: it has no caption file." % video.name)
            continue
        caption = text.read_text(encoding="utf-8").strip()
        if veto:
            footer = ("NEW REEL. It posts by itself after %d minutes unless you tap Reject "
                      "(the timer waits during quiet hours)." % round(schedule["veto_hours"] * 60))
            buttons = [{"text": "❌ Reject", "callback_data": "r:" + rid},
                       {"text": "⚡ Post now", "callback_data": "a:" + rid}]
        else:
            footer = "NEW REEL. It posts only if you tap Approve."
            buttons = [{"text": "✅ Approve", "callback_data": "a:" + rid},
                       {"text": "❌ Reject", "callback_data": "r:" + rid}]
        result = send_video(token, chat_id, video, caption[:850] + "\n\n" + footer, buttons)
        queue["items"].append({"id": rid, "type": "reel", "title": video.name, "video": "reels/" + video.name,
                               "caption": caption, "link": "", "status": "sent", "sent_at": now(),
                               "message_id": result["message_id"]})
        if veto:
            due = datetime.now(timezone.utc) + timedelta(hours=schedule["veto_hours"])
            queue["items"][-1]["post_after"] = due.isoformat()
        ta.save_queue(queue)
        print("Sent reel to Telegram: %s" % video.name)


def upload_reel(page_id, token, path, caption):
    """Facebook's three steps: start, upload the file, finish (publish)."""
    start = pf.graph("%s/video_reels" % page_id, token, {"upload_phase": "start"}, post=True)
    data = path.read_bytes()
    request = urllib.request.Request(start["upload_url"], data=data, headers={
        "Authorization": "OAuth " + token, "offset": "0", "file_size": str(len(data)),
        "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            response.read()
    except urllib.error.HTTPError as error:
        raise pf.FacebookError("Upload failed: %s" % error.read().decode("utf-8", "replace")[:200])
    except OSError:
        raise pf.FacebookError("Upload failed: no answer. Nothing was published.")
    pf.graph("%s/video_reels" % page_id, token, {
        "upload_phase": "finish", "video_id": start["video_id"],
        "video_state": "PUBLISHED", "description": caption}, post=True)
    return start["video_id"]


def tell(text):
    try:
        token, chat_id = ta.load_config()
        ta.api(token, "sendMessage", {"chat_id": chat_id, "text": text})
    except (Exception, SystemExit) as error:
        print("Could not message Telegram: %s" % error)


def do_post():
    queue = ta.load_queue()
    item = next((i for i in queue["items"] if i.get("type") == "reel" and i["status"] == "approved"), None)
    if item is None:
        print("No approved reel is waiting.")
        return
    page_id, token = pf.load_config()
    try:
        video_id = upload_reel(page_id, token, ta.BASE / item["video"], item["caption"])
    except pf.FacebookError as error:
        item["status"] = "failed"
        item["error"] = str(error)
        ta.save_queue(queue)
        tell("⚠️ Facebook did not accept the reel %s: %s" % (item["title"], error))
        sys.exit("Failed: %s" % error)
    except pf.NoAnswer:
        item["status"] = "check_page"  # do not retry: it could post twice
        ta.save_queue(queue)
        tell("⚠️ No answer from Facebook for %s. Check your Page before doing anything." % item["title"])
        sys.exit("No answer from Facebook.")
    item["status"] = "posted_reel"  # not "posted", so it does not use up the daily news-post limit
    item["posted_at"] = now()
    item["fb_video_id"] = video_id
    ta.save_queue(queue)
    tell("✅ Sent to Facebook: %s. It can take a few minutes to show on your Page." % item["title"])


if __name__ == "__main__":
    {"send": do_send, "post": do_post}[sys.argv[1]]()
