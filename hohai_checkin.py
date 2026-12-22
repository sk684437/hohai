#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("缺少依赖：pip install requests")

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from patchright.sync_api import sync_playwright
    ENGINE = "patchright"
except ImportError:
    try:
        from playwright.sync_api import sync_playwright
        ENGINE = "playwright"
    except ImportError:
        sync_playwright = None
        ENGINE = None

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)

CF_IFRAME = 'iframe[src*="challenges.cloudflare.com"]'
CARD = '[data-checkin-card="dashboard"]'

ACCOUNT_OVERRIDE_KEYS = (
    "proxy", "singbox_proxy",
    "tg_bot_token", "tg_chat_id", "tg_proxy",
    "headless", "timeout", "use_cdp",
)

READ_TOKEN_JS = """
() => {
  try { if (window.__vtLast && window.__vtLast.length > 30) return window.__vtLast; } catch (e) {}
  try {
    if (window.turnstile && typeof window.turnstile.getResponse === 'function') {
      let t = null;
      try { t = window.turnstile.getResponse(); } catch (e) {}
      if (t && t.length > 30) return t;
      for (let i = 0; i < 6; i++) {
        try {
          const v = window.turnstile.getResponse(String(i));
          if (v && v.length > 30) return v;
        } catch (e) {}
      }
    }
  } catch (e) {}
  const inputs = document.querySelectorAll(
    'input[name="cf-turnstile-response"], input[id$="_response"]'
  );
  for (const el of inputs) {
    if (el.value && el.value.length > 30) return el.value;
  }
  return null;
}
"""

STEALTH_JS = """
try {
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
} catch (e) {}
"""

HOOK_JS = """
(() => {
  window.__vtLast = null;
  window.__vtEvents = [];

  const wrap = () => {
    const T = window.turnstile;
    if (!T || T.__hooked) return false;

    try {
      const orig = T.render.bind(T);

      T.render = function (el, opts) {
        const o = Object.assign({}, opts || {});
        const cb = o.callback;

        o.callback = function (tok) {
          window.__vtLast = tok;
          try { window.__vtEvents.push('callback'); } catch (e) {}
          try { cb && cb(tok); } catch (e) {}
        };

        const ec = o['error-callback'];
        o['error-callback'] = function () {
          try { window.__vtEvents.push('error'); } catch (e) {}
          try { ec && ec(); } catch (e) {}
        };

        return orig(el, o);
      };

      T.__hooked = true;
      return true;
    } catch (e) {
      return false;
    }
  };

  const iv = setInterval(() => {
    if (wrap()) clearInterval(iv);
  }, 100);

  setTimeout(() => clearInterval(iv), 60000);
})();
"""

STATE = {
    "logfile": None,
    "account": None,
}


