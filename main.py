import asyncio
import json
import os
import re
import subprocess
import time
import edge_tts
import feedparser
from google import genai
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
import requests

GEO = os.getenv("TREND_GEO", "NP")
LANG = os.getenv("VIDEO_LANG", "Hinglish")
VOICE = os.getenv("TTS_VOICE", "hi-IN-MadhurNeural")


def get_top_trend(geo: str) -> str:
  rss_url = (
      "https:"
      + "//trends."
      + "google"
      + ".com/trending/rss?geo="
      + geo
  )
  feed = feedparser.parse(rss_url)
  if feed.entries:
    return feed.entries[0].title
  return "AI technology updates"


def generate_script(topic: str) -> dict:
  client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
  prompt = (
      f"Topic: {topic}\nLanguage: {LANG}\nWrite a crisp 35-second YouTube Short"
      " script. Return strictly valid JSON with keys: title (max 70 chars,"
      " include #Shorts), description (2 short lines with hashtags), script"
      " (spoken narration only, no emojis or stage directions), image_query"
      " (2-3 simple English words for Wikimedia image search)."
  )
  models = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
  last_err = None
  for model_name in models:
    for attempt in range(3):
      try:
        resp = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
        parsed = json.loads(resp.text)
        return parsed[0] if isinstance(parsed, list) else parsed
      except Exception as e:
        last_err = e
        print(f"Retry {attempt + 1} failed on {model_name}: {e}")
        time.sleep(5 * (attempt + 1))
  raise last_err


def download_bg_image(query: str, out_path: str = "bg.jpg") -> bool:
  url = "https:" + "//commons." + "wikimedia" + ".org/w/api.php"
  headers = {
      "User-Agent": "TrendShortsBot/1.0 (https:" + "//github.com)"
  }
  queries = [query, "landscape sky clouds", "city lights night"]
  for q in queries:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{q} filetype:bitmap",
        "gsrnamespace": 6,
        "gsrlimit": 8,
        "prop": "imageinfo",
        "iiprop": "url|mime",
        "iiurlwidth": 1080,
        "format": "json",
    }
    try:
      res = requests.get(url, params=params, headers=headers, timeout=15)
      pages = res.json().get("query", {}).get("pages", {})
      for page in pages.values():
        info = page.get("imageinfo", [{}])[0]
        mime = info.get("mime", "")
        if mime not in ("image/jpeg", "image/png"):
          continue
        img_url = info.get("thumburl") or info.get("url")
        if img_url:
          img = requests.get(img_url, headers=headers, timeout=20)
          if img.status_code == 200 and len(img.content) > 15000:
            with open(out_path, "wb") as f:
              f.write(img.content)
            print("BG downloaded for query:", q)
            return True
    except Exception as e:
      print("BG fetch error:", q, e)
  return False


async def make_voice(text: str, out_audio: str = "voice.mp3"):
  clean = re.sub(r"\s+", " ", text).strip()
  communicate = edge_tts.Communicate(clean, VOICE)
  await communicate.save(out_audio)


def wrap_caption(text: str, width: int = 24, max_lines: int = 6) -> str:
  words = text.replace("#Shorts", "").strip().split()
  lines, cur = [], ""
  for w in words:
    if len(cur) + len(w) + 1 <= width:
      cur = (cur + " " + w).strip()
    else:
      lines.append(cur)
      cur = w
    if len(lines) >= max_lines:
      break
  if cur and len(lines) < max_lines:
    lines.append(cur)
  return "\n".join(lines)


def build_video(
    has_bg: bool,
    caption_text: str = "",
    audio_path: str = "voice.mp3",
    out_mp4: str = "short.mp4",
):
  with open("caption.txt", "w", encoding="utf-8") as f:
    f.write(wrap_caption(caption_text))
  font = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
  draw = (
      f"drawtext=fontfile={font}:textfile=caption.txt"
      ":fontcolor=white:fontsize=54:line_spacing=16"
      ":box=1:boxcolor=black@0.55:boxborderw=24"
      ":x=(w-text_w)/2:y=(h-text_h)/2"
  )
  if has_bg:
    vf = (
        "scale=1200:2134:force_original_aspect_ratio=increase,"
        "crop=1080:1920,"
        "zoompan=z='min(zoom+0.0008,1.15)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=30,"
        f"{draw},format=yuv420p"
    )
    cmd = [
        "ffmpeg", "-y", "-loop", "1", "-i", "bg.jpg",
        "-i", audio_path, "-vf", vf,
        "-c:v", "libx264", "-c:a", "aac", "-shortest", out_mp4,
    ]
  else:
    vf = f"{draw},format=yuv420p"
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "color=c=#1e293b:s=1080x1920:r=30",
        "-i", audio_path, "-vf", vf,
        "-c:v", "libx264", "-c:a", "aac", "-shortest", out_mp4,
    ]
  subprocess.run(cmd, check=True)


def upload_short(video_path: str, title: str, description: str):
  scope = "https:" + "//www." + "googleapis" + ".com/auth/youtube.upload"
  token_uri = "https:" + "//oauth2." + "googleapis" + ".com/token"
  creds = Credentials(
      token=None,
      refresh_token=os.environ["YT_REFRESH_TOKEN"],
      token_uri=token_uri,
      client_id=os.environ["YT_CLIENT_ID"],
      client_secret=os.environ["YT_CLIENT_SECRET"],
      scopes=[scope],
  )
  youtube = build("youtube", "v3", credentials=creds)
  body = {
      "snippet": {
          "title": title[:100],
          "description": description,
          "categoryId": "22",
      },
      "status": {
          "privacyStatus": "public",
          "selfDeclaredMadeForKids": False,
      },
  }
  media = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
  res = (
      youtube.videos()
      .insert(part="snippet,status", body=body, media_body=media)
      .execute()
  )
  print("Uploaded Video ID:", res["id"])


def main():
  topic = get_top_trend(GEO)
  print("Trend:", topic)
  data = generate_script(topic)
  has_bg = download_bg_image(data.get("image_query", topic))
  asyncio.run(make_voice(data["script"]))
  build_video(has_bg, data["title"] + " - " + data["script"])
  upload_short("short.mp4", data["title"], data["description"])


if __name__ == "__main__":
  main()
  
