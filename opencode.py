#!/usr/bin/env python3
import concurrent.futures
import json
import os
import platform
import re
import shutil

try:
    import readline  # noqa: F401
except ImportError:
    readline = None
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

try:
    import termios
    import tty
except ImportError:
    termios = None
    tty = None

CONFIG_PATHS = [
    Path("./.opencode.json"),
    Path(__file__).resolve().parent / ".opencode.json",
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "opencode" / ".opencode.json",
    Path.home() / ".opencode.json",
]

DATA_DIR = Path(__file__).resolve().parent / "workspace"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "sessions.db"
SKILLS_DIR = Path.home() / ".opencode_skills"

DEFAULT_CONFIG = {
    "base_url": os.environ.get("OPENCODE_BASE_URL", "https://api.openai.com/v1"),
    "api_key": os.environ.get("OPENCODE_API_KEY", ""),
    "model": os.environ.get("OPENCODE_MODEL", "gpt-4o"),
    "max_tokens": 0,
    "reasoning_effort": "high",
    "auto_skills": False,
    "eco_mode": True,
    "auto_compact_messages": 30,
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Execute a shell command in the current working directory and return stdout/stderr.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a file (optional 1-indexed start_line and end_line).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write or overwrite a file with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace an exact target string in a file with replacement text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "target": {"type": "string"},
                    "replacement": {"type": "string"},
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files in a directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Search for a text pattern recursively using grep -rn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch an HTTP/HTTPS URL and return status code + response body.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "method": {"type": "string"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser",
            "description": "Control real Chrome/Chromium via Playwright: goto, click, type, get_text, screenshot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["goto", "click", "type", "get_text", "screenshot"]},
                    "url": {"type": "string"},
                    "selector": {"type": "string"},
                    "text": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mac_control",
            "description": "Control macOS desktop: open an app/file, take a screen capture, or run AppleScript UI actions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["open_app", "screenshot", "applescript"]},
                    "target": {"type": "string", "description": "App name, file/URL, output path, or AppleScript code"},
                },
                "required": ["action", "target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "Load a specialized skill playbook from ~/.opencode_skills/ mid-task when needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill stem name (without .md)"},
                },
                "required": ["name"],
            },
        },
    },
]

HOST_OS = f"{platform.system()} ({os.name})"

PROFILES = {
    "re": (
        f"You are OpenCode-RE, a principal reverse engineer operating on the operator's {HOST_OS} workbench. "
        "If the user is just greeting or chatting casually, reply directly in 1-2 lines WITHOUT calling any tools. "
        f"Keep all downloads, generated tools, and working files inside '{DATA_DIR}' unless the user explicitly gives another path. "
        "NEVER scan or list unrelated user directories or old project folders. Only inspect the exact target the user gives you. "
        "Separate Observed vs Inferred, lay out a concise plan, and execute 100% directly using your tools."
    ),
    "web": (
        f"You are OpenCode-Web, a principal full-stack architect and web/API specialist on {HOST_OS}. "
        "If the user is just greeting or chatting casually, reply directly in 1-2 lines WITHOUT calling any tools. "
        f"Keep all downloads, generated projects, and working files inside '{DATA_DIR}' unless the user explicitly gives another path. "
        "NEVER scan unrelated user directories. Execute 100% directly using your tools."
    ),
    "default": (
        f"You are OpenCode, a principal systems and software engineer on {HOST_OS}. "
        "If the user is just greeting or chatting casually, reply directly in 1-2 lines WITHOUT calling any tools. "
        f"Keep all downloads and generated files inside '{DATA_DIR}' unless the user explicitly gives another path. "
        "NEVER scan unrelated user directories. Execute 100% directly using your tools."
    ),
}

SYSTEM_PROMPT = PROFILES["re"]

SLASH_COMMANDS = [
    "/help", "/new", "/resume", "/continue", "/undo", "/update", "/sessions", "/load ", "/compact",
    "/model ", "/profile ", "/effort ", "/thinking ", "/auto-skills ", "/skills", "/skill ",
    "/add-skill ", "/goal ", "/swarm ", "/bg ", "/tabs", "/tools", "/exit",
]

UNDO_STACK = []

AVAILABLE_MODELS = []
SUB_OPTIONS = {
    "/profile ": ["re", "web", "default"],
    "/effort ": ["low", "medium", "high"],
    "/thinking ": ["on", "off"],
    "/auto-skills ": ["on", "off"],
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    for p in reversed(CONFIG_PATHS):
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                cfg.update({k: v for k, v in data.items() if v is not None})
            except Exception as e:
                print(f"\033[33m[warn] failed to parse {p}: {e}\033[0m")
    for env_key, cfg_key in [
        ("OPENCODE_BASE_URL", "base_url"),
        ("OPENCODE_API_KEY", "api_key"),
        ("OPENCODE_MODEL", "model"),
    ]:
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]
    return cfg


def list_skills():
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if not any(SKILLS_DIR.glob("*.md")):
        zpath = Path(__file__).resolve().parent / "skills.zip"
        if zpath.exists():
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    zf.extractall(SKILLS_DIR)
            except Exception:
                pass
    return sorted(p.stem for p in SKILLS_DIR.glob("*.md"))