def _acct_tag() -> str:
    account = STATE.get("account")
    return f"[{account}] " if account else ""


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {_acct_tag()}{msg}"
    print(line, flush=True)

    if STATE["logfile"]:
        try:
            with open(STATE["logfile"], "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass


def _mask_account(username: str) -> str:
    username = (username or "").strip()
    if not username:
        return "***"

    digest = hashlib.md5(username.encode("utf-8")).hexdigest()[:4]

    if "@" in username:
        local, _, domain = username.partition("@")
        local_part = (local[:1] + "***") if local else "***"
        domain_part = (domain[:1] + "***") if domain else "***"
        return f"{local_part}@{domain_part}#{digest}"

    return f"{username[:1]}***#{digest}"


def _display_label(label: str, username: str) -> str:
    label = (label or "").strip()
    if not label or label == username or "@" in label:
        return _mask_account(username)
    return label


# ---------------------------------------------------------------- 配置


def load_config() -> dict:
    cfg = {
        "base_url": "https://tv.hohai.eu.org",
        "username": "",
        "password": "",
        "headless": "false",
        "timeout": "180",
        "proxy": "",
        "singbox_proxy": "",
        "tg_bot_token": "",
        "tg_chat_id": "",
        "tg_proxy": "",
        "use_cdp": "true",
        "account_delay": "",
    }

    ini = ROOT / "config.ini"
    if ini.exists():
        cp = configparser.ConfigParser()
        cp.read(ini, encoding="utf-8")

        if cp.has_section("hohai"):
            for key, value in cp.items("hohai"):
                cfg[key.strip()] = value.strip()

    env_map = {
        "HOHAI_BASE_URL": "base_url",
        "HOHAI_USERNAME": "username",
        "HOHAI_PASSWORD": "password",
        "HOHAI_HEADLESS": "headless",
        "HOHAI_TIMEOUT": "timeout",
        "HOHAI_PROXY": "proxy",
        "HOHAI_SINGBOX_PROXY": "singbox_proxy",
        "HOHAI_TG_BOT_TOKEN": "tg_bot_token",
        "HOHAI_TG_CHAT_ID": "tg_chat_id",
        "HOHAI_TG_PROXY": "tg_proxy",
        "HOHAI_USE_CDP": "use_cdp",
        "HOHAI_ACCOUNT_DELAY": "account_delay",
        "EMAIL": "username",
        "PASSWORD": "password",
        "TG_BOT_TOKEN": "tg_bot_token",
        "TG_CHAT_ID": "tg_chat_id",
        "TG_PROXY": "tg_proxy",
        "PROXY_SERVER": "proxy",
    }

    for env_name, key in env_map.items():
        value = os.environ.get(env_name)
        if value:
            cfg[key] = value.strip()

    return cfg


def _split_user_pass(raw: str) -> tuple[str, str]:
    raw = (raw or "").strip()

    if ":" in raw:
        username, password = raw.split(":", 1)
        return username.strip(), password.strip()

    return raw, ""


def load_accounts(cfg: dict) -> list[dict]:
    entries: list[dict] = []
    seen: set[str] = set()

    def add(
        label: str,
        username: str,
        password: str,
        overrides: dict | None = None,
    ) -> None:
        username = (username or "").strip()

        if not username:
            return

        if username in seen:
            log(f"账号 {_mask_account(username)} 重复配置，忽略后出现的")
            return

        seen.add(username)
        entries.append({
            "label": _display_label(label, username),
            "username": username,
            "password": (password or "").strip(),
            "overrides": overrides or {},
        })

    ini = ROOT / "config.ini"
    cp = configparser.ConfigParser()

    if ini.exists():
        cp.read(ini, encoding="utf-8")

    if cp.has_section("accounts"):
        for key, value in cp.items("accounts"):
            username, password = _split_user_pass(value)
            add(key.strip(), username, password)

    env_accounts = os.environ.get("HOHAI_ACCOUNTS", "").strip()
    if env_accounts:
        for item in re.split(r"[;\r\n]+", env_accounts):
            item = item.strip()
            if not item:
                continue

            username, password = _split_user_pass(item)
            add(username, username, password)

    for section in cp.sections():
        match = re.match(r"^account\.(.+)$", section, re.IGNORECASE)
        if not match:
            continue

        label = match.group(1).strip()
        username = cp.get(section, "username", fallback="").strip()
        password = cp.get(section, "password", fallback="").strip()

        overrides = {
            key: cp.get(section, key, fallback="").strip()
            for key in ACCOUNT_OVERRIDE_KEYS
            if cp.get(section, key, fallback="").strip()
        }

        target = next(
            (
                entry for entry in entries
                if entry["username"] == username and username
            ),
            None,
        )

        if target:
            target["overrides"].update(overrides)
            target["label"] = _display_label(label, username)
            log(
                f"账号 {_mask_account(username)} 的覆盖配置已合并"
                f"（标签 {target['label']}）"
            )
        else:
            add(label, username, password, overrides)

    if not entries and cfg.get("username"):
        add("default", cfg["username"], cfg["password"])

    return entries


def truthy(value) -> bool:
    return str(value).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def effective_proxy(cfg: dict) -> str:
    """优先使用 sing-box 固定出口，未配置时保留原 proxy 行为。"""
    return (
        cfg.get("singbox_proxy")
        or cfg.get("proxy")
        or ""
    ).strip()


# ---------------------------------------------------------------- HTTP


def make_session(cfg: dict) -> requests.Session:
    session = requests.Session()
    session.trust_env = False

    session.headers.update({
        "User-Agent": DEFAULT_UA,
        "Accept": "application/json, text/plain, */*",
        "Origin": cfg["base_url"],
        "Referer": cfg["base_url"] + "/login",
    })

    proxy = effective_proxy(cfg)
    if proxy:
        session.proxies = {
            "http": proxy,
            "https": proxy,
        }

    return session


def api_login(session: requests.Session, cfg: dict) -> str:
    url = cfg["base_url"].rstrip("/") + "/api/auth/login"

    payload = {
        "userName": cfg["username"],
        "password": cfg["password"],
        "rememberMe": True,
    }

    response = session.post(
        url,
        json=payload,
        timeout=30,
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"登录失败 HTTP {response.status_code}: "
            f"{response.text[:300]}"
        )

    data = response.json()
    token = data.get("token")

    if not token:
        raise RuntimeError(
            "登录响应缺少 token: "
            + json.dumps(data, ensure_ascii=False)[:300]
        )

    user = data.get("user") or {}
    log(
        "登录成功："
        + _mask_account(user.get("userName") or cfg["username"])
    )

    return token


def api_status(
    session: requests.Session,
    cfg: dict,
    token: str,
) -> dict:
    url = cfg["base_url"].rstrip("/") + "/api/checkin/status"

    response = session.get(
        url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )

    try:
        return response.json() if response.content else {}
    except Exception:
        return {
            "_status": response.status_code,
            "_raw": response.text[:300],
        }


def api_checkin(
    session: requests.Session,
    cfg: dict,
    token: str,
    verification_token: str,
) -> tuple[int, dict]:
    url = cfg["base_url"].rstrip("/") + "/api/checkin"

    response = session.post(
        url,
        json={"verificationToken": verification_token},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        timeout=30,
    )

    try:
        body = response.json()
    except Exception:
        body = {"_raw": response.text[:300]}

    return response.status_code, body


def notify(cfg: dict, text: str) -> None:
    token = cfg.get("tg_bot_token")
    chat_id = cfg.get("tg_chat_id")

    if not token or not chat_id:
        return

    proxy = (
        cfg.get("tg_proxy")
        or effective_proxy(cfg)
    ).strip()

    session = requests.Session()
    session.trust_env = False

    if proxy:
        session.proxies = {
            "http": proxy,
            "https": proxy,
        }

    try:
        response = session.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True,
            },
            timeout=20,
        )

        if response.status_code == 200:
            log("Telegram 已发送")
        else:
            log(f"Telegram 发送失败：{response.text[:150]}")
    except Exception as exc:
        log(f"Telegram 异常：{exc}")


