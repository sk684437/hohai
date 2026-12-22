#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HOHAI 每日签到（SeleniumBase UC + sing-box 固定出口，参考 Auto-Renew-Bothosting 的出口与点击方式）"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("缺少依赖：pip install requests")

try:
    from seleniumbase import SB
except ImportError:
    SB = None

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0.0.0 Safari/537.36"
)

CARD = '[data-checkin-card="dashboard"]'

ACCOUNT_OVERRIDE_KEYS = (
    "proxy",
    "tg_bot_token",
    "tg_chat_id",
    "tg_proxy",
    "headless",
    "timeout",
)

READ_TOKEN_JS = """
try {
  if (
    window.turnstile &&
    typeof window.turnstile.getResponse === 'function'
  ) {
    var token = null;

    try {
      token = window.turnstile.getResponse();
    } catch (e) {}

    if (token && token.length > 30) {
      return token;
    }

    for (var i = 0; i < 6; i++) {
      try {
        var value = window.turnstile.getResponse(String(i));
        if (value && value.length > 30) {
          return value;
        }
      } catch (e) {}
    }
  }
} catch (e) {}

var inputs = document.querySelectorAll(
  'input[name="cf-turnstile-response"], input[id$="_response"]'
);

for (var j = 0; j < inputs.length; j++) {
  if (inputs[j].value && inputs[j].value.length > 30) {
    return inputs[j].value;
  }
}

return null;
"""

TS_COORDS_JS = """
function scanTurnstile(root, hits) {
  var frames;

  try {
    frames = root.querySelectorAll('iframe');
  } catch (e) {
    frames = [];
  }

  for (var i = 0; i < frames.length; i++) {
    var frame = frames[i];
    var src = frame.src || frame.getAttribute('src') || '';
    var rect = frame.getBoundingClientRect();

    if (
      src.indexOf('challenges.cloudflare.com') !== -1 &&
      rect.width > 10 &&
      rect.height > 10
    ) {
      hits.push({ kind: 'iframe', rect: rect });
    }
  }

  var all;

  try {
    all = root.querySelectorAll('*');
  } catch (e) {
    all = [];
  }

  for (var j = 0; j < all.length; j++) {
    if (all[j].shadowRoot) {
      try {
        scanTurnstile(all[j].shadowRoot, hits);
      } catch (e) {}
    }
  }

  for (var k = 0; k < frames.length; k++) {
    try {
      if (frames[k].contentDocument) {
        scanTurnstile(frames[k].contentDocument, hits);
      }
    } catch (e) {}
  }
}

var hits = [];
scanTurnstile(document, hits);

if (!hits.length) {
  var selectors = [
    '.cf-turnstile',
    '[id*="turnstile"]',
    '[class*="turnstile"]',
    'input[name="cf-turnstile-response"]'
  ];

  for (var s = 0; s < selectors.length; s++) {
    var nodes = document.querySelectorAll(selectors[s]);

    for (var n = 0; n < nodes.length; n++) {
      var rect = nodes[n].getBoundingClientRect();

      if (rect.width > 30 && rect.height > 20) {
        hits.push({ kind: 'container', rect: rect });
      }
    }
  }
}

if (!hits.length) {
  return null;
}

var best = hits[0];
var bestArea = best.rect.width * best.rect.height;

for (var h = 1; h < hits.length; h++) {
  var area = hits[h].rect.width * hits[h].rect.height;

  if (area > bestArea) {
    best = hits[h];
    bestArea = area;
  }
}

var box = best.rect;

return {
  kind: best.kind,
  cx: Math.round(box.left + Math.min(30, box.width / 2)),
  cy: Math.round(box.top + box.height / 2),
  width: Math.round(box.width),
  height: Math.round(box.height),
  screenX: window.screenX || 0,
  screenY: window.screenY || 0,
  outerHeight: window.outerHeight || 0,
  innerHeight: window.innerHeight || 0
};
"""

