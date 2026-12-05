#!/usr/bin/env python3
"""OptikLink 续期：登录 dashboard 刷新 last_login（每 7 天必须一次，否则到期删服）。

流程：/login → Discord OAuth（可能要先登录 Discord）→ 数学题 + Turnstile → dashboard /index。
失败时把原因发到 Telegram，绝不静默。

环境变量：
  DISCORD_EMAIL / DISCORD_PASS   必填
  SITEKEY                        默认 OptikLink Turnstile sitekey
  TG_BOT_TOKEN / TG_CHAT_ID / TG_THREAD_ID   可选，发通知
  CHROME_EXE                     可选，指定 chromium 路径（本地 ARM 机用）
  HEADLESS                       可选，"1" 时无头（默认有头，Turnstile 判分更好）
"""
import json
import os
import re
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

SITEKEY = os.environ.get("SITEKEY", "0x4AAAAAAEpf_r4DMV2YaGus")
EMAIL = os.environ.get("DISCORD_EMAIL", "")
PASS = os.environ.get("DISCORD_PASS", "")
EXE = os.environ.get("CHROME_EXE") or None
HEADLESS = os.environ.get("HEADLESS") == "1"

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
        urllib.request.urlopen(req, timeout=20)
    except Exception as exc:
        print("tg failed:", exc)


def log(*a):
    print(*a, flush=True)


def main():
    if not (EMAIL and PASS):
        log("missing DISCORD_EMAIL/DISCORD_PASS")
        return 2
    with sync_playwright() as p:
        kw = dict(headless=HEADLESS, args=["--no-sandbox", "--disable-dev-shm-usage"])
        if EXE:
            kw["executable_path"] = EXE
        br = p.chromium.launch(**kw)
        ctx = br.new_context(locale="en-US", timezone_id="Asia/Shanghai",
                             viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(45000)
        try:
            page.goto("https://optiklink.net/login", wait_until="domcontentloaded")
            time.sleep(3)
            log("url1", page.url)

            # --- Discord 登录（会话过期时才会出现） ---
            if "discord.com/login" in page.url or "discord.com/oauth2" in page.url and page.query_selector("input[name=email]"):
                if page.query_selector("input[name=email]"):
                    log("discord login form")
                    page.fill("input[name=email]", EMAIL)
                    page.fill("input[name=password]", PASS)
                    page.click("button[type=submit]")
                    time.sleep(9)
                    log("url2", page.url)
                    if "discord.com/login" in page.url:
                        body = page.inner_text("body")[:400]
                        log("discord login stuck:", body.replace("\n", " | "))
                        tg("⚠️ OptikLink 续期失败：Discord 登录没过去（可能需要验证码/邮箱验证）\n"
                           + body.replace("\n", " ")[:200])
                        return 3

            # --- OAuth 授权页，滚到底才可点 ---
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
                    html = page.content()
                    log("authorize click failed; buttons:",
                        re.findall(r"<button[^>]*>([^<]{0,20})</button>", html)[:8])
                time.sleep(6)
                log("url3", page.url)
                if "discord.com/login" in page.url:
                    tg("⚠️ OptikLink 续期：OAuth 授权环节回到 Discord 登录页，需要人工看一眼")
                    return 4

            # --- 数学题 + Turnstile ---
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
                    log(f"turnstile attempt {attempt+1}: {len(token)} chars")
                    if token:
                        break
                    time.sleep(3)
                if not token:
                    tg("⚠️ OptikLink 续期失败：Turnstile 取不到 token（机房 IP 被挑战）")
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
                log("url4", page.url)

            if "error/auth_expired" in page.url:
                tg("⚠️ OptikLink 续期失败：OAuth code 过期（流程太慢）")
                return 6

            # --- 确认已登录 ---
            page.goto("https://optiklink.net/index", wait_until="domcontentloaded")
            time.sleep(4)
            txt = page.inner_text("body")
            if "Panel Login" in txt or "SERVICE EXPIRE" in txt:
                mm = re.search(r"date:\s*([0-9.]+)", txt)
                exp = mm.group(1) if mm else "?"
                log("renewed OK, expire:", exp, "| url", page.url)
                tg(f"✅ OptikLink 续期成功（dashboard 已登录）\n删除日顺延到 {exp}")
                return 0
            log("not logged in; url", page.url, "| head:", txt[:200].replace("\n", " | "))
            tg("⚠️ OptikLink 续期：走完流程但 dashboard 仍未登录，需要人工确认")
            return 7
        finally:
            try:
                br.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