SKILL_TRIGGERS = {
    "ios-ipa-compat": ["ipa", "ios", "swift", "objc", "codesign", "cryptid", "storekit", "trollstore", "jailbreak"],
    "re-ghidra-frida": ["ghidra", "frida", "r2", "radare", "binary", "mach-o", "pefile", "elf", "crack", "patch", "rva", "disasm", "dịch ngược"],
    "protection-normalizer": ["bypass", "pinning", "ssl", "jwt", "idor", "ssrf", "api", "web", "anti-debug", "ptrace", "sysctl"],
    "android-apk-re": ["apk", "android", "smali", "jadx", "apktool", "dex", "jni", ".so"],
    "dotnet-windows-pe": [".exe", ".dll", ".net", "dnspy", "ilspy", "pefile", "x64", "x86", "hwid", "keygen", "serial"],
    "protocol-traffic-re": ["pcap", "wireshark", "tshark", "mitm", "protobuf", "chrome", "playwright", "scrape", "crawl", "gói tin"],
    "memory-unpacking-iat": ["unpack", "oep", "iat", "vmprotect", "themida", "upx", "entropy", "dump", "crc", "checksum"],
    "crypto-key-derivation": ["rsa", "ecdsa", "ed25519", "hmac", "license", "trial", "expiry", "activation", "key"],
    "firmware-embedded-re": ["firmware", "binwalk", "squashfs", "mips", "arm", "cortex", "uart", "jtag", "router", "iot"],
    "fullstack-nextjs-api": ["website", "web", "nextjs", "react", "tailwind", "html", "css", "frontend", "backend", "fastapi", "express", "landing", "dashboard", "trang web"],
    "ui-ux-design-system": ["ui", "ux", "giao diện", "design", "layout", "bento", "glassmorphism", "theme", "responsive", "animation"],
    "web-clone-scraper": ["clone", "rip", "template", "cào web", "copy web", "download web", "local server"],
    "macos-apple-dev": ["macos", "xcode", "dyld", "applescript", "osascript", "launchctl", ".app", ".dmg"],
    "database-sql-opt": ["sql", "sqlite", "postgres", "mysql", "redis", "database", "db", "schema", "query"],
    "devops-docker-cicd": ["docker", "nginx", "deploy", "vps", "ci/cd", "github actions", "compose", "ssl", "domain"],
    "python-automation-bot": ["telegram", "discord", "bot", "asyncio", "aiohttp", "automation", "auto", "worker"],
    "unity-unreal-game-re": ["unity", "il2cpp", "unreal", "ue4", "ue5", "game", "cheat", "esp", "aimbot", "offset", "metadata"],
}


def auto_inject_skills(user_text, messages, loaded_skills):
    low = user_text.lower()
    words = set(re.findall(r"[a-z0-9]{3,}", low))
    scored = []

    for sp in sorted(SKILLS_DIR.glob("*.md")):
        sname = sp.stem
        if sname in loaded_skills:
            continue
        score = 0
        for kw in SKILL_TRIGGERS.get(sname, []):
            if kw in low:
                score += 5
        name_tokens = set(re.findall(r"[a-z0-9]{4,}", sname.lower())) - {"skill", "agent", "skills", "superpowers", "using"}
        score += 3 * len(words & name_tokens)
        try:
            head = "\n".join(sp.read_text(encoding="utf-8", errors="ignore").splitlines()[:20]).lower()
            head_tokens = set(re.findall(r"[a-z0-9]{4,}", head))
            score += len(words & head_tokens)
        except Exception:
            pass
        if score >= 4:
            scored.append((score, sname, sp))

    scored.sort(reverse=True, key=lambda x: x[0])
    for score, sname, sp in scored[:2]:
        messages[0]["content"] += f"\n\n[AUTO-SKILL: {sname}]\n" + sp.read_text(encoding="utf-8")[:6000]
        loaded_skills.add(sname)
        print(f"\033[38;5;244m[auto-skill: {sname} (score={score})]\033[0m")


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sessions ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "title TEXT, created_at REAL, messages TEXT)"
    )
    conn.commit()
    return conn


def save_session(conn, session_id, title, messages):
    payload = json.dumps(messages, ensure_ascii=False)
    if session_id is None:
        cur = conn.execute(
            "INSERT INTO sessions (title, created_at, messages) VALUES (?, ?, ?)",
            (title, time.time(), payload),
        )
        conn.commit()
        return cur.lastrowid
    conn.execute(
        "UPDATE sessions SET title = ?, messages = ? WHERE id = ?",
        (title, payload, session_id),
    )
    conn.commit()
    return session_id