TS_DEBUG_JS = """
function collectFrames(root, out) {
  var frames;

  try {
    frames = root.querySelectorAll('iframe');
  } catch (e) {
    frames = [];
  }

  for (var i = 0; i < frames.length; i++) {
    var rect = frames[i].getBoundingClientRect();
    out.push({
      src: String(
        frames[i].src ||
        frames[i].getAttribute('src') ||
        ''
      ).slice(0, 140),
      w: Math.round(rect.width),
      h: Math.round(rect.height),
      x: Math.round(rect.left),
      y: Math.round(rect.top)
    });
  }

  var all;

  try {
    all = root.querySelectorAll('*');
  } catch (e) {
    all = [];
  }

  for (var j = 0; j < all.length; j++) {
    if (all[j].shadowRoot) {
      try {
        collectFrames(all[j].shadowRoot, out);
      } catch (e) {}
    }
  }

  for (var k = 0; k < frames.length; k++) {
    try {
      if (frames[k].contentDocument) {
        collectFrames(frames[k].contentDocument, out);
      }
    } catch (e) {}
  }
}

var out = [];
collectFrames(document, out);

var widgets = document.querySelectorAll(
  '.cf-turnstile, [id*="turnstile"], [class*="turnstile"], ' +
  'input[name="cf-turnstile-response"]'
);
var summary = [];

for (var t = 0; t < widgets.length; t++) {
  var rect = widgets[t].getBoundingClientRect();
  summary.push({
    tag: widgets[t].tagName,
    id: widgets[t].id || '',
    cls: String(widgets[t].className || '').slice(0, 80),
    w: Math.round(rect.width),
    h: Math.round(rect.height)
  });
}

return {
  frameCount: out.length,
  frames: out.slice(0, 8),
  turnstileCount: summary.length,
  turnstile: summary.slice(0, 8),
  hasTurnstile: !!window.turnstile
};
"""

SUBMIT_JS = """
var done = arguments[arguments.length - 1];
var authToken = arguments[0];
var verificationToken = arguments[1];

fetch('/api/checkin', {
  method: 'POST',
  headers: {
    'Authorization': 'Bearer ' + authToken,
    'Content-Type': 'application/json'
  },
  body: JSON.stringify({
    verificationToken: verificationToken
  })
})
  .then(function (response) {
    return response.text().then(function (text) {
      var body;

      try {
        body = JSON.parse(text);
      } catch (e) {
        body = { _raw: text.slice(0, 300) };
      }

      done({
        status: response.status,
        body: body
      });
    });
  })
  .catch(function (error) {
    done({
      status: 0,
      body: { message: String(error) }
    });
  });
"""

STATE = {
    "logfile": None,
    "account": None,
}


def _acct_tag() -> str:
    account = STATE.get("account")
    return f"[{account}] " if account else ""


def log(message: str) -> None:
    line = (
        f"[{datetime.now():%Y-%m-%d %H:%M:%S}] "
        f"{_acct_tag()}{message}"
    )
    print(line, flush=True)

    if STATE["logfile"]:
        try:
            with open(
                STATE["logfile"],
                "a",
                encoding="utf-8",
            ) as file:
                file.write(line + "\n")
        except Exception:
            pass


def _mask_account(username: str) -> str:
    username = (username or "").strip()

    if not username:
        return "***"

    digest = hashlib.md5(
        username.encode("utf-8")
    ).hexdigest()[:4]

    if "@" in username:
        local, _, domain = username.partition("@")
        local_part = (
            local[:1] + "***"
            if local
            else "***"
        )
        domain_part = (
            domain[:1] + "***"
            if domain
            else "***"
        )
        return f"{local_part}@{domain_part}#{digest}"

    return f"{username[:1]}***#{digest}"


def _display_label(label: str, username: str) -> str:
    label = (label or "").strip()

    if not label or label == username or "@" in label:
        return _mask_account(username)

    return label


# ---------------------------------------------------------------- 配置


def load_config() -> dict:
    config = {
        "base_url": "https://tv.hohai.eu.org",
        "username": "",
        "password": "",
        "headless": "false",
        "timeout": "180",
        "proxy": "",
        "tg_bot_token": "",
        "tg_chat_id": "",
        "tg_proxy": "",
        "use_cdp": "true",
        "account_delay": "",
    }

    ini_path = ROOT / "config.ini"

    if ini_path.exists():
        parser = configparser.ConfigParser()
        parser.read(ini_path, encoding="utf-8")

        if parser.has_section("hohai"):
            for key, value in parser.items("hohai"):
                config[key.strip()] = value.strip()

    env_map = {
        "HOHAI_BASE_URL": "base_url",
        "HOHAI_USERNAME": "username",
        "HOHAI_PASSWORD": "password",
        "HOHAI_HEADLESS": "headless",
        "HOHAI_TIMEOUT": "timeout",
        "HOHAI_PROXY": "proxy",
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
        "HOHAI_PROXY_SERVER": "proxy",
        "PROXY_SERVER": "proxy",
    }

    for env_name, key in env_map.items():
        value = os.environ.get(env_name)

        if value:
            config[key] = value.strip()

    return config