# ---------------------------------------------------------------- 浏览器


def _is_login_page(page) -> bool:
    try:
        return (
            bool(page.query_selector('input[type="password"]'))
            and bool(page.query_selector('button[type="submit"]'))
        )
    except Exception:
        return False


def _wait_card(page, timeout_s: float) -> bool:
    end = time.time() + timeout_s

    while time.time() < end:
        try:
            if page.query_selector(CARD):
                return True
        except Exception:
            pass

        time.sleep(0.4)

    return False


def _ui_login(page, cfg: dict) -> bool:
    try:
        if not _is_login_page(page):
            return False

        log("改用表单登录 ...")
        page.fill(
            'input[type="text"]',
            cfg["username"],
            timeout=15000,
        )
        page.fill(
            'input[type="password"]',
            cfg["password"],
            timeout=15000,
        )
        page.click(
            'button[type="submit"]',
            timeout=15000,
        )
        return True
    except Exception as exc:
        log(f"表单登录失败：{exc}")
        return False


def _find_visible_cf_frames(page):
    result = []

    try:
        handles = page.query_selector_all(CF_IFRAME)
    except Exception:
        return result

    for handle in handles:
        try:
            box = handle.bounding_box()
            if (
                box
                and box["width"] > 10
                and box["height"] > 10
            ):
                result.append(handle)
        except Exception:
            continue

    return result


def _cf_checkbox_visible(page) -> bool:
    for frame in page.frames:
        if "challenges.cloudflare.com" not in (frame.url or ""):
            continue

        try:
            count = frame.locator(
                'input[type="checkbox"]:visible'
            ).count()

            if count > 0:
                return True
        except Exception:
            continue

    return False


def _click_cf(page, frame_el=None) -> bool:
    for frame in page.frames:
        if "challenges.cloudflare.com" not in (frame.url or ""):
            continue

        try:
            frame.locator(
                'input[type="checkbox"]'
            ).first.click(timeout=2500)

            log("已点击 Turnstile 复选框（元素）")
            return True
        except Exception:
            continue

    if frame_el is None:
        return False

    try:
        try:
            frame_el.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass

        box = frame_el.bounding_box()
        if not box:
            return False

        x = box["x"] + random.uniform(18, 34)
        y = (
            box["y"]
            + box["height"] / 2
            + random.uniform(-4, 4)
        )

        page.mouse.move(
            x - random.uniform(30, 60),
            y + random.uniform(-8, 8),
        )
        time.sleep(random.uniform(0.15, 0.4))

        page.mouse.move(x, y)
        time.sleep(random.uniform(0.05, 0.2))

        page.mouse.down()
        time.sleep(random.uniform(0.04, 0.1))
        page.mouse.up()

        log("已点击 Turnstile 复选框（坐标）")
        return True
    except Exception:
        return False


