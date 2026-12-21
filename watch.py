#!/usr/bin/env python3
"""OptikLink btpp-hk watchdog: start the container when it goes offline, alert on Telegram.

面板 API 在 Cloudflare 后面，偶发 504/超时很常见（不是实例挂了）。
所以：读状态失败先重试 3 次；仍失败就探一次游戏端口——
端口通 = 实例正常，只打日志不告警；端口也不通才告警。
"""
import json
import os
import socket
import time
import urllib.error
import urllib.request

BASE = os.environ.get("OPL_BASE", "https://control.optiklink.net/api/client")
KEY = os.environ["OPL_API_KEY"]
SRV = os.environ.get("OPL_SERVER", "631caf18")
ADDR = os.environ.get("OPL_ADDR", "193.226.78.187:2790")
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
TG_THREAD = os.environ.get("TG_THREAD_ID", "")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def api(path, payload=None, timeout=25, attempts=3):
    """带重试：Cloudflare 5xx / 超时都是瞬时的，不该直接告警。"""
    data = json.dumps(payload).encode() if payload is not None else None
    code, body = None, {}
    for i in range(attempts):
        req = urllib.request.Request(
            BASE + path, data=data, method="POST" if data else "GET",
            headers={"Authorization": "Bearer " + KEY, "Accept": "application/json",
                     "Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                return r.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            code = e.code
            body = {"error": e.read().decode("utf-8", "replace")[:200]}
            if code < 500:
                return code, body          # 4xx 是真错误，别重试
        except Exception as e:             # 超时 / 连接被重置
            code, body = 0, {"error": str(e)[:200]}
        if i < attempts - 1:
            print(f"retry {i + 1}/{attempts - 1} after HTTP {code}")
            time.sleep(15)
    return code, body


def port_open(addr=ADDR, timeout=8):
    host, _, port = addr.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "notify.json")
GH_REPO = os.environ.get("GITHUB_REPOSITORY", "")
GH_TOKEN = os.environ.get("GH_TOKEN", "")


def _gh_kwargs():
    return {"repo": GH_REPO, "token": GH_TOKEN, "path": "state/notify.json"} if (GH_REPO and GH_TOKEN) else None


def _state_read():
    """读上次通知日期；优先仓库 contents（跨 runner 持久），其次本地文件。"""
    kw = _gh_kwargs()
    if kw:
        try:
            st, body = gh("GET", f"/repos/{GH_REPO}/contents/{kw['path']}")
            if st == 200 and isinstance(body, dict):
                import base64
                raw = base64.b64decode(body.get("content", "")).decode("utf-8", "replace")
                return json.loads(raw)
        except Exception as exc:
            print("state read err", str(exc)[:80])
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def _state_write(d):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(d, open(STATE, "w"))
    kw = _gh_kwargs()
    if not kw:
        return
    try:
        import base64
        st, cur = gh("GET", f"/repos/{GH_REPO}/contents/{kw['path']}")
        sha = cur.get("sha") if st == 200 and isinstance(cur, dict) else None
        payload = {"message": "state: daily notify", "content": base64.b64encode(
            json.dumps(d).encode()).decode(), "branch": "master"}
        if sha:
            payload["sha"] = sha
        gh("PUT", f"/repos/{GH_REPO}/contents/{kw['path']}", payload)
    except Exception as exc:
        print("state write err", str(exc)[:80])


def gh(method, path, payload=None):
    url = "https://api.github.com" + path if path.startswith("/") else path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + GH_TOKEN, "Accept": "application/vnd.github+json",
        "Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace")[:200]}


def _today():
    import datetime
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).date().isoformat()


def daily_notify_due():
    return _state_read().get("last") != _today()


def mark_notified():
    _state_write({"last": _today()})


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
    print("state:", st, "http:", code, "port:", port_open())
    if st is None:
        if port_open():
            print("panel api hiccup, but game port is open -> no alert")
            return
        tg(f"⚠️ OptikLink 看门狗：读不到实例状态（HTTP {code}），游戏端口也不通\n{str(a)[:200]}")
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
            if daily_notify_due():
                tg(f"🔧 OptikLink 实例之前掉线，看门狗已自动拉起\nPaper 1.21.1 → {ADDR}")
                mark_notified()
            else:
                print("started ok; already notified today, staying quiet")
            return
    tg("⚠️ OptikLink 实例掉线，已发 start 但 3 分钟内仍没 running，需要人工看一下")


if __name__ == "__main__":
    main()