def _split_user_pass(raw: str) -> tuple[str, str]:
    raw = (raw or "").strip()

    if ":" in raw:
        username, password = raw.split(":", 1)
        return username.strip(), password.strip()

    return raw, ""


def load_accounts(config: dict) -> list[dict]:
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
            log(
                f"账号 {_mask_account(username)} "
                "重复配置，忽略后出现的"
            )
            return

        seen.add(username)

        entries.append({
            "label": _display_label(label, username),
            "username": username,
            "password": (password or "").strip(),
            "overrides": overrides or {},
        })

    ini_path = ROOT / "config.ini"
    parser = configparser.ConfigParser()

    if ini_path.exists():
        parser.read(ini_path, encoding="utf-8")

    if parser.has_section("accounts"):
        for key, value in parser.items("accounts"):
            username, password = _split_user_pass(value)
            add(key.strip(), username, password)

    env_accounts = os.environ.get(
        "HOHAI_ACCOUNTS",
        "",
    ).strip()

    if env_accounts:
        for item in re.split(r"[;\r\n]+", env_accounts):
            item = item.strip()

            if not item:
                continue

            username, password = _split_user_pass(item)
            add(username, username, password)

    for section in parser.sections():
        match = re.match(
            r"^account\.(.+)$",
            section,
            re.IGNORECASE,
        )

        if not match:
            continue

        label = match.group(1).strip()
        username = parser.get(
            section,
            "username",
            fallback="",
        ).strip()
        password = parser.get(
            section,
            "password",
            fallback="",
        ).strip()

        overrides = {
            key: parser.get(section, key, fallback="").strip()
            for key in ACCOUNT_OVERRIDE_KEYS
            if parser.get(section, key, fallback="").strip()
        }

        target = next(
            (
                entry
                for entry in entries
                if entry["username"] == username and username
            ),
            None,
        )

        if target:
            target["overrides"].update(overrides)
            target["label"] = _display_label(label, username)
            log(
                f"账号 {_mask_account(username)} "
                "的覆盖配置已合并"
                f"（标签 {target['label']}）"
            )
        else:
            add(label, username, password, overrides)

    if not entries and config.get("username"):
        add(
            "default",
            config["username"],
            config["password"],
        )

    return entries


def truthy(value) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------- HTTP


def make_session(config: dict) -> requests.Session:
    session = requests.Session()
    session.trust_env = False

    session.headers.update({
        "User-Agent": DEFAULT_UA,
        "Accept": "application/json, text/plain, */*",
        "Origin": config["base_url"],
        "Referer": config["base_url"] + "/login",
    })

    if config.get("proxy"):
        session.proxies = {
            "http": config["proxy"],
            "https": config["proxy"],
        }

    return session


def api_login(session: requests.Session, config: dict) -> str:
    url = config["base_url"].rstrip("/") + "/api/auth/login"

    response = session.post(
        url,
        json={
            "userName": config["username"],
            "password": config["password"],
            "rememberMe": True,
        },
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
        + _mask_account(user.get("userName") or config["username"])
    )
    return token


def api_status(
    session: requests.Session,
    config: dict,
    token: str,
) -> dict:
    url = config["base_url"].rstrip("/") + "/api/checkin/status"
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


def notify(config: dict, text: str) -> None:
    bot_token = config.get("tg_bot_token")
    chat_id = config.get("tg_chat_id")

    if not bot_token or not chat_id:
        return

    proxy = (
        config.get("tg_proxy")
        or config.get("proxy")
        or ""
    ).strip()

    session = requests.Session()
    session.trust_env = False

    if proxy:
        session.proxies = {"http": proxy, "https": proxy}

    try:
        response = session.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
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


# ---------------------------------------------------------------- 浏览器工具