def _vt_events(page):
    try:
        return page.evaluate(
            "() => (window.__vtEvents || []).slice()"
        )
    except Exception:
        return []


def _reset_turnstile(page) -> bool:
    try:
        return bool(page.evaluate("""
            () => {
              if (!window.turnstile) return false;

              try {
                window.turnstile.reset();
                return true;
              } catch (e) {}

              try {
                window.turnstile.reset('turnstile-container');
                return true;
              } catch (e) {}

              return false;
            }
        """))
    except Exception:
        return False


CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
    ),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/opt/google/chrome/chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]


def _find_chrome() -> str | None:
    for path in CHROME_CANDIDATES:
        if path and os.path.isfile(path):
            return path

    return None


def _free_port() -> int:
    with socket.socket(
        socket.AF_INET,
        socket.SOCK_STREAM,
    ) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_cdp(port: int, timeout_s: float) -> bool:
    url = f"http://127.0.0.1:{port}/json/version"
    end = time.time() + timeout_s

    while time.time() < end:
        try:
            with urllib.request.urlopen(
                url,
                timeout=1.5,
            ) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)

    return False


def _launch_cdp_chrome(
    playwright,
    cfg: dict,
    proxy_arg,
):
    executable = _find_chrome()
    if not executable:
        return None, None, None, None

    port = _free_port()
    profile = tempfile.mkdtemp(prefix="hohai_profile_")

    args = [
        executable,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--start-maximized",
        "--window-size=1920,1080",
        "--disable-infobars",
        "--hide-crash-restore-bubble",
        "--disable-dev-shm-usage",
        "--lang=zh-CN",
        "--disable-features=Translate",
    ]

    if truthy(os.environ.get("HOHAI_NO_SANDBOX", "")):
        args.append("--no-sandbox")

    if proxy_arg:
        args.append(
            f"--proxy-server={proxy_arg['server']}"
        )
    else:
        args.append("--no-proxy-server")

    args.append("about:blank")

    process = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not _wait_cdp(port, 40):
        try:
            process.terminate()
        except Exception:
            pass

        return None, None, None, None

    browser = playwright.chromium.connect_over_cdp(
        f"http://127.0.0.1:{port}"
    )

    context = (
        browser.contexts[0]
        if browser.contexts
        else browser.new_context()
    )

    page = (
        context.pages[0]
        if context.pages
        else context.new_page()
    )

    page.set_default_timeout(30000)

    proxy_text = (
        "走代理 " + proxy_arg["server"]
        if proxy_arg
        else "直连不走系统代理"
    )

    log(
        f"已接管真实 Chrome"
        f"（CDP {port}，无自动化标记，{proxy_text}）"
    )

    return browser, context, page, process


