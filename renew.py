#!/usr/bin/env python3
"""OptikLink 续期：登录 dashboard 刷新 last_login（每 7 天必须一次，否则到期删服）。

链路（全程自动化）：
  1) Discord 登录 API（密码 + hCaptcha 用 NoneCap 解）→ 拿 user token
  2) Discord OAuth2 authorize API（带 token）→ 拿一次性 code
  3) SeleniumBase UC 打开 https://optiklink.com/login?code=... → 数学题 + Turnstile（自渲染取票）
  4) 提交 → 进 dashboard，确认 SERVICE EXPIRE 日期

Discord 走固定日本 SOCKS 出口（GitHub runner 每次 IP 不同会触发"新地点"邮件验证）；
OptikLink 必须直连（该代理出口被 Cloudflare 403）。

环境变量：
  DISCORD_EMAIL / DISCORD_PASS   必填
  NONECAP_KEY                    解 Discord hCaptcha
  PROXY_HOST/PORT/USER/PASS      固定出口（经本地 socks2http 中转）
  TG_BOT_TOKEN / TG_CHAT_ID / TG_THREAD_ID
  CHROME_BIN                     可选，指定 chrome 路径
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

EMAIL = os.environ.get("DISCORD_EMAIL", "")
PASS = os.environ.get("DISCORD_PASS", "")
NONECAP = os.environ.get("NONECAP_KEY", "")
SITEKEY = os.environ.get("SITEKEY", "0x4AAAAAAEpf_r4DMV2YaGus")
OAUTH_CLIENT = "933437142254887052"
OAUTH_REDIRECT = "https://optiklink.com/login"
DC_CAPTCHA_SITEKEY = "a9b5fb07-92ff-493f-86fe-352a2803b3df"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PROXY = os.environ.get("LOCAL_PROXY", "http://127.0.0.1:18080")
USE_PROXY = bool(os.environ.get("PROXY_HOST"))


def log(*a):
    print(*a, flush=True)


def tg(text):
    tok = os.environ.get("TG_BOT_TOKEN", "")
    chat = os.environ.get("TG_CHAT_ID", "")
    if not (tok and chat):
        return
    payload = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
    th = os.environ.get("TG_THREAD_ID", "")
    if th:
        payload["message_thread_id"] = int(th)
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/sendMessage",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=30)
    except Exception as exc:
        log("tg failed:", exc)


def _opener():
    if not USE_PROXY:
        return urllib.request.build_opener()
    ph = urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
    return urllib.request.build_opener(ph)


def post_json(url, body, token=None, timeout=40):
    h = {"Content-Type": "application/json", "User-Agent": UA, "Accept": "application/json"}
    if token:
        h["Authorization"] = token
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with _opener().open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def nonecap_solve(sitekey, url, rqdata, timeout=90):
    if not NONECAP:
        return ""
    body = json.dumps({"type": "hcaptcha_enterprise", "sitekey": sitekey,
                       "url": url, "rqdata": rqdata}).encode()
    req = urllib.request.Request(
        f"https://api.nonecap.com/v1/solves?wait={timeout}", data=body,
        headers={"Authorization": "Bearer " + NONECAP, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 40) as r:
            d = json.loads(r.read() or b"{}")
        log("nonecap:", d.get("status"), "len", len(d.get("token") or ""))
        return d.get("token") or ""
    except urllib.error.HTTPError as e:
        log("nonecap err", e.code, e.read()[:200])
    except Exception as exc:
        log("nonecap exc", exc)
    return ""


def discord_token():
    st, b = post_json("https://discord.com/api/v9/auth/login",
                      {"login": EMAIL, "password": PASS, "undelete": False, "captcha_key": None})
    log("login1", st, str(b)[:120])
    if st == 200 and b.get("token"):
        return b["token"]
    if b.get("captcha_service") and b.get("captcha_rqdata"):
        tok = nonecap_solve(b.get("captcha_sitekey") or DC_CAPTCHA_SITEKEY,
                            "https://discord.com/login", b["captcha_rqdata"])
        if not tok:
            raise RuntimeError("captcha-unsolved")
        st, b2 = post_json("https://discord.com/api/v9/auth/login",
                           {"login": EMAIL, "password": PASS, "undelete": False,
                            "captcha_key": tok, "captcha_rqdata": b["captcha_rqdata"],
                            "captcha_rqtoken": b.get("captcha_rqtoken")})
        log("login2", st, str(b2)[:120])
        if st == 200 and b2.get("token"):
            return b2["token"]
        errs = json.dumps(b2.get("errors") or {})
        if "VERIFICATION_EMAIL" in errs:
            raise RuntimeError("email-verify-required")
        raise RuntimeError("login-failed:" + errs[:100])
    raise RuntimeError("login-unknown:" + str(b)[:100])


def oauth_code(tok):
    qs = ("client_id=" + OAUTH_CLIENT + "&response_type=code&scope=" +
          urllib.parse.quote("guilds guilds.join identify email") +
          "&redirect_uri=" + urllib.parse.quote(OAUTH_REDIRECT))
    st, b = post_json("https://discord.com/api/v9/oauth2/authorize?" + qs,
                      {"authorize": True, "permissions": "0"}, token=tok)
    loc = (b or {}).get("location") or ""
    log("authorize", st, loc[:90])
    if not loc:
        raise RuntimeError("no-oauth-location:" + str(b)[:100])
    return loc


def load_ts_helpers():
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "ts_helpers.py"),
                 "/root/.hermes/skills/automation/cloudflare-turnstile-login/scripts/selfrender_turnstile.py"):
        if os.path.exists(cand):
            import importlib.util
            spec = importlib.util.spec_from_file_location("ts", cand)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
    raise RuntimeError("ts helpers not found")


def optiklink_login(code_url):
    ts = load_ts_helpers()
    from seleniumbase import Driver
    kw = dict(uc=True, headless=False, browser="chrome", no_sandbox=True, disable_gpu=True)
    bpx = os.environ.get("OPL_BROWSER_PROXY", "")   # e.g. socks5://127.0.0.1:10801
    if bpx:
        kw["proxy"] = bpx
    chrome = os.environ.get("CHROME_BIN") or getattr(ts, "CHROME", "")
    if chrome and os.path.exists(chrome):
        kw["binary_location"] = chrome
        try:
            kw["driver_version"] = ts._chrome_major()
        except Exception:
            pass
    d = Driver(**kw)
    d.set_script_timeout(45)
    try:
        d.get(code_url)
        time.sleep(5)
        log("optiklink page", d.current_url[:80])
        tok = ""
        for attempt in range(1, 4):
            try:
                el = d.find_element(".cf-turnstile")
                d.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                time.sleep(1)
                el.click()
                log("clicked cf-turnstile")
            except Exception as exc:
                log("widget click:", str(exc)[:60])
            for _ in range(20):
                time.sleep(1)
                tok = d.execute_script(ts.TOKEN_JS) or ""
                if tok:
                    break
            if tok:
                break
            log("render", d.execute_async_script(ts.RENDER_JS, SITEKEY))
            time.sleep(4)
            tok = d.execute_script(ts.TOKEN_JS) or ""
            if tok:
                break
            try:
                d.uc_gui_click_captcha()
            except Exception as exc:
                log("uc click:", str(exc)[:60])
            for _ in range(30):
                time.sleep(1)
                tok = d.execute_script(ts.TOKEN_JS) or ""
                if tok:
                    break
            if tok:
                break
            tok = ts._pierce_click(d)
            if tok:
                break
            log(f"turnstile attempt {attempt} failed")
        log("turnstile token", len(tok))
        if not tok:
            raise RuntimeError("turnstile-no-token")
        body = d.find_element("tag name", "body").text
        m = re.search(r"(\d+)\s*\+\s*(\d+)", body)
        if not m:
            raise RuntimeError("no-math-question")
        ans = int(m.group(1)) + int(m.group(2))
        log("math", ans)
        d.execute_script("""var t=arguments[0],a=arguments[1];
            var f=document.querySelector('form');
            f.querySelector('input[name=math_answer]').value=String(a);
            var e=f.querySelector('[name=cf-turnstile-response]'); if(e) e.value=t;
            f.submit();""", tok, ans)
        time.sleep(10)
        d.get("https://optiklink.net/index")
        time.sleep(6)
        txt = d.find_element("tag name", "body").text
        log("dashboard url", d.current_url[:80])
        if "Panel Login" in txt or "SERVICE EXPIRE" in txt:
            mm = re.search(r"date:\s*([0-9.]+)", txt)
            exp = mm.group(1) if mm else "?"
            return exp
        raise RuntimeError("not-logged-in:" + txt[:120].replace("\n", " "))
    finally:
        try:
            d.quit()
        except Exception:
            pass


def main():
    if not (EMAIL and PASS):
        log("missing DISCORD_EMAIL/DISCORD_PASS")
        return 2
    try:
        tok = discord_token()
        code = oauth_code(tok)
        exp = optiklink_login(code)
        log("renewed OK, expire", exp)
        tg(f"✅ OptikLink 续期成功，删除日顺延到 {exp}")
        return 0
    except Exception as exc:
        msg = str(exc)[:200]
        log("FAILED:", msg)
        tg(f"⚠️ OptikLink 续期失败：{msg}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
