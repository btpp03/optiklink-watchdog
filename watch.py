#!/usr/bin/env python3
"""OptikLink btpp-hk watchdog: start the container when it goes offline, alert on Telegram."""
import json
import os
import time
import urllib.request
import urllib.error

BASE = os.environ.get("OPL_BASE", "https://control.optiklink.net/api/client")
KEY = os.environ["OPL_API_KEY"]
SRV = os.environ.get("OPL_SERVER", "578a8d9a")
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
TG_THREAD = os.environ.get("TG_THREAD_ID", "")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def api(path, payload=None, timeout=25):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method="POST" if data else "GET",
        headers={"Authorization": "Bearer " + KEY, "Accept": "application/json",
                 "Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace")[:200]}


def tg(text):
    if not (TG_TOKEN and TG_CHAT):
        print("telegram skipped (no creds)")
        return
    payload = {"chat_id": TG_CHAT, "text": text, "disable_web_page_preview": True}
    if TG_THREAD:
        payload["message_thread_id"] = int(TG_THREAD)
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print("telegram:", r.status, r.read().decode()[:120])
    except urllib.error.HTTPError as e:
        print("telegram failed:", e.code, e.read().decode()[:200])


def state():
    st, d = api(f"/servers/{SRV}/resources")
    if st != 200:
        return None, st, d
    a = d.get("attributes", {})
    return a.get("current_state"), st, a


def main():
    st, code, a = state()
    print("state:", st, "http:", code)
    if st is None:
        tg(f"⚠️ OptikLink 看门狗：读不到实例状态（HTTP {code}）\n{str(a)[:200]}")
        return
    if st in ("running", "starting"):
        print("ok, nothing to do")
        return
    print("offline -> sending start")
    code2, resp = api(f"/servers/{SRV}/power", {"signal": "start"})
    print("start http:", code2, resp)
    if code2 not in (204, 200):
        tg(f"⚠️ OptikLink 实例掉线，自动 start 失败（HTTP {code2}）\n{str(resp)[:200]}")
        return
    for i in range(14):
        time.sleep(12)
        st2, _, _ = state()
        print(i * 12, "->", st2)
        if st2 == "running":
            tg("🔧 OptikLink 实例之前掉线，看门狗已自动拉起\n"
               "Paper 1.21.1 → 193.226.78.187:3001")
            return
    tg("⚠️ OptikLink 实例掉线，已发 start 但 3 分钟内仍没 running，需要人工看一下")


if __name__ == "__main__":
    main()