def browser_checkin(cfg: dict, token: str) -> dict:
    result = {
        "ok": False,
        "already": False,
        "amount": None,
        "currency": None,
        "reason": "",
    }

    if sync_playwright is None:
        result["reason"] = "未安装 patchright/playwright"
        return result

    base = cfg["base_url"].rstrip("/")
    headless = truthy(cfg.get("headless"))
    budget = max(
        60,
        int(cfg.get("timeout") or 180),
    )

    proxy = effective_proxy(cfg)
    proxy_arg = (
        {"server": proxy}
        if proxy
        else None
    )

    if proxy:
        log("浏览器使用 sing-box/固定代理出口")

    use_cdp = (
        truthy(cfg.get("use_cdp", "true"))
        and not headless
    )

    with sync_playwright() as playwright:
        chrome_process = None
        browser = None
        context = None
        page = None

        if use_cdp:
            (
                browser,
                context,
                page,
                chrome_process,
            ) = _launch_cdp_chrome(
                playwright,
                cfg,
                proxy_arg,
            )

        if browser is None:
            launch_kwargs = {
                "headless": headless,
                "args": ["--disable-infobars"],
            }

            try:
                browser = playwright.chromium.launch(
                    channel="chrome",
                    **launch_kwargs,
                )
            except Exception:
                log("未找到系统 Chrome，回退到内置 Chromium")
                browser = playwright.chromium.launch(
                    **launch_kwargs
                )

        if page is None:
            context = browser.new_context(
                viewport=None,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                proxy=proxy_arg,
            )

            context.add_init_script(STEALTH_JS)
            context.add_init_script(HOOK_JS)

            page = context.new_page()
            page.set_default_timeout(30000)

        def on_console(message):
            try:
                text = (message.text or "").lower()

                if (
                    (
                        "turnstile" in text
                        or "cloudflare" in text
                        or "challenge" in text
                    )
                    and message.type in ("error", "warning")
                ):
                    log(f"[console] {message.text[:180]}")
            except Exception:
                pass

        page.on("console", on_console)

        hits: list[dict] = []

        def on_response(response):
            try:
                if response.request.method.upper() != "POST":
                    return

                path = (
                    response.url
                    .split("?")[0]
                    .rstrip("/")
                )

                if not path.endswith("/api/checkin"):
                    return
            except Exception:
                return

            try:
                body = response.json()
            except Exception:
                body = {
                    "_raw": response.text()[:300]
                }

            hits.append({
                "status": response.status,
                "body": body,
            })

            log(
                f"捕获签到响应 POST HTTP {response.status}: "
                + json.dumps(
                    body,
                    ensure_ascii=False,
                )[:300]
            )

        page.on("response", on_response)

        try:
            log("打开登录页并注入 token ...")

            page.goto(
                base + "/login",
                wait_until="domcontentloaded",
                timeout=60000,
            )

            page.evaluate(
                "(t) => { localStorage.setItem('auth_token', t); }",
                token,
            )

            page.goto(
                base + "/dashboard",
                wait_until="domcontentloaded",
                timeout=60000,
            )

            entered = _wait_card(page, 40)

            if not entered and _is_login_page(page):
                log("token 未被接受，回退到表单登录")

                if _ui_login(page, cfg):
                    entered = _wait_card(page, 60)

            if not entered:
                result["reason"] = (
                    "未进入面板：token 失效或账号密码错误"
                )
                return result

            log("已进入面板")

            card_text = page.locator(CARD).inner_text()

            if "今日已签到" in card_text:
                result.update(
                    ok=True,
                    already=True,
                )
                log("今日已签到，随后关闭浏览器")
                return result

            clicked = False

            for selector in (
                f'{CARD} button:has-text("立即签到")',
                f"{CARD} button",
            ):
                try:
                    button = page.locator(selector).first
                    button.wait_for(
                        state="visible",
                        timeout=15000,
                    )
                    button.scroll_into_view_if_needed()
                    button.click(timeout=15000)

                    clicked = True
                    log("已点击「立即签到」")
                    break
                except Exception:
                    continue

            if not clicked:
                result["reason"] = "未找到「立即签到」按钮"
                return result

            deadline = time.time() + budget
            verification_token = None
            errors_handled = 0
            next_click = time.time() + 1.5
            last_note = 0.0
            reopened = 0

            while time.time() < deadline:
                try:
                    for hit in hits:
                        body = hit["body"]

                        if (
                            hit["status"] == 200
                            and body.get("success")
                            and "hasCheckedInToday" not in body
                        ):
                            result.update(
                                ok=True,
                                amount=body.get("amount"),
                                currency=body.get("currencyUnit"),
                                reason="前端提交成功",
                            )

                            if body.get("balance") is not None:
                                result["balance"] = body.get(
                                    "balance"
                                )

                            log(
                                "签到成功，奖励 "
                                f"{body.get('amount')} "
                                f"{body.get('currencyUnit')}，"
                                f"余额 {body.get('balance')}"
                            )
                            return result

                        if (
                            hit["status"] == 400
                            and body.get("hasCheckedIn")
                        ):
                            result.update(
                                ok=True,
                                already=True,
                                amount=body.get("amount"),
                            )

                            if body.get("balance") is not None:
                                result["balance"] = body.get(
                                    "balance"
                                )

                            log("重复签到：今日已签到")
                            return result

                    if (
                        "今日已签到"
                        in page.locator(CARD).inner_text()
                    ):
                        plain_hits = [
                            hit for hit in hits
                            if hit["status"] == 200
                        ]

                        if plain_hits:
                            body = plain_hits[-1]["body"]
                            result.update(
                                ok=True,
                                amount=body.get("amount"),
                            )

                            if body.get("balance") is not None:
                                result["balance"] = body.get(
                                    "balance"
                                )
                        else:
                            result.update(
                                ok=True,
                                already=True,
                            )

                        log("卡片显示「今日已签到」")
                        return result

                    verification_token = page.evaluate(
                        READ_TOKEN_JS
                    )

                    if verification_token:
                        log(
                            "已取得 Turnstile token"
                            f"（{len(verification_token)} 字节）"
                        )

                        time.sleep(5)

                        if hits:
                            continue

                        log(
                            "前端未自动提交，"
                            "脚本直接调用 /api/checkin"
                        )

                        result["turnstile_token"] = (
                            verification_token
                        )
                        return result

                    if time.time() - last_note > 10:
                        last_note = time.time()

                        try:
                            dialog = page.locator(
                                '[role="dialog"]'
                            )

                            if dialog.count():
                                text = (
                                    dialog.first
                                    .inner_text()
                                    .replace("\n", " / ")[:140]
                                )
                                log(f"弹窗：{text}")
                        except Exception:
                            pass

                    frames = _find_visible_cf_frames(page)

                    if (
                        frames
                        and _cf_checkbox_visible(page)
                        and time.time() >= next_click
                    ):
                        if _click_cf(page, frames[-1]):
                            next_click = time.time() + 6
                            time.sleep(
                                random.uniform(3, 5)
                            )
                            continue

                    errors = _vt_events(page).count("error")

                    if errors > errors_handled:
                        errors_handled = errors
                        log(
                            "Turnstile 返回验证失败，"
                            "重置组件重试"
                        )

                        if (
                            not _reset_turnstile(page)
                            and reopened < 3
                        ):
                            reopened += 1
                            log(
                                "重置无效，关闭弹窗重新打开"
                                f"（第 {reopened} 次）"
                            )

                            try:
                                page.locator(
                                    '[role="dialog"] '
                                    'button:has-text("取消")'
                                ).first.click(timeout=5000)
                            except Exception:
                                page.keyboard.press("Escape")

                            time.sleep(2)

                            try:
                                page.locator(
                                    f"{CARD} button"
                                ).first.click(timeout=10000)
                            except Exception:
                                pass

                        next_click = time.time() + 3
                        time.sleep(2)

                    time.sleep(1)

                except Exception as exc:
                    message = str(exc)

                    if (
                        "has been closed" in message
                        or "Target closed" in message
                        or "Target page" in message
                    ):
                        result["reason"] = (
                            "浏览器窗口被关闭，流程中断"
                        )
                        return result

                    raise

            bad_hits = [
                hit for hit in hits
                if not (
                    hit["status"] == 200
                    and hit["body"].get("success")
                )
            ]

            if bad_hits:
                bad = bad_hits[-1]
                body = bad["body"]

                detail = (
                    body.get("message")
                    or body.get("error")
                    or str(body)[:120]
                )

                result["reason"] = (
                    f"签到请求被拒 HTTP {bad['status']}: "
                    f"{detail}"
                )
            else:
                result["reason"] = (
                    "等待签到结果超时（Turnstile 未通过）"
                )

            result["turnstile_token"] = verification_token
            return result

        except Exception as exc:
            result["reason"] = f"浏览器流程异常：{exc}"
            return result

        finally:
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass

            if chrome_process is not None:
                try:
                    chrome_process.terminate()
                    chrome_process.wait(timeout=10)
                except Exception:
                    try:
                        chrome_process.kill()
                    except Exception:
                        pass

                log("真实 Chrome 已退出")