def _wait_card_sb(sb, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s

    while time.time() < deadline:
        try:
            if sb.is_element_present(CARD):
                return True
        except Exception:
            pass
        time.sleep(0.5)

    return False


def _is_login_page_sb(sb) -> bool:
    try:
        return (
            sb.is_element_present('input[type="password"]')
            and sb.is_element_present('button[type="submit"]')
        )
    except Exception:
        return False


def _ui_login_sb(sb, config: dict) -> bool:
    try:
        _sb_fill(sb, 'input[type="text"]', config["username"])
        _sb_fill(sb, 'input[type="password"]', config["password"])
        _sb_click(sb, 'button[type="submit"]')
        log("已提交表单登录")
        return True
    except Exception as exc:
        log(f"表单登录失败：{exc}")
        return False


def _sb_fill(sb, selector: str, text: str) -> None:
    try:
        sb.type(selector, text)
        return
    except Exception:
        pass

    try:
        sb.input(selector, text)
        return
    except Exception:
        pass

    from selenium.webdriver.common.by import By

    element = sb.driver.find_element(By.CSS_SELECTOR, selector)
    element.clear()
    element.send_keys(text)


def _sb_click(sb, selector: str, by=None, timeout: int = 15) -> None:
    from selenium.webdriver.common.by import By

    if by is None:
        by = By.XPATH if selector.lstrip().startswith(("/", "(", "./")) else By.CSS_SELECTOR

    sb.click(selector, by=by, timeout=timeout)


def _click_checkin_button_sb(sb) -> bool:
    selectors = [
        (
            "xpath",
            '//*[@data-checkin-card="dashboard"]//button['
            'contains(normalize-space(.), "立即签到")]',
        ),
        (
            "xpath",
            '//*[@data-checkin-card="dashboard"]//button',
        ),
        ("css selector", CARD + " button"),
    ]

    for by, selector in selectors:
        try:
            from selenium.webdriver.common.by import By

            target_by = By.XPATH if by == "xpath" else By.CSS_SELECTOR
            sb.click(selector, by=target_by, timeout=15)
            log("已点击「立即签到」")
            return True
        except Exception:
            continue

    return False


def _close_dialog_sb(sb) -> None:
    try:
        _sb_click(
            sb,
            '//*[@role="dialog"]//button[contains(., "取消")]',
            timeout=5,
        )
        return
    except Exception:
        pass

    try:
        sb.driver.execute_script(
            """
            var dialog = document.querySelector('[role="dialog"]');
            if (dialog) {
              var button = dialog.querySelector('button');
              if (button) { button.click(); }
            }
            """
        )
    except Exception:
        pass


def _read_token_sb(sb):
    try:
        value = sb.driver.execute_script(READ_TOKEN_JS)
        if isinstance(value, str):
            value = value.strip()
            if len(value) > 30:
                return value
    except Exception:
        pass

    return None


def _turnstile_coords_sb(sb):
    try:
        coords = sb.driver.execute_script(TS_COORDS_JS)
        return coords if isinstance(coords, dict) else None
    except Exception:
        return None


def _activate_window() -> None:
    if os.name == "nt":
        return

    for name in (
        "chrome",
        "chromium",
        "Chromium",
        "Chrome",
        "google-chrome",
    ):
        try:
            result = subprocess.run(
                [
                    "xdotool",
                    "search",
                    "--onlyvisible",
                    "--class",
                    name,
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )
            wids = [
                wid
                for wid in result.stdout.strip().split("\n")
                if wid.strip()
            ]

            if wids:
                subprocess.run(
                    [
                        "xdotool",
                        "windowactivate",
                        "--sync",
                        wids[0],
                    ],
                    timeout=3,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                return
        except Exception:
            pass

    try:
        subprocess.run(
            ["xdotool", "getactivewindow", "windowactivate"],
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _system_click(x: int, y: int) -> bool:
    if os.name == "nt":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.SetCursorPos(int(x), int(y))
            time.sleep(0.08)
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.03)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            return True
        except Exception:
            return False

    _activate_window()

    try:
        subprocess.run(
            [
                "xdotool",
                "mousemove",
                "--sync",
                str(int(x)),
                str(int(y)),
            ],
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.15)
        subprocess.run(
            ["xdotool", "click", "1"],
            timeout=2,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        try:
            subprocess.run(
                f"xdotool mousemove {int(x)} {int(y)} click 1",
                shell=True,
                timeout=3,
            )
            return True
        except Exception:
            return False


def _click_turnstile_sb(sb, coords: dict) -> bool:
    try:
        cx = int(coords.get("cx", 0))
        cy = int(coords.get("cy", 0))
        ax = cx + int(coords.get("screenX", 0))
        ay = (
            cy
            + int(coords.get("screenY", 0))
            + int(coords.get("outerHeight", 0))
            - int(coords.get("innerHeight", 0))
        )
        log(f"底层点击 Turnstile ({ax}, {ay})")

        if _system_click(ax, ay):
            return True
    except Exception as exc:
        log(f"底层点击失败：{exc}")

    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
            cx = int(coords.get("cx", 0))
            cy = int(coords.get("cy", 0))
            log(f"CDP 坐标点击 Turnstile ({cx}, {cy})")
            sb.cdp.gui_click_x_y(cx, cy)
            return True
    except Exception:
        pass

    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            log("兜底调用 sb.cdp.click_captcha()")
            sb.cdp.click_captcha()
            return True
    except Exception:
        pass

    return False


def _reset_turnstile_sb(sb) -> bool:
    try:
        return bool(sb.driver.execute_script(
            """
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
            """
        ))
    except Exception:
        return False


def _browser_submit(sb, auth_token: str, verification_token: str) -> dict:
    try:
        data = sb.driver.execute_async_script(
            SUBMIT_JS,
            auth_token,
            verification_token,
        )
        if isinstance(data, dict):
            return data
        return {
            "status": 0,
            "body": {"message": "浏览器提交无响应"},
        }
    except Exception as exc:
        return {
            "status": 0,
            "body": {"message": f"浏览器提交异常：{exc}"},
        }


# ---------------------------------------------------------------- 浏览器签到


def browser_checkin(config: dict, token: str) -> dict:
    result = {
        "ok": False,
        "already": False,
        "amount": None,
        "currency": None,
        "reason": "",
    }

    if SB is None:
        result["reason"] = (
            "未安装 seleniumbase（pip install seleniumbase）"
        )
        return result

    base = config["base_url"].rstrip("/")
    headless = truthy(config.get("headless"))
    budget = max(60, int(config.get("timeout") or 180))
    proxy = (config.get("proxy") or "").strip()

    sb_kwargs = {
        "uc": True,
        "headless": headless,
        "locale_code": "zh-CN",
    }

    if proxy:
        sb_kwargs["proxy"] = proxy
        log(f"SeleniumBase UC 使用代理：{proxy}")

    try:
        with SB(**sb_kwargs) as sb:
            try:
                sb.driver.set_script_timeout(40)
            except Exception:
                pass

            log("打开登录页并注入 token ...")
            sb.open(base + "/login")

            try:
                sb.wait_for_ready_state_complete()
            except Exception:
                pass

            sb.driver.execute_script(
                "window.localStorage.setItem('auth_token', arguments[0]);",
                token,
            )

            sb.open(base + "/dashboard")

            try:
                sb.wait_for_ready_state_complete()
            except Exception:
                pass

            try:
                chrome_ip = sb.driver.execute_async_script(
                    """
                    var done = arguments[arguments.length - 1];
                    fetch('https://api.ipify.org')
                      .then(function (r) { return r.text(); })
                      .then(function (t) { done((t || '').trim()); })
                      .catch(function () { done(''); });
                    """
                )

                if chrome_ip:
                    log(f"Chrome 实际出口 IP：{chrome_ip}")
            except Exception as exc:
                log(f"Chrome 出口 IP 检测失败：{exc}")

            entered = _wait_card_sb(sb, 40)

            if not entered and _is_login_page_sb(sb):
                log("token 未被接受，回退到表单登录")

                if _ui_login_sb(sb, config):
                    entered = _wait_card_sb(sb, 60)

            if not entered:
                result["reason"] = (
                    "未进入面板：token 失效或账号密码错误"
                )
                return result

            log("已进入面板")

            try:
                card_text = sb.get_text(CARD)
            except Exception:
                card_text = ""

            if "今日已签到" in card_text:
                result.update(ok=True, already=True)
                log("今日已签到，随后关闭浏览器")
                return result

            if not _click_checkin_button_sb(sb):
                result["reason"] = "未找到「立即签到」按钮"
                return result

            deadline = time.time() + budget
            next_click = time.time() + 6
            last_dialog = ""
            last_dialog_log = ""
            reopened = 0
            last_diag = 0.0
            next_cdp_click = time.time() + 15

            while time.time() < deadline:
                try:
                    try:
                        if "今日已签到" in sb.get_text(CARD):
                            result.update(ok=True, already=True)
                            log("卡片显示「今日已签到」")
                            return result
                    except Exception:
                        pass

                    verify_token = _read_token_sb(sb)

                    if verify_token:
                        log(
                            "已取得 Turnstile token"
                            f"（{len(verify_token)} 字节）"
                        )
                        time.sleep(1)
                        log("在浏览器内调用 /api/checkin")
                        submitted = _browser_submit(
                            sb,
                            token,
                            verify_token,
                        )
                        status = int(submitted.get("status") or 0)
                        body = submitted.get("body") or {}

                        log(
                            f"浏览器内签到响应 HTTP {status}: "
                            + json.dumps(
                                body,
                                ensure_ascii=False,
                            )[:300]
                        )

                        if status == 200 and body.get("success"):
                            result.update(
                                ok=True,
                                amount=body.get("amount"),
                                currency=body.get("currencyUnit"),
                                reason="浏览器内提交成功",
                            )

                            if body.get("balance") is not None:
                                result["balance"] = body.get("balance")

                            return result

                        if status == 400 and body.get("hasCheckedIn"):
                            result.update(
                                ok=True,
                                already=True,
                                amount=body.get("amount"),
                            )

                            if body.get("balance") is not None:
                                result["balance"] = body.get("balance")

                            return result

                        result["reason"] = (
                            body.get("message")
                            or body.get("error")
                            or body.get("_raw")
                            or f"浏览器内提交失败 HTTP {status}"
                        )
                        return result

                    dialog_text = ""
                    dialog_visible = False

                    try:
                        dialog_visible = sb.is_element_present('[role="dialog"]')
                        if dialog_visible:
                            dialog_text = sb.get_text('[role="dialog"]') or ""
                            dialog_text = re.sub(
                                r"\s+",
                                " ",
                                dialog_text,
                            ).strip()
                    except Exception:
                        pass

                    if dialog_text and dialog_text != last_dialog_log:
                        last_dialog_log = dialog_text
                        log(f"弹窗：{dialog_text[:160]}")

                    failed = any(
                        text in dialog_text
                        for text in (
                            "验证失败",
                            "验证错误",
                            "请重试",
                            "验证已过期",
                        )
                    )

                    if failed and dialog_text != last_dialog:
                        last_dialog = dialog_text
                        log("Turnstile 返回验证失败，关闭弹窗重新尝试")

                        reopened += 1

                        if reopened > 3:
                            result["reason"] = (
                                "Turnstile 验证失败"
                                "（节点 IP 可能被 Cloudflare 风控）"
                            )
                            log(result["reason"])
                            return result

                        log(f"重新打开签到弹窗（第 {reopened} 次）")
                        _close_dialog_sb(sb)
                        time.sleep(2)

                        if reopened >= 2:
                            log("刷新面板后重新打开签到弹窗")
                            try:
                                sb.driver.refresh()
                                sb.wait_for_ready_state_complete()
                            except Exception:
                                pass

                            _wait_card_sb(sb, 30)
                            time.sleep(1)

                            try:
                                if "今日已签到" in sb.get_text(CARD):
                                    result.update(ok=True, already=True)
                                    log("刷新后显示「今日已签到」")
                                    return result
                            except Exception:
                                pass

                        _click_checkin_button_sb(sb)
                        next_click = time.time() + 6
                        time.sleep(3)
                        continue

                    if not failed:
                        last_dialog = ""

                    if not failed and time.time() >= next_click:
                        coords = _turnstile_coords_sb(sb)

                        if coords:
                            if _click_turnstile_sb(sb, coords):
                                next_click = time.time() + 20
                                continue
                        elif time.time() - last_diag > 10:
                            last_diag = time.time()

                            try:
                                diag = sb.driver.execute_script(TS_DEBUG_JS)
                                log(
                                    "Turnstile 定位诊断："
                                    + json.dumps(
                                        diag,
                                        ensure_ascii=False,
                                    )[:400]
                                )
                            except Exception as exc:
                                log(f"Turnstile 定位诊断失败：{exc}")

                            try:
                                if (
                                    hasattr(sb, "cdp")
                                    and hasattr(sb.cdp, "click_captcha")
                                    and time.time() >= next_cdp_click
                                ):
                                    next_cdp_click = time.time() + 15
                                    log("尝试 sb.cdp.click_captcha() 兜底")
                                    sb.cdp.click_captcha()
                            except Exception as exc:
                                log(f"cdp click_captcha 失败：{exc}")

                    time.sleep(1)

                except Exception as exc:
                    message = str(exc).lower()

                    if (
                        "has been closed" in message
                        or "target closed" in message
                        or "no such window" in message
                    ):
                        result["reason"] = "浏览器窗口被关闭，流程中断"
                        return result

                    log(f"浏览器循环异常：{exc}")
                    time.sleep(1)

            result["reason"] = "等待签到结果超时（Turnstile 未通过）"
            return result

    except Exception as exc:
        result["reason"] = f"浏览器流程异常：{exc}"
        return result


# ---------------------------------------------------------------- 单账号流程


def run_account(config: dict, args) -> dict:
    result = {
        "code": 1,
        "ok": False,
        "already": False,
        "amount": None,
        "currency": None,
        "balance": None,
        "reason": "",
    }

    session = make_session(config)
    expected_ip = os.environ.get("HOHAI_EXPECTED_IP", "").strip()

    if expected_ip and not config.get("proxy"):
        result["reason"] = "已要求固定出口，但未检测到 PROXY_SERVER"
        log(result["reason"])
        return result

    if config.get("proxy"):
        try:
            actual_ip = session.get(
                "https://api.ipify.org",
                timeout=20,
            ).text.strip()
            log(f"当前签到出口 IP：{actual_ip}")

            if expected_ip and actual_ip != expected_ip:
                result["reason"] = (
                    f"签到出口 IP 不一致：实际 {actual_ip}，"
                    f"期望 {expected_ip}"
                )
                log(result["reason"])
                return result
        except Exception as exc:
            result["reason"] = f"获取签到出口 IP 失败：{exc}"
            log(result["reason"])
            return result

    token = (
        getattr(args, "token", "")
        or os.environ.get("HOHAI_TOKEN")
        or ""
    ).strip()

    if token:
        log("使用外部传入的 auth_token，跳过登录")
    else:
        if not config["username"] or not config["password"]:
            result["reason"] = (
                "缺少账号或密码（config.ini [accounts] / "
                "HOHAI_ACCOUNTS / HOHAI_USERNAME）"
            )
            log(result["reason"])
            return result

        try:
            token = api_login(session, config)
        except Exception as exc:
            log(str(exc))
            result["reason"] = f"登录异常：{exc}"
            return result

    status = api_status(session, config, token)
    log("签到状态：" + json.dumps(status, ensure_ascii=False)[:300])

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

    browser_result = browser_checkin(config, token)

    if browser_result.get("ok") and not browser_result.get("already"):
        time.sleep(2)
        status_after = api_status(session, config, token)
        log(
            "复核签到状态："
            + json.dumps(status_after, ensure_ascii=False)[:300]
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
            already=bool(browser_result.get("already")),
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

    result["reason"] = browser_result.get("reason") or "未知原因"
    log(f"签到失败：{result['reason']}")
    return result


def _acc_text(result: dict) -> str:
    if result.get("ok") and result.get("already"):
        parts = ["今日已签到"]

        if result.get("amount") is not None:
            parts.append(
                (
                    f"今日奖励 +{result.get('amount')} "
                    f"{result.get('currency') or ''}"
                ).rstrip()
            )

        if result.get("balance") is not None:
            parts.append(
                (
                    f"当前余额 {result.get('balance')} "
                    f"{result.get('currency') or ''}"
                ).rstrip()
            )

        return "，".join(parts)

    if result.get("ok"):
        line = (
            f"签到成功，奖励 +{result.get('amount')} "
            f"{result.get('currency') or ''}"
        ).rstrip()

        if result.get("balance") is not None:
            line += (
                f"，当前余额 {result['balance']} "
                f"{result.get('currency') or ''}"
            ).rstrip()

        return line

    return f"失败：{result.get('reason') or '未知原因'}"


# ---------------------------------------------------------------- 主流程


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HOHAI 每日签到（SeleniumBase UC，多账号）"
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
        help="直接使用已有 auth_token（调试用）",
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
    config = load_config()
    accounts = load_accounts(config)

    if args.list:
        log(f"共配置 {len(accounts)} 个账号：")

        for index, account in enumerate(accounts):
            extra = (
                "（覆盖："
                + ", ".join(sorted(account["overrides"]))
                + "）"
                if account["overrides"]
                else ""
            )
            log(
                f"  {index + 1}. [{account['label']}] "
                f"{_mask_account(account['username'])}{extra}"
            )

        return 0

    if args.account:
        key = args.account.strip()
        picked = None

        if key.isdigit() and 1 <= int(key) <= len(accounts):
            picked = [accounts[int(key) - 1]]

        if picked is None:
            picked = [
                account
                for account in accounts
                if (
                    account["label"] == key
                    or account["username"] == key
                )
            ]

        if not picked:
            log(f"找不到账号：{key}（可用 --list 查看）")
            return 2

        accounts = picked

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    STATE["logfile"] = (
        LOG_DIR / f"checkin_{datetime.now():%Y%m%d}.log"
    )

    log(
        "=== HOHAI 签到开始"
        f"（引擎 SeleniumBase UC，账号 {len(accounts)} 个）==="
    )

    if args.smoke:
        if SB is None:
            log("未安装 seleniumbase")
            return 1

        sb_kwargs = {
            "uc": True,
            "headless": False,
            "locale_code": "zh-CN",
        }

        if config.get("proxy"):
            sb_kwargs["proxy"] = config["proxy"]

        try:
            with SB(**sb_kwargs) as sb:
                sb.open(config["base_url"] + "/login")
                sb.wait_for_ready_state_complete()
                log(f"浏览器可用，页面标题：{sb.driver.title}")
            return 0
        except Exception as exc:
            log(f"浏览器启动失败：{exc}")
            return 1

    if not accounts:
        log(
            "未配置任何账号：请在 config.ini [accounts] 段、"
            "[account.*] 段或环境变量 HOHAI_ACCOUNTS 中配置"
        )
        return 2

    delay_raw = str(config.get("account_delay") or "").strip()
    summary: list[tuple[str, dict]] = []
    started_at = time.time()

    for index, account in enumerate(accounts):
        account_config = dict(config)
        account_config.update(account["overrides"])
        account_config["username"] = account["username"]
        account_config["password"] = account["password"]

        if args.headed:
            account_config["headless"] = "false"

        STATE["account"] = account["label"]
        log(
            f"─── 账号 {index + 1}/{len(accounts)}："
            f"{account['label']} ───"
        )

        result = run_account(account_config, args)
        summary.append((account["label"], result))

        quiet_already = (
            result.get("ok")
            and result.get("already")
            and truthy(os.environ.get("HOHAI_QUIET_ALREADY", ""))
        )

        if quiet_already:
            log(
                "已签到且设置了 HOHAI_QUIET_ALREADY，"
                "跳过该账号通知"
            )
        else:
            notify(
                account_config,
                (
                    f"[{account['label']}] HOHAI {_acc_text(result)}\n"
                    f"时间：{datetime.now():%Y-%m-%d %H:%M:%S}"
                ),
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

            log(f"等待 {delay:.0f} 秒后处理下一个账号 ...")
            time.sleep(delay)

    STATE["account"] = None

    success_count = sum(
        1 for _, result in summary if result.get("code") == 0
    )
    lines = [
        ("✓" if result.get("code") == 0 else "✗")
        + f" {label}：{_acc_text(result)}"
        for label, result in summary
    ]
    headline = (
        f"HOHAI 多账号签到汇总：{success_count}/{len(summary)} 成功"
        f"（用时 {time.time() - started_at:.0f} 秒）"
    )

    log(headline)

    for line in lines:
        log("  " + line)

    if len(summary) > 1:
        notify(
            config,
            (
                headline
                + "\n"
                + "\n".join(lines)
                + f"\n时间：{datetime.now():%Y-%m-%d %H:%M:%S}"
            ),
        )

    return 0 if success_count == len(summary) else 1


if __name__ == "__main__":
    sys.exit(main())
