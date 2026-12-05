#!/usr/bin/env python3
"""OptikLink 续期：登录 dashboard 刷新 last_login（每 7 天必须一次，否则到期删服）。

链路：optiklink.net/login → Discord OAuth（Discord 未登录时先登录，可能要解 hCaptcha enterprise）
      → 数学题 + Turnstile → dashboard /index。
失败一律发 Telegram，不静默。

环境变量：
  DISCORD_EMAIL / DISCORD_PASS      必填
  NONECAP_KEY                       可选，解 Discord hCaptcha
  SITEKEY                           OptikLink Turnstile sitekey（默认值）
  TG_BOT_TOKEN / TG_CHAT_ID / TG_THREAD_ID
  CHROME_EXE / HEADLESS=1           本地调试用
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

SITEKEY = os.environ.get("SITEKEY", "0x4AAAAAAEpf_r4DMV2YaGus")
EMAIL = os.environ.get("DISCORD_EMAIL", "")
PASS = os.environ.get("DISCORD_PASS", "")
NONECAP = os.environ.get("NONECAP_KEY", "")
EXE = os.environ.get("CHROME_EXE") or None
HEADLESS = os.environ.get("HEADLESS") == "1"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

DC_CAPTCHA_SITEKEY = "a9b5fb07-92ff-493f-86fe-352a2803b3df"

RENDER_TS = """
async (sitekey) => {
  if (!window.turnstile || !window.turnstile.render) {
    await new Promise((res, rej) => {
      const s = document.createElement('script');
      s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
      s.onload = res; s.onerror = rej;
      document.head.appendChild(s);
    });
    await new Promise(r => setTimeout(r, 900));
  }
  return await new Promise(resolve => {
    let done = false;
    const fin = v => { if (!done) { done = true; resolve(v); } };
    let d = document.getElementById('hermes-ts');
    if (!d) {
      d = document.createElement('div');
      d.id = 'hermes-ts';
      d.style.cssText = 'position:fixed;left:30px;bottom:90px;z-index:2147483647;background:#fff;padding:10px';
      document.body.appendChild(d);
    }
    try {
      window.turnstile.render(d, {sitekey, theme: 'light',
        callback: t => fin(t || ''),
        'error-callback': () => fin('')});
    } catch (e) { fin(''); }
    setTimeout(() => fin(''), 70000);
  });
}
"""

DC_LOGIN_JS = """
async ([email, pass, extra]) => {
  const body = Object.assign({login: email, password: pass, undelete: false,
      login_source: null, gift_code_sku_id: null, captcha_key: null}, extra || {});
  const r = await fetch('/api/v9/auth/login', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  });
  const j = await r.json().catch(() => ({}));
  return {status: r.status, body: j};
}
"""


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


def nonecap_solve(sitekey, url, rqdata, timeout=90):
    if not NONECAP:
        return "", UA
    body = json.dumps({"type": "hcaptcha_enterprise", "sitekey": sitekey,
                       "url": url, "rqdata": rqdata}).encode()
    req = urllib.request.Request(
        f"https://api.nonecap.com/v1/solves?wait={timeout}", data=body,
        headers={"Authorization": "Bearer " + NONECAP,
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 40) as r:
            d = json.loads(r.read() or b"{}")
        log("nonecap:", d.get("status"), "len", len(d.get("token") or ""))
        return d.get("token") or "", d.get("user_agent") or UA
    except urllib.error.HTTPError as e:
        log("nonecap err", e.code, e.read()[:200])
        return "", UA
    except Exception as exc:
        log("nonecap exc", exc)
        return "", UA


DISCORD_TOKEN = ""


def discord_login(page, ctx):
    """在 discord.com 页面上用 API 完成登录，返回 (ok, reason)。"""
    j = page.evaluate(DC_LOGIN_JS, [EMAIL, PASS, None])
    log("login1", j.get("status"), str(j.get("body"))[:160])
    if j.get("status") == 200 and j.get("body", {}).get("token"):
        tok = j["body"]["token"]
        ctx.add_cookies([{"name": "token", "value": tok, "domain": ".discord.com",
                          "path": "/", "httpOnly": True, "secure": True}])
        globals()["DISCORD_TOKEN"] = tok
        return True, "password-ok"
    b = j.get("body") or {}
    if b.get("captcha_service") and b.get("captcha_rqdata"):
        log("need captcha, solving")
        token, ua = nonecap_solve(b.get("captcha_sitekey") or DC_CAPTCHA_SITEKEY,
                                  "https://discord.com/login", b["captcha_rqdata"])
        if not token:
            return False, "captcha-unsolved"
        extra = {"captcha_key": token, "captcha_rqdata": b["captcha_rqdata"],
                 "captcha_rqtoken": b.get("captcha_rqtoken")}
        j2 = page.evaluate(DC_LOGIN_JS, [EMAIL, PASS, extra])
        log("login2", j2.get("status"), str(j2.get("body"))[:160])
        if j2.get("status") == 200 and j2.get("body", {}).get("token"):
            tok = j2["body"]["token"]
            ctx.add_cookies([{"name": "token", "value": tok, "domain": ".discord.com",
                              "path": "/", "httpOnly": True, "secure": True}])
            globals()["DISCORD_TOKEN"] = tok
            return True, "captcha-ok"
        b2 = j2.get("body") or {}
        code = str(b2.get("code") or "")
        errs = json.dumps(b2.get("errors") or {})
        if "VERIFICATION_EMAIL" in code + errs:
            return False, "email-verify-required"
        return False, (code or errs or "unknown")[:120]
    return False, str(b.get("code") or json.dumps(b.get("errors") or {}) or "unknown")[:120]


def make_proxy():
    """浏览器走本地 socks2http 中转 → 日本 SOCKS；OptikLink 域名直连（过代理会被 CF 403）。"""
    if not (os.environ.get("PROXY_HOST") and os.environ.get("PROXY_PORT")):
        return None
    return {"server": "http://127.0.0.1:18080",
            "bypass": "optiklink.net,.optiklink.net,optiklink.com,.optiklink.com"}


def main():
    if not (EMAIL and PASS):
        log("missing DISCORD_EMAIL/DISCORD_PASS")
        return 2
    with sync_playwright() as p:
        kw = dict(headless=HEADLESS, args=["--no-sandbox", "--disable-dev-shm-usage"])
        if EXE:
            kw["executable_path"] = EXE
        proxy = make_proxy()
        if proxy:
            kw["proxy"] = proxy
            log("using socks proxy", proxy["server"])
        br = p.chromium.launch(**kw)
        ctx = br.new_context(locale="en-US", timezone_id="Asia/Shanghai", user_agent=UA,
                             viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(45000)
        try:
            page.goto("https://optiklink.net/login", wait_until="domcontentloaded")
            time.sleep(3)
            log("url1", page.url)

            need_dc = "discord.com" in page.url
            if need_dc:
                if "discord.com/login" in page.url:
                    page.goto("https://discord.com/login", wait_until="domcontentloaded")
                    time.sleep(2)
                ok, why = discord_login(page, ctx)
                log("discord:", ok, why)
                if not ok:
                    tg("⚠️ OptikLink 续期失败：Discord 登录没过（%s）\n"
                       "需要你手动登录一次 dashboard，或者点一下 Discord 的验证邮件。" % why)
                    return 3
                oauth_url = page.url
                tok = globals().get("DISCORD_TOKEN", "")
                if tok:
                    ctx.add_init_script(
                        "try { if (location.hostname.endsWith('discord.com')) "
                        "localStorage.setItem('token', " + json.dumps(tok) + "); } catch(e) {}")
                page.goto(oauth_url, wait_until="domcontentloaded")
                time.sleep(4)
                log("url1b", page.url, "| ls-token:",
                    page.evaluate("!!localStorage.getItem('token')"))

            for _ in range(2):
                if "oauth2/authorize" not in page.url:
                    break
                log("authorize page, scrolling")
                for _ in range(10):
                    page.mouse.move(683, 450)
                    page.mouse.wheel(0, 400)
                    time.sleep(0.35)
                clicked = False
                for label in ("授权", "Authorize", "I agree", "接受"):
                    try:
                        btn = page.get_by_role("button", name=re.compile(label))
                        if btn.count():
                            btn.first.click(timeout=8000)
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    log("authorize click failed")
                time.sleep(6)
                log("url2", page.url)

            if "/login" in page.url:
                try:
                    page.wait_for_selector("input[name=math_answer]", timeout=30000)
                except PWTimeout:
                    log("no math form; url", page.url)
                body = page.inner_text("body")
                m = re.search(r"(\d+)\s*\+\s*(\d+)", body)
                ans = (int(m.group(1)) + int(m.group(2))) if m else None
                log("math", ans)
                token = ""
                for attempt in range(3):
                    token = page.evaluate(RENDER_TS, SITEKEY) or ""
                    log(f"turnstile {attempt+1}: {len(token)} chars")
                    if token:
                        break
                    time.sleep(3)
                if not token:
                    tg("⚠️ OptikLink 续期失败：Turnstile 取不到 token")
                    return 5
                page.evaluate(
                    """([tok, ans]) => {
                        const f = document.querySelector('form');
                        const ta = f.querySelector('input[name=cf-turnstile-response], textarea[name=cf-turnstile-response]');
                        const m = f.querySelector('input[name=math_answer]');
                        if (m && ans !== null) m.value = String(ans);
                        if (ta) ta.value = tok;
                        f.submit();
                    }""", [token, ans])
                time.sleep(6)
                log("url3", page.url)

            if "error/auth_expired" in page.url:
                tg("⚠️ OptikLink 续期失败：OAuth code 过期")
                return 6

            page.goto("https://optiklink.net/index", wait_until="domcontentloaded")
            time.sleep(4)
            txt = page.inner_text("body")
            if "Panel Login" in txt or "SERVICE EXPIRE" in txt:
                mm = re.search(r"date:\s*([0-9.]+)", txt)
                exp = mm.group(1) if mm else "?"
                log("renewed OK, expire", exp)
                tg(f"✅ OptikLink 续期成功，删除日顺延到 {exp}")
                return 0
            log("not logged in; url", page.url, "|", txt[:160].replace("\n", " | "))
            tg("⚠️ OptikLink 续期：流程走完但 dashboard 仍是未登录状态，需要人工确认")
            return 7
        finally:
            try:
                br.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