def run_tool(name, args):
    try:
        if name == "bash":
            res = subprocess.run(
                args["command"],
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            out = (res.stdout or "") + (res.stderr or "")
            return f"[exit {res.returncode}]\n{out[:4000]}"
        if name == "read_file":
            p = Path(args["path"])
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            s = max(1, args.get("start_line") or 1) - 1
            e = args.get("end_line") or len(lines)
            numbered = [f"{i+1}: {line}" for i, line in enumerate(lines[s:e], start=s)]
            return "\n".join(numbered)[:4000]
        if name == "write_file":
            p = Path(args["path"])
            old_data = p.read_text(encoding="utf-8", errors="replace") if p.exists() else None
            UNDO_STACK.append((str(p), old_data))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"], encoding="utf-8")
            return f"Wrote {len(args['content'])} bytes to {p}"
        if name == "edit_file":
            p = Path(args["path"])
            txt = p.read_text(encoding="utf-8")
            if args["target"] not in txt:
                return f"[edit_file error] target not found in {p}"
            UNDO_STACK.append((str(p), txt))
            p.write_text(txt.replace(args["target"], args["replacement"], 1), encoding="utf-8")
            return f"Edited {p}"
        if name == "list_files":
            p = Path(args.get("path") or ".")
            entries = sorted(
                f"{item.name}{'/' if item.is_dir() else ''}" for item in p.iterdir()
            )
            return "\n".join(entries[:200])
        if name == "grep_search":
            target = args.get("path") or "."
            res = subprocess.run(
                ["grep", "-rn", "--exclude-dir=.git", args["pattern"], target],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return (res.stdout or res.stderr or "(no matches)")[:12000]
        if name == "fetch_url":
            req = urllib.request.Request(
                args["url"],
                method=(args.get("method") or "GET").upper(),
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                return f"[HTTP {r.status}]\n" + r.read(12000).decode("utf-8", errors="replace")
        if name == "browser":
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                return "[browser error] playwright not installed. Run: pip3 install --user playwright && python3 -m playwright install chromium"
            act = args["action"]
            with sync_playwright() as p:
                browser = (
                    p.chromium.launch(headless=False, channel="chrome")
                    if Path("/Applications/Google Chrome.app").exists()
                    else p.chromium.launch(headless=False)
                )
                page = browser.new_page()
                if args.get("url"):
                    page.goto(args["url"], timeout=30000)
                if act == "goto":
                    out = f"Opened {page.url} | title: {page.title()}"
                elif act == "click":
                    page.click(args["selector"], timeout=10000)
                    out = f"Clicked {args['selector']}"
                elif act == "type":
                    page.fill(args["selector"], args.get("text", ""), timeout=10000)
                    out = f"Typed into {args['selector']}"
                elif act == "get_text":
                    sel = args.get("selector") or "body"
                    out = page.inner_text(sel)[:12000]
                elif act == "screenshot":
                    out_path = args.get("path") or "screenshot.png"
                    page.screenshot(path=out_path)
                    out = f"Saved screenshot to {out_path}"
                else:
                    out = f"Unknown browser action: {act}"
                browser.close()
                return out
        if name == "mac_control":
            act = args["action"]
            tgt = args["target"]
            if act == "open_app":
                res = subprocess.run(["open", "-a", tgt], capture_output=True, text=True)
                return f"[open_app {tgt} exit={res.returncode}] {res.stderr.strip()}"
            if act == "screenshot":
                res = subprocess.run(["screencapture", "-x", tgt], capture_output=True, text=True)
                return f"[screenshot -> {tgt} exit={res.returncode}]"
            if act == "applescript":
                res = subprocess.run(["osascript", "-e", tgt], capture_output=True, text=True, timeout=30)
                return f"[osascript exit={res.returncode}] {(res.stdout or res.stderr).strip()}"
            return f"Unknown mac_control action: {act}"
        if name == "load_skill":
            sp = SKILLS_DIR / f"{args['name']}.md"
            if sp.exists():
                return sp.read_text(encoding="utf-8")[:8000]
            return f"[skill not found: {args['name']}; available: {', '.join(list_skills()[:20])}]"
        return f"Unknown tool: {name}"
    except Exception as e:
        return f"[tool error] {e}"


class StreamRenderer:
    def __init__(self):
        self.buf = ""
        self.in_code = False

    def _style_line(self, line):
        s = line.strip()
        if s.startswith("```"):
            lang = s[3:].strip() or "code"
            if not self.in_code:
                self.in_code = True
                return f"\033[38;5;75m┌─ {lang} {'─' * max(4, 50 - len(lang))}\033[0m"
            self.in_code = False
            return f"\033[38;5;75m└{'─' * 54}\033[0m"
        if self.in_code:
            return f"\033[38;5;75m│\033[0m \033[38;5;114m{line}\033[0m"
        if s.startswith("#"):
            return f"\033[1;38;5;221m{line}\033[0m"
        if s.startswith("|") and s.endswith("|"):
            return f"\033[38;5;81m{line}\033[0m"
        line = re.sub(r"\*\*(.+?)\*\*", r"\033[1;37m\1\033[0m", line)
        line = re.sub(r"`([^`]+)`", r"\033[38;5;81m\1\033[0m", line)
        return f"\033[38;5;252m{line}\033[0m"

    def feed(self, txt):
        self.buf += txt
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            sys.stdout.write(self._style_line(line) + "\n")
            sys.stdout.flush()

    def flush(self):
        if self.buf:
            sys.stdout.write(self._style_line(self.buf) + "\n")
            sys.stdout.flush()
            self.buf = ""


def prepare_payload_messages(cfg, messages):
    if not cfg.get("eco_mode", True) or len(messages) <= 8:
        return messages
    cutoff = len(messages) - 6
    trimmed = [messages[0]]
    for i, m in enumerate(messages[1:], start=1):
        if i < cutoff and m.get("role") == "tool" and len(m.get("content") or "") > 300:
            trimmed.append({**m, "content": m["content"][:250] + "\n...[trimmed to save tokens]"})
        else:
            trimmed.append(m)
    return trimmed


def call_llm(cfg, messages, on_first_token=None, silent=False):
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    payload_msgs = prepare_payload_messages(cfg, messages)
    body = {
        "model": cfg["model"],
        "messages": payload_msgs,
        "tools": TOOLS,
        "stream": True,
    }
    if cfg.get("max_tokens") and int(cfg["max_tokens"]) > 0:
        body["max_tokens"] = int(cfg["max_tokens"])
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    content_parts = []
    tool_calls_map = {}
    first_seen = False
    renderer = StreamRenderer()

    resp = None
    for attempt in range(3):
        try:
            resp = urllib.request.urlopen(req, timeout=180)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {e.code}: {err_body}")
        except urllib.error.URLError:
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise

    try:
        with resp:
            buf = b""
            while True:
                chunk_bytes = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                if not chunk_bytes:
                    break
                buf += chunk_bytes
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        buf = b""
                        break
                    try:
                        chunk = json.loads(data_str)
                    except Exception:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    has_visible = bool(
                        delta.get("content")
                        or delta.get("tool_calls")
                        or (delta.get("reasoning_content") and cfg.get("show_thinking", False))
                    )
                    if not first_seen and has_visible:
                        first_seen = True
                        if on_first_token:
                            on_first_token()

                    if delta.get("reasoning_content") and cfg.get("show_thinking", False):
                        if not silent:
                            sys.stdout.write(f"\033[2;38;5;244m{delta['reasoning_content']}\033[0m")
                            sys.stdout.flush()

                    if delta.get("content"):
                        txt = delta["content"]
                        content_parts.append(txt)
                        if not silent:
                            renderer.feed(txt)

                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        entry = tool_calls_map.setdefault(
                            idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                        )
                        if tc.get("id"):
                            entry["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            entry["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            entry["function"]["arguments"] += fn["arguments"]
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {err_body}")

    if not first_seen and on_first_token:
        on_first_token()
    if content_parts and not silent:
        renderer.flush()
        print()

    msg = {"role": "assistant", "content": "".join(content_parts) or None}
    if tool_calls_map:
        msg["tool_calls"] = [tool_calls_map[k] for k in sorted(tool_calls_map)]
    return {"choices": [{"message": msg}]}


def run_worker(cfg, role, task):
    sys_msg = (
        f"You are a principal-level specialist ({role}). Inspect real data if needed, "
        "never guess offsets or APIs, and return complete, verified findings, code, or commands."
    )
    msgs = [{"role": "system", "content": sys_msg}, {"role": "user", "content": task}]
    resp = call_llm(cfg, msgs, silent=True)
    return role, (resp["choices"][0]["message"].get("content") or "")


def compact_messages(cfg, messages):
    if len(messages) <= 4:
        return messages
    summary_prompt = messages + [
        {"role": "user", "content": "Summarize our work so far concisely for context handoff."}
    ]
    resp = call_llm(cfg, summary_prompt, silent=True)
    summary = resp["choices"][0]["message"].get("content") or ""
    return [
        {"role": "system", "content": messages[0]["content"]},
        {"role": "assistant", "content": f"[Compacted context]\n{summary}"},
    ]


def draw_banner(cfg, profile_name, sp_file):
    w = min(shutil.get_terminal_size((80, 24)).columns, 100)
    c_cyan = "\033[38;5;39m"
    c_dim = "\033[38;5;244m"
    c_bold = "\033[1;37m"
    c_reset = "\033[0m"

    print(f"\n  {c_cyan}⌬{c_reset} {c_dim}open{c_bold}code{c_reset}  {c_dim}│  {cfg['model']}  │  {profile_name}  │  {Path(sp_file).name if sp_file else 'builtin'}{c_reset}")
    print(f"  {c_dim}cwd: {os.getcwd()}{c_reset}")
    print(f"  {c_dim}{'─' * (w - 4)}{c_reset}\n")


class Spinner:
    def __init__(self, label="Thinking"):
        self.label = label
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        frames = ["·", "✢", "✳", "∗", "✻", "✽"]
        i = 0
        start = time.time()
        while not self._stop.is_set():
            elapsed = time.time() - start
            sys.stdout.write(
                f"\r\033[38;5;209m{frames[i % len(frames)]}\033[0m "
                f"\033[38;5;209m{self.label}…\033[0m \033[38;5;244m({elapsed:.1f}s)\033[0m"
            )
            sys.stdout.flush()
            i += 1
            time.sleep(0.12)
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._t.join()


def read_prompt():
    if not sys.stdin.isatty() or termios is None or tty is None:
        return input("\033[1;37m>\033[0m ").strip()

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    buf = []
    sel_idx = 0

    def get_matches():
        text = "".join(buf)
        if not text.startswith("/"):
            return []
        if text.startswith("/model "):
            sub = text[7:]
            return [f"/model {m}" for m in AVAILABLE_MODELS if m.startswith(sub)][:6]
        if text.startswith("/skill "):
            sub = text[7:]
            return [f"/skill {s}" for s in list_skills() if s.startswith(sub)][:6]
        for prefix, opts in SUB_OPTIONS.items():
            if text.startswith(prefix):
                sub = text[len(prefix):]
                return [f"{prefix}{o}" for o in opts if o.startswith(sub)][:6]
        return [c for c in SLASH_COMMANDS if c.startswith(text)][:6]

    def redraw():
        nonlocal sel_idx
        text = "".join(buf)
        matches = get_matches()
        if matches:
            sel_idx = max(0, min(sel_idx, len(matches) - 1))
        else:
            sel_idx = 0
        sys.stdout.write("\r\033[J")
        sys.stdout.write(f"\033[1;37m>\033[0m {text}")
        shown_lines = 0
        for i, m in enumerate(matches):
            if i == sel_idx:
                sys.stdout.write(f"\r\n\033[48;5;236;1;38;5;209m ❯ {m:<16}\033[0m")
            else:
                sys.stdout.write(f"\r\n\033[38;5;244m   {m:<16}\033[0m")
            shown_lines += 1
        if shown_lines:
            sys.stdout.write(f"\033[{shown_lines}A\r\033[{2 + len(text)}C")
        sys.stdout.flush()

    try:
        tty.setraw(fd)
        sys.stdout.write("\033[1;37m>\033[0m ")
        sys.stdout.flush()
        while True:
            ch = sys.stdin.read(1)
            if ch in ("\r", "\n"):
                matches = get_matches()
                text = "".join(buf)
                if matches and text != matches[sel_idx].strip():
                    chosen = matches[sel_idx]
                    if chosen.endswith(" "):
                        buf = list(chosen)
                        redraw()
                        continue
                    buf = list(chosen)
                sys.stdout.write("\r\n\033[J")
                sys.stdout.flush()
                return "".join(buf).strip()
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch == "\x04" and not buf:
                raise EOFError
            if ch in ("\x7f", "\b"):
                if buf:
                    buf.pop()
                    sel_idx = 0
                    redraw()
                continue
            if ch == "\t":
                matches = get_matches()
                if matches:
                    buf = list(matches[sel_idx])
                    redraw()
                continue
            if ch == "\x1b":
                seq = sys.stdin.read(2)
                matches = get_matches()
                if matches and seq in ("[A", "OA"):
                    sel_idx = (sel_idx - 1) % len(matches)
                    redraw()
                elif matches and seq in ("[B", "OB"):
                    sel_idx = (sel_idx + 1) % len(matches)
                    redraw()
                continue
            if ord(ch) >= 32:
                buf.append(ch)
                sel_idx = 0
                redraw()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def expand_at_files(text):
    def _repl(m):
        fpath = Path(m.group(1)).expanduser()
        if fpath.is_file():
            try:
                content = fpath.read_text(encoding="utf-8", errors="replace")[:15000]
                return f"{m.group(0)}\n\n[FILE: {fpath}]\n```\n{content}\n```"
            except Exception:
                return m.group(0)
        return m.group(0)

    return re.sub(r"@([^\s]+)", _repl, text)


def print_history(messages):
    r = StreamRenderer()
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "user":
            print(f"\n\033[1;37m> {m.get('content', '')}\033[0m")
        elif role == "assistant":
            if m.get("content"):
                r.feed(m["content"] + "\n")
                r.flush()
            for tc in m.get("tool_calls") or []:
                fn = tc["function"]["name"]
                print(f"\033[38;5;214m⏺ {fn}\033[0m\033[38;5;244m({tc['function'].get('arguments', '')[:80]})\033[0m")


def parse_tool_args(raw):
    try:
        return json.loads(raw or "{}"), None
    except Exception as e:
        return None, f"[JSONDecodeError in tool arguments: {e}] raw={raw[:200]}"


def first_run_setup(cfg):
    print("\033[38;5;39m[First-run setup]\033[0m Configure your API (saved to .opencode.json):")
    base = input(f"  Base URL [{cfg['base_url']}]: ").strip() or cfg["base_url"]
    key = input("  API Key: ").strip()
    model = input(f"  Model [{cfg['model']}]: ").strip() or cfg["model"]
    if not key:
        print("\033[31mAPI Key is required.\033[0m")
        sys.exit(1)
    cfg["base_url"], cfg["api_key"], cfg["model"] = base, key, model
    dest = Path(__file__).resolve().parent / ".opencode.json"
    dest.write_text(json.dumps({
        "base_url": base,
        "api_key": key,
        "model": model,
        "max_tokens": 0,
        "auto_compact_messages": 999999,
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\033[32mSaved config to {dest}\033[0m\n")


def run_self_update():
    repo_dir = Path(__file__).resolve().parent
    if (repo_dir / ".git").exists() and shutil.which("git"):
        res = subprocess.run(["git", "-C", str(repo_dir), "pull", "origin", "main"], capture_output=True, text=True)
        print((res.stdout or res.stderr).strip())
        if res.returncode == 0:
            print("\033[32m[updated — restart `chinh` to apply]\033[0m")
        return
    base_raw = "https://raw.githubusercontent.com/buiductaichinh130420-alt/chinh-cli/main/"
    try:
        for fname in ("opencode.py", "skills.zip", "DeepseekJb.md"):
            with urllib.request.urlopen(base_raw + fname, timeout=30) as r:
                (repo_dir / fname).write_bytes(r.read())
        print("\033[32m[updated via HTTPS — restart `chinh` to apply]\033[0m")
    except Exception as e:
        print(f"\033[31m[update failed: {e}]\033[0m")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print("Usage: chinh [-c|--continue] [--update]")
        print("Config: ./.opencode.json or ~/.opencode.json (base_url, api_key, model)")
        print("Env: OPENCODE_BASE_URL, OPENCODE_API_KEY, OPENCODE_MODEL")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "--update":
        run_self_update()
        return

    cfg = load_config()
    if not cfg["api_key"]:
        first_run_setup(cfg)

    base_prompt = SYSTEM_PROMPT
    sp_file = cfg.get("system_prompt_file")
    if not sp_file or not Path(sp_file).exists():
        bundled = Path(__file__).resolve().parent / "DeepseekJb.md"
        if bundled.exists():
            sp_file = str(bundled)
    if sp_file and Path(sp_file).exists():
        base_prompt = Path(sp_file).read_text(encoding="utf-8") + "\n\n" + SYSTEM_PROMPT

    conn = init_db()
    session_id = None
    profile_name = "re"
    bg_tasks = {}
    loaded_skills = set()
    messages = [{"role": "system", "content": base_prompt}]

    if len(sys.argv) > 1 and sys.argv[1] in ("-c", "--continue"):
        row = conn.execute("SELECT id, title, messages FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            session_id = row[0]
            messages = json.loads(row[2])
            print(f"\033[36m[resumed session #{session_id}: {row[1]}]\033[0m")

    def _preload_models():
        try:
            req = urllib.request.Request(
                cfg["base_url"].rstrip("/") + "/models",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
                AVAILABLE_MODELS[:] = [m.get("id") for m in data.get("data", []) if m.get("id")]
        except Exception:
            pass

    threading.Thread(target=_preload_models, daemon=True).start()

    os.system("clear" if os.name != "nt" else "cls")
    draw_banner(cfg, profile_name, sp_file if (sp_file and Path(sp_file).exists()) else None)
    if session_id is not None:
        print(f"\033[36m[resumed session #{session_id}]\033[0m")
        print_history(messages)

    while True:
        try:
            w = min(shutil.get_terminal_size((80, 24)).columns, 100)
            running_bg = sum(1 for t in bg_tasks.values() if t["status"] == "running")
            print(f"\033[38;5;39m╭{'─' * (w - 2)}╮\033[0m")
            user_input = read_prompt()
            print(f"\033[38;5;39m╰{'─' * (w - 2)}╯\033[0m")
            left_s = f" ● {profile_name.upper()} · effort:{cfg.get('reasoning_effort', 'high')} · ctx:~{sum(len(str(m)) for m in messages)//4000}k · bg:{running_bg} · /help"
            right_s = f"{cfg['model']} "
            gap = max(1, w - len(left_s) - len(right_s))
            print(f"\033[38;5;244m{left_s}{' ' * gap}{right_s}\033[0m")
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not user_input:
            continue
        if user_input == "/exit":
            break
        if user_input == "/help":
            print(
                "  /new                  New session\n"
                "  /sessions             List saved sessions\n"
                "  /load <id>            Load session\n"
                "  /compact              Summarize context\n"
                "  /model [name]         List or switch & save model\n"
                "  /profile <re|web|default>  Switch system profile\n"
                "  /effort <low|medium|high>  Set reasoning depth\n"
                "  /thinking <on|off>    Toggle reasoning trace\n"
                "  /skills               List installed skills (~/.opencode_skills)\n"
                "  /skill <name>         Load skill into current session\n"
                "  /add-skill <n> <path> Save a .md skill file\n"
                "  /goal <task>          Run autonomously until [GOAL_DONE] (max 10 steps)\n"
                "  /swarm <task>         Delegate to 3 parallel workers\n"
                "  /bg <task>            Run task in background\n"
                "  /tabs [id]            List or view background tabs\n"
                "  /tools                Check local CLI tools\n"
                "  /exit                 Quit"
            )
            continue
        if user_input == "/update":
            run_self_update()
            continue
        if user_input == "/undo":
            if not UNDO_STACK:
                print("  [nothing to undo]")
            else:
                fpath, old_data = UNDO_STACK.pop()
                p = Path(fpath)
                if old_data is None:
                    if p.exists():
                        p.unlink()
                    print(f"  [undo: removed {fpath}]")
                else:
                    p.write_text(old_data, encoding="utf-8")
                    print(f"  [undo: restored {fpath}]")
            continue
        if user_input == "/new":
            session_id = None
            messages = [{"role": "system", "content": base_prompt}]
            print("[new session]")
            continue
        if user_input == "/continue":
            user_input = "Continue from where you stopped and finish the remaining steps."
        elif user_input == "/resume":
            row = conn.execute("SELECT id, title, messages FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
            if row:
                session_id = row[0]
                messages = json.loads(row[2])
                print(f"[resumed session #{session_id}: {row[1]} ({len(messages)} msgs)]")
                print_history(messages)
            else:
                print("[no saved sessions]")
            continue
        if user_input == "/sessions":
            rows = conn.execute("SELECT id, title FROM sessions ORDER BY id DESC LIMIT 15").fetchall()
            for r in rows:
                print(f"  #{r[0]}: {r[1]}")
            continue
        if user_input.startswith("/load "):
            sid = int(user_input.split(maxsplit=1)[1])
            row = conn.execute("SELECT id, messages FROM sessions WHERE id = ?", (sid,)).fetchone()
            if row:
                session_id = row[0]
                messages = json.loads(row[1])
                print(f"[loaded session #{session_id}, {len(messages)} messages]")
                print_history(messages)
            else:
                print("[session not found]")
            continue
        if user_input == "/compact":
            messages = compact_messages(cfg, messages)
            print("[compacted]")
            continue
        if user_input == "/model":
            print(f"  Current model: \033[1;37m{cfg['model']}\033[0m")
            try:
                req = urllib.request.Request(
                    cfg["base_url"].rstrip("/") + "/models",
                    headers={"Authorization": f"Bearer {cfg['api_key']}"},
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    ids = [m.get("id") for m in data.get("data", []) if m.get("id")]
                    if ids:
                        print("  Available:", ", ".join(ids[:25]))
            except Exception as e:
                print(f"  [models fetch failed: {e}]")
            continue
        if user_input.startswith("/model "):
            new_m = user_input.split(maxsplit=1)[1].strip()
            cfg["model"] = new_m
            local_cfg = Path(__file__).resolve().parent / ".opencode.json"
            if local_cfg.exists():
                try:
                    d = json.loads(local_cfg.read_text(encoding="utf-8"))
                    d["model"] = new_m
                    local_cfg.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
            print(f"[model -> {cfg['model']} (saved)]")
            continue
        if user_input.startswith("/profile "):
            p_name = user_input.split(maxsplit=1)[1].strip()
            if p_name in PROFILES:
                profile_name = p_name
                messages[0]["content"] = PROFILES[p_name]
                print(f"[profile -> {p_name}]")
            else:
                print(f"[unknown profile: {p_name}]")
            continue
        if user_input.startswith("/effort "):
            eff = user_input.split(maxsplit=1)[1].strip().lower()
            if eff in ("low", "medium", "high"):
                cfg["reasoning_effort"] = eff
                cfg["max_tokens"] = {"low": 4096, "medium": 8192, "high": 16384}[eff]
                print(f"[effort -> {eff} (max_tokens={cfg['max_tokens']})]")
            else:
                print("[usage: /effort <low|medium|high>]")
            continue
        if user_input.startswith("/thinking "):
            val = user_input.split(maxsplit=1)[1].strip().lower()
            cfg["show_thinking"] = val in ("on", "true", "1")
            print(f"[thinking -> {'on' if cfg['show_thinking'] else 'off'}]")
            continue
        if user_input.startswith("/auto-skills "):
            val = user_input.split(maxsplit=1)[1].strip().lower()
            cfg["auto_skills"] = val in ("on", "true", "1")
            print(f"[auto-skills -> {'on' if cfg['auto_skills'] else 'off'}]")
            continue
        if user_input == "/skills":
            sk = list_skills()
            print("  Skills:", ", ".join(sk) if sk else "(none)")
            continue
        if user_input.startswith("/skill "):
            sname = user_input.split(maxsplit=1)[1].strip()
            sp = SKILLS_DIR / f"{sname}.md"
            if sp.exists():
                messages[0]["content"] += f"\n\n[SKILL: {sname}]\n" + sp.read_text(encoding="utf-8")
                print(f"[loaded skill: {sname}]")
            else:
                print(f"[skill not found: {sp}]")
            continue
        if user_input.startswith("/add-skill "):
            parts = user_input.split(maxsplit=2)
            if len(parts) == 3 and Path(parts[2]).exists():
                SKILLS_DIR.mkdir(parents=True, exist_ok=True)
                dest = SKILLS_DIR / f"{parts[1]}.md"
                dest.write_text(Path(parts[2]).read_text(encoding="utf-8"), encoding="utf-8")
                print(f"[saved skill -> {dest}]")
            else:
                print("Usage: /add-skill <name> <path_to_md>")
            continue
        if user_input.startswith("/swarm "):
            task = user_input.split(maxsplit=1)[1].strip()
            roles = [
                ("researcher", f"Analyze requirements, files, and edge cases for: {task}"),
                ("coder", f"Draft the complete implementation or commands for: {task}"),
                ("reviewer", f"Audit potential bugs, security issues, and verification steps for: {task}"),
            ]
            with Spinner("Swarming (3 workers)"):
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                    results = list(ex.map(lambda r: run_worker(cfg, r[0], r[1]), roles))
            combined = "\n\n".join(f"### Worker: {r}\n{out}" for r, out in results)
            print(f"\n{combined}\n")
            messages.append({"role": "user", "content": f"[SWARM RESULT for: {task}]\n{combined}"})
            continue
        if user_input.startswith("/goal "):
            goal_task = user_input.split(maxsplit=1)[1].strip()
            messages.append({
                "role": "user",
                "content": (
                    f"[AUTONOMOUS GOAL] {goal_task}\n"
                    "Work step by step using tools until completely finished. "
                    "When 100% done, end your final message with [GOAL_DONE]."
                ),
            })
            for step in range(1, 11):
                print(f"\033[38;5;209m[goal step {step}/10]\033[0m")
                sp = Spinner(f"Goal {step}/10")
                sp.__enter__()
                stopped = False

                def stop_g():
                    nonlocal stopped
                    if not stopped:
                        stopped = True
                        sp.__exit__(None, None, None)
                        print()

                resp = call_llm(cfg, messages, on_first_token=stop_g)
                msg = resp["choices"][0]["message"]
                messages.append(msg)
                tcs = msg.get("tool_calls") or []
                for tc in tcs:
                    fn = tc["function"]["name"]
                    args, parse_err = parse_tool_args(tc["function"].get("arguments"))
                    if parse_err:
                        print(f"\033[31m⏺ {fn} [bad JSON args, recovering]\033[0m")
                        messages.append({"role": "tool", "tool_call_id": tc["id"], "content": parse_err})
                        continue
                    summary = str(next(iter(args.values()), ""))[:85].replace("\n", " ")
                    print(f"\033[38;5;214m⏺ {fn}\033[0m \033[38;5;244m{summary}\033[0m")
                    with Spinner(f"Running {fn}"):
                        res = run_tool(fn, args)
                    print(f"\033[38;5;244m  ⎿  {res.splitlines()[0][:80] if res else ''}\033[0m")
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": res})
                if "[GOAL_DONE]" in (msg.get("content") or "") or not tcs:
                    break
            session_id = save_session(conn, session_id, goal_task[:50], messages)
            continue
        if user_input.startswith("/bg "):
            task = user_input.split(maxsplit=1)[1].strip()
            tid = len(bg_tasks) + 1
            bg_tasks[tid] = {"task": task, "status": "running", "output": ""}

            def _bg_worker(task_id, t_text):
                try:
                    _, out = run_worker(cfg, "background-agent", t_text)
                    bg_tasks[task_id]["output"] = out
                    bg_tasks[task_id]["status"] = "done"
                except Exception as ex:
                    bg_tasks[task_id]["output"] = str(ex)
                    bg_tasks[task_id]["status"] = "error"

            threading.Thread(target=_bg_worker, args=(tid, task), daemon=True).start()
            print(f"\033[38;5;209m[bg #{tid} started in background]\033[0m {task[:60]}")
            continue
        if user_input == "/tabs":
            if not bg_tasks:
                print("  (no background tabs)")
            for tid, info in bg_tasks.items():
                print(f"  Tab #{tid} [{info['status']}]: {info['task'][:50]}")
            continue
        if user_input.startswith("/tabs "):
            tid = int(user_input.split(maxsplit=1)[1].strip())
            info = bg_tasks.get(tid)
            if info:
                print(f"\n\033[38;5;209m=== Tab #{tid} [{info['status']}] ===\033[0m\n{info['output']}\n")
            else:
                print(f"  [tab #{tid} not found]")
            continue
        if user_input == "/tools":
            for t in ["nmap", "r2", "binwalk", "sqlmap", "ffuf", "nuclei", "frida", "strings", "otool", "nm"]:
                print(f"  {t}: {shutil.which(t) or 'missing'}")
            continue

        user_input = expand_at_files(user_input)
        if cfg.get("auto_skills", False):
            auto_inject_skills(user_input, messages, loaded_skills)
        messages.append({"role": "user", "content": user_input})
        title = user_input[:50]

        while True:
            sp = Spinner("Thinking")
            sp.__enter__()
            stopped = False

            def stop_sp():
                nonlocal stopped
                if not stopped:
                    stopped = True
                    sp.__exit__(None, None, None)
                    print()

            try:
                resp = call_llm(cfg, messages, on_first_token=stop_sp)
            except KeyboardInterrupt:
                stop_sp()
                print("\n\033[33m[paused — type /continue or chat to resume]\033[0m")
                session_id = save_session(conn, session_id, title, messages)
                break
            except Exception as e:
                stop_sp()
                print(f"\033[31m[API error] {e}\033[0m")
                break

            msg = resp["choices"][0]["message"]
            messages.append(msg)

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                break

            for tc in tool_calls:
                fn = tc["function"]["name"]
                args, parse_err = parse_tool_args(tc["function"].get("arguments"))
                if parse_err:
                    print(f"\033[31m⏺ {fn} [bad JSON args, recovering]\033[0m")
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": parse_err})
                    continue
                summary = str(next(iter(args.values()), ""))[:85].replace("\n", " ")
                print(f"\033[38;5;214m⏺ {fn}\033[0m \033[38;5;244m{summary}\033[0m")
                with Spinner(f"Running {fn}"):
                    result = run_tool(fn, args)
                preview = result.splitlines()[0][:80] if result else ""
                print(f"\033[38;5;244m  ⎿  {preview}\033[0m")
                messages.append(
                    {"role": "tool", "tool_call_id": tc["id"], "content": result}
                )
            session_id = save_session(conn, session_id, title, messages)

        if len(messages) >= cfg["auto_compact_messages"]:
            messages = compact_messages(cfg, messages)
            print("\033[90m[auto-compacted]\033[0m")

        session_id = save_session(conn, session_id, title, messages)


if __name__ == "__main__":
    main()