# ---------------------------------------------------------------- 单账号流程


def run_account(cfg: dict, args) -> dict:
    result = {
        "code": 1,
        "ok": False,
        "already": False,
        "amount": None,
        "currency": None,
        "balance": None,
        "reason": "",
    }

    session = make_session(cfg)

    token = (
        getattr(args, "token", "")
        or os.environ.get("HOHAI_TOKEN")
        or ""
    ).strip()

    if token:
        log("使用外部传入的 auth_token，跳过登录")
    else:
        if not cfg["username"] or not cfg["password"]:
            result["reason"] = (
                "缺少账号或密码"
                "（config.ini [accounts] / "
                "HOHAI_ACCOUNTS / HOHAI_USERNAME）"
            )
            log(result["reason"])
            return result

        try:
            token = api_login(session, cfg)
        except Exception as exc:
            log(str(exc))
            result["reason"] = f"登录异常：{exc}"
            return result

    status = api_status(session, cfg, token)

    log(
        "签到状态："
        + json.dumps(
            status,
            ensure_ascii=False,
        )[:300]
    )

    if status.get("hasCheckedInToday"):
        result.update(
            code=0,
            ok=True,
            already=True,
            amount=status.get("amount"),
            currency=status.get("currencyUnit"),
        )
        log("今日已签到")
        return result

    if args.status:
        result.update(
            code=0,
            ok=status.get("hasCheckedInToday"),
            reason="仅查询模式",
        )
        log("仅查询模式，结束")
        return result

    browser_result = browser_checkin(cfg, token)

    if (
        not browser_result.get("ok")
        and browser_result.get("turnstile_token")
    ):
        log("改用 API 直接提交 ...")

        code, body = api_checkin(
            session,
            cfg,
            token,
            browser_result["turnstile_token"],
        )

        log(
            f"API 提交结果 HTTP {code}: "
            + json.dumps(
                body,
                ensure_ascii=False,
            )[:300]
        )

        if code == 200 and body.get("success"):
            browser_result.update(
                ok=True,
                amount=body.get("amount"),
                currency=body.get("currencyUnit"),
            )

            if body.get("balance") is not None:
                browser_result["balance"] = body.get(
                    "balance"
                )

        elif code == 400 and body.get("hasCheckedIn"):
            browser_result.update(
                ok=True,
                already=True,
                amount=body.get("amount"),
            )

            if body.get("balance") is not None:
                browser_result["balance"] = body.get(
                    "balance"
                )

    if (
        browser_result.get("ok")
        and not browser_result.get("already")
    ):
        time.sleep(2)

        status_after = api_status(
            session,
            cfg,
            token,
        )

        log(
            "复核签到状态："
            + json.dumps(
                status_after,
                ensure_ascii=False,
            )[:300]
        )

        if not status_after.get("hasCheckedInToday"):
            browser_result.update(
                ok=False,
                reason="响应看似成功，但复核仍是未签到",
            )
        else:
            browser_result["amount"] = status_after.get(
                "amount",
                browser_result.get("amount"),
            )
            browser_result["currency"] = status_after.get(
                "currencyUnit",
                browser_result.get("currency"),
            )

    if browser_result.get("ok"):
        result.update(
            code=0,
            ok=True,
            already=bool(
                browser_result.get("already")
            ),
            amount=browser_result.get("amount"),
            currency=browser_result.get("currency"),
            balance=browser_result.get("balance"),
        )

        if not browser_result.get("already"):
            log(
                "签到成功："
                f"+{browser_result.get('amount')} "
                f"{browser_result.get('currency')}"
            )

        return result

    result["reason"] = (
        browser_result.get("reason")
        or "未知原因"
    )

    log(f"签到失败：{result['reason']}")
    return result


def _acc_text(result: dict) -> str:
    if result.get("ok") and result.get("already"):
        parts = ["今日已签到"]

        if result.get("amount") is not None:
            parts.append(
                f"今日奖励 +{result.get('amount')} "
                f"{result.get('currency') or ''}".rstrip()
            )

        if result.get("balance") is not None:
            parts.append(
                f"当前余额 {result.get('balance')} "
                f"{result.get('currency') or ''}".rstrip()
            )

        return "，".join(parts)

    if result.get("ok"):
        line = (
            "签到成功，奖励 "
            f"+{result.get('amount')} "
            f"{result.get('currency') or ''}"
        ).rstrip()

        if result.get("balance") is not None:
            line += (
                f"，当前余额 {result['balance']} "
                f"{result.get('currency') or ''}"
            ).rstrip()

        return line

    return (
        "失败："
        f"{result.get('reason') or '未知原因'}"
    )


# ---------------------------------------------------------------- 主流程


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HOHAI 每日签到（模拟点击，多账号）"
    )

    parser.add_argument(
        "--status",
        action="store_true",
        help="只查询签到状态，不签到",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="强制显示浏览器窗口",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="只测试浏览器能否启动",
    )
    parser.add_argument(
        "--token",
        default="",
        help="直接使用已有 auth_token",
    )
    parser.add_argument(
        "--account",
        default="",
        help="只跑指定账号：标签、用户名或序号（1 起）",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="列出已配置的账号后退出",
    )

    args = parser.parse_args()

    cfg = load_config()
    accounts = load_accounts(cfg)

    if args.list:
        log(f"共配置 {len(accounts)} 个账号：")

        for index, account in enumerate(accounts):
            extra = (
                "（覆盖："
                + ", ".join(
                    sorted(account["overrides"])
                )
                + "）"
                if account["overrides"]
                else ""
            )

            log(
                f"  {index + 1}. "
                f"[{account['label']}] "
                f"{_mask_account(account['username'])}"
                f"{extra}"
            )

        return 0

    if args.account:
        key = args.account.strip()
        picked = None

        if (
            key.isdigit()
            and 1 <= int(key) <= len(accounts)
        ):
            picked = [accounts[int(key) - 1]]

        if picked is None:
            picked = [
                account for account in accounts
                if (
                    account["label"] == key
                    or account["username"] == key
                )
            ]

        if not picked:
            log(
                f"找不到账号：{key}"
                "（可用 --list 查看）"
            )
            return 2

        accounts = picked

    LOG_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    STATE["logfile"] = (
        LOG_DIR
        / f"checkin_{datetime.now():%Y%m%d}.log"
    )

    log(
        "=== HOHAI 签到开始"
        f"（引擎 {ENGINE or '无'}，"
        f"账号 {len(accounts)} 个）==="
    )

    if args.smoke:
        if sync_playwright is None:
            log("未安装 patchright/playwright")
            return 1

        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(
                    channel="chrome",
                    headless=False,
                )

                page = (
                    browser.new_context()
                    .new_page()
                )

                page.goto(
                    cfg["base_url"] + "/login",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )

                log(
                    "浏览器可用，页面标题："
                    + page.title()
                )

                browser.close()
                return 0
            except Exception as exc:
                log(f"浏览器启动失败：{exc}")
                return 1

    if not accounts:
        log(
            "未配置任何账号：请在 "
            "config.ini [accounts] 段、"
            "[account.*] 段或环境变量 "
            "HOHAI_ACCOUNTS 中配置"
        )
        return 2

    delay_raw = str(
        cfg.get("account_delay") or ""
    ).strip()

    summary: list[tuple[str, dict]] = []
    started_at = time.time()

    for index, account in enumerate(accounts):
        account_cfg = dict(cfg)
        account_cfg.update(account["overrides"])
        account_cfg["username"] = account["username"]
        account_cfg["password"] = account["password"]

        if args.headed:
            account_cfg["headless"] = "false"

        STATE["account"] = account["label"]

        log(
            f"─── 账号 {index + 1}/{len(accounts)}："
            f"{account['label']} ───"
        )

        if effective_proxy(account_cfg):
            log(
                "本账号网络出口："
                + (
                    "sing-box 固定代理"
                    if account_cfg.get("singbox_proxy")
                    else "普通 proxy"
                )
            )

        result = run_account(
            account_cfg,
            args,
        )

        summary.append(
            (account["label"], result)
        )

        quiet_already = (
            result.get("ok")
            and result.get("already")
            and truthy(
                os.environ.get(
                    "HOHAI_QUIET_ALREADY",
                    "",
                )
            )
        )

        if quiet_already:
            log(
                "已签到且设置了 "
                "HOHAI_QUIET_ALREADY，"
                "跳过该账号通知"
            )
        else:
            notify(
                account_cfg,
                f"[{account['label']}] "
                f"HOHAI {_acc_text(result)}\n"
                f"时间："
                f"{datetime.now():%Y-%m-%d %H:%M:%S}",
            )

        if index < len(accounts) - 1:
            try:
                delay = (
                    float(delay_raw)
                    if delay_raw
                    else random.uniform(8, 20)
                )
            except ValueError:
                delay = random.uniform(8, 20)

            log(
                f"等待 {delay:.0f} 秒后"
                "处理下一个账号 ..."
            )
            time.sleep(delay)

    STATE["account"] = None

    success_count = sum(
        1
        for _, result in summary
        if result.get("code") == 0
    )

    lines = [
        (
            f"{'✓' if result.get('code') == 0 else '✗'} "
            f"{label}：{_acc_text(result)}"
        )
        for label, result in summary
    ]

    headline = (
        "HOHAI 多账号签到汇总："
        f"{success_count}/{len(summary)} 成功"
        f"（用时 {time.time() - started_at:.0f} 秒）"
    )

    log(headline)

    for line in lines:
        log("  " + line)

    if len(summary) > 1:
        notify(
            cfg,
            headline
            + "\n"
            + "\n".join(lines)
            + f"\n时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        )

    return (
        0
        if success_count == len(summary)
        else 1
    )


if __name__ == "__main__":
    sys.exit(main())
