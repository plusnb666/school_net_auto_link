#!/usr/bin/env python3
"""NJUPT (南京邮电大学) Dr.COM ePortal 4.X 校园网自动登录脚本（零第三方依赖）。"""

from __future__ import annotations

import argparse
import base64
import getpass
import gzip
import json
import locale
import logging
import logging.handlers
import os
import random
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_PORTAL_HOST = "p.njupt.edu.cn"
DEFAULT_EPORTAL_PORT = 804
DEFAULT_INTERVAL = 60
JS_VERSION = "4.5.1"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_ETHERNET_INTERFACE = "以太网"
DEFAULT_ETHERNET_RETRIES = 5
DEFAULT_ETHERNET_RETRY_DELAY = 3.0
VIRTUAL_INTERFACE_KEYWORDS = (
    "vmware",
    "vmnet",
    "virtual",
    "vethernet",
    "tailscale",
    "tap",
    "tun",
    "mihomo",
    "clash",
    "oc-helper",
    "wlan",
    "wi-fi",
    "bluetooth",
)

ISP_ALIASES: dict[str, str] = {
    "": "",
    "0": "",
    "campus": "",
    "njupt": "",
    "校园网": "",
    "校园用户": "",
    "@njxy": "@njxy",
    "njxy": "@njxy",
    "telecom": "@njxy",
    "ctcc": "@njxy",
    "电信": "@njxy",
    "中国电信": "@njxy",
    "@cmcc": "@cmcc",
    "cmcc": "@cmcc",
    "mobile": "@cmcc",
    "移动": "@cmcc",
    "中国移动": "@cmcc",
}

ISP_LABELS: dict[str, str] = {
    "": "校园网",
    "@njxy": "中国电信 (@njxy)",
    "@cmcc": "中国移动 (@cmcc)",
}


def configure_stdio() -> None:
    """在 Windows 控制台下尽量启用 UTF-8 输出；pythonw.exe 下流可能为 None。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def parse_jsonp(text: str) -> dict[str, Any]:
    """从 JSONP 响应（如 `dr1002({...})`）中解析 JSON 对象。"""
    if not text or not text.strip():
        raise ValueError("Empty JSONP response")
    match = re.search(r"\((\{.*\})\)", text.strip(), re.S)
    if not match:
        raise ValueError(f"Invalid JSONP payload: {text[:120]!r}")
    data = json.loads(match.group(1))
    if not isinstance(data, dict):
        raise ValueError("JSONP payload root is not a JSON object")
    return data


def b64_encode(value: str) -> str:
    """将非空字符串编码为 Base64 ASCII 字符串，空字符串返回空。"""
    return base64.b64encode(value.encode("utf-8")).decode("ascii") if value else ""


def normalize_isp(isp: str | None) -> str:
    """将运营商名称或别名标准化为 NJUPT ePortal 后缀。"""
    key = (isp or "").strip().lower()
    if key in ISP_ALIASES:
        return ISP_ALIASES[key]
    raise ValueError(
        f"不支持的运营商类型: {isp!r}。可选值: '' (校园网), '@njxy' (中国电信), '@cmcc' (中国移动)"
    )


class NjuptNetClient:
    """南京邮电大学 Dr.COM ePortal 客户端。"""

    def __init__(
        self,
        portal_host: str = DEFAULT_PORTAL_HOST,
        eportal_port: int = DEFAULT_EPORTAL_PORT,
        verify_ssl: bool = False,
        timeout: float = 10.0,
    ) -> None:
        self.portal_host = portal_host.strip()
        self.eportal_port = int(eportal_port)
        self.verify_ssl = bool(verify_ssl)
        self.timeout = float(timeout)
        self._opener = self._build_opener()

    def _build_opener(self) -> urllib.request.OpenerDirector:
        if self.verify_ssl:
            ssl_ctx = ssl.create_default_context()
        else:
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE
        # 显式禁用系统代理，防止 Clash/VPN 代理拦截校园内网认证请求
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ssl_ctx),
        )

    def _get(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        full_url = url
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{query}"

        req = urllib.request.Request(
            full_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
            },
            method="GET",
        )
        with self._opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            text = raw.decode("utf-8", errors="replace")
        return parse_jsonp(text)

    def query_online_list(self, user_ip: str, user_mac: str = "000000000000") -> dict[str, Any]:
        """调用 ePortal online_list 查询旁路认证模式下的实际在线状态。"""
        url = f"https://{self.portal_host}:{self.eportal_port}/eportal/portal/online_list"
        params = {
            "callback": "dr1002",
            "user_account": "",
            "user_password": "",
            "wlan_user_mac": user_mac.upper(),
            "wlan_user_ip": b64_encode(user_ip),
            "wlan_user_ipv6": "",
            "jsVersion": JS_VERSION,
            "login_method": "1",
            "wlan_ac_ip": "",
            "v": random.randint(500, 10500),
            "lang": "zh",
        }
        return self._get(url, params)

    def check_status(self) -> dict[str, Any]:
        """查询当前认证状态；旁路模式下结合 drcom/chkstatus 与 ePortal online_list。"""
        url = f"https://{self.portal_host}/drcom/chkstatus"
        status = self._get(url, {"callback": "dr1002"})
        if status.get("result") == 1:
            return status

        user_ip = str(status.get("v46ip", "")).strip()
        user_mac = str(status.get("ss4") or "000000000000").strip() or "000000000000"
        if user_ip:
            try:
                online = self.query_online_list(user_ip, user_mac)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                return status
            if online.get("result") == 1 or online.get("result") == "ok":
                status["result"] = 1
                sessions = online.get("list")
                if isinstance(sessions, list) and sessions and isinstance(sessions[0], dict):
                    first = sessions[0]
                    status["uid"] = str(first.get("user_account") or status.get("uid") or "").strip()
                    status["online_time"] = str(first.get("online_time") or "").strip()
                    online_mac = str(first.get("online_mac") or "").strip()
                    if online_mac:
                        status["online_mac"] = online_mac
        return status

    def load_config(self, status: dict[str, Any]) -> dict[str, Any]:
        """调用 ePortal loadConfig 获取动态方案索引和认证配置。"""
        url = f"https://{self.portal_host}:{self.eportal_port}/eportal/portal/page/loadConfig"
        params = {
            "callback": "dr1001",
            "program_index": "",
            "wlan_vlan_id": str(status.get("vid", 0)),
            "wlan_user_ip": b64_encode(str(status.get("v46ip", "")).strip()),
            "wlan_user_ipv6": "",
            "wlan_user_ssid": "",
            "wlan_user_areaid": "",
            "wlan_ac_ip": "",
            "wlan_ap_mac": "000000000000",
            "gw_id": "000000000000",
            "v": random.randint(500, 10500),
        }
        resp = self._get(url, params)
        if resp.get("code") != 1 or not isinstance(resp.get("data"), dict):
            msg = resp.get("msg") or resp
            raise RuntimeError(f"loadConfig 失败: {msg}")
        return resp["data"]

    @staticmethod
    def build_account(
        username: str,
        isp: str = "",
        account_prefix: int | str = 1,
    ) -> str:
        """按 Dr.COM 规则拼接账号前缀与运营商后缀。"""
        clean_user = username.strip()
        if not clean_user:
            raise ValueError("学号/账号不能为空")
        suffix = normalize_isp(isp)
        full_account = f"{clean_user}{suffix}"
        try:
            use_prefix = int(account_prefix) == 1
        except (TypeError, ValueError):
            use_prefix = False
        return f",0,{full_account}" if use_prefix else full_account

    def login(self, username: str, password: str, isp: str = "") -> dict[str, Any]:
        """检查当前状态；若离线则执行校园网登录。"""
        if not password:
            raise ValueError("密码不能为空")

        status = self.check_status()
        if status.get("result") == 1:
            return {
                "success": True,
                "already_online": True,
                "msg": "当前已在线",
                "status": status,
                "raw": status,
            }

        user_ip = str(status.get("v46ip", "")).strip()
        if not user_ip:
            raise RuntimeError("未能从 chkstatus 获取本机 IP (v46ip)，请检查是否已接入校园网")

        cfg = self.load_config(status)
        account_prefix = cfg.get("account_prefix", 1)
        user_account = self.build_account(username, isp, account_prefix)
        no_filter = int(cfg.get("no_filter_accandpwd") or 0)
        sent_account = b64_encode(user_account) if no_filter == 1 else user_account
        sent_password = b64_encode(password) if no_filter == 1 else password
        user_mac = str(status.get("ss4") or "000000000000").strip() or "000000000000"
        vlan_id = str(status.get("vid", 0))

        url = f"https://{self.portal_host}:{self.eportal_port}/eportal/portal/login"
        params = {
            "callback": "dr1003",
            "login_method": str(cfg.get("login_method", 1)),
            "is_base64encode": str(no_filter),
            "user_account": sent_account,
            "user_password": sent_password,
            "wlan_user_ip": user_ip,
            "wlan_user_ipv6": "",
            "wlan_user_mac": user_mac,
            "wlan_vlan_id": vlan_id,
            "wlan_ac_ip": "",
            "wlan_ac_name": "",
            "authex_enable": "",
            "jsVersion": JS_VERSION,
            "terminal_type": "1",
            "lang": "zh-cn",
            "user_agent": USER_AGENT,
            "enable_r3": str(cfg.get("enable_r3", 0)),
            "mac_type": "0",
            "operate": "portal_login",
            "business_type": "1",
            "program_index": str(cfg.get("program_index", "")),
            "page_index": str(cfg.get("page_index", "")),
            "v": random.randint(500, 10500),
        }
        resp = self._get(url, params)
        if str(resp.get("ret_code", "")) == "2":
            return {
                "success": True,
                "already_online": True,
                "msg": "终端IP已经在线",
                "status": status,
                "raw": resp,
            }
        ok = resp.get("result") == 1 or resp.get("result") == "ok"
        msg = str(resp.get("msg") or ("登录成功" if ok else "登录失败"))
        return {
            "success": ok,
            "already_online": False,
            "msg": msg,
            "status": status,
            "raw": resp,
        }

    def logout(self) -> dict[str, Any]:
        """注销当前校园网登录会话。"""
        status = self.check_status()
        if status.get("result") != 1:
            return {
                "success": True,
                "already_offline": True,
                "msg": "当前未在线，无需注销",
                "status": status,
                "raw": status,
            }

        user_ip = str(status.get("v46ip", "")).strip()
        user_mac = str(status.get("ss4") or "000000000000").strip() or "000000000000"
        vlan_id = str(status.get("vid", 0))

        try:
            cfg = self.load_config(status)
        except Exception:
            cfg = {}

        url = f"https://{self.portal_host}:{self.eportal_port}/eportal/portal/logout"
        params = {
            "callback": "dr1004",
            "login_method": str(cfg.get("login_method", 1)),
            "user_account": "drcom",
            "user_password": "123",
            "ac_logout": str(cfg.get("ac_logout", 1)),
            "register_mode": str(cfg.get("register_mode", 1)),
            "wlan_user_ip": user_ip,
            "wlan_user_ipv6": "",
            "wlan_vlan_id": vlan_id,
            "wlan_user_mac": user_mac,
            "wlan_ac_ip": "",
            "wlan_ac_name": "",
            "jsVersion": JS_VERSION,
            "program_index": str(cfg.get("program_index", "")),
            "page_index": str(cfg.get("page_index", "")),
            "v": random.randint(500, 10500),
            "lang": "zh",
        }
        resp = self._get(url, params)
        ok = resp.get("result") == 1 or resp.get("result") == "ok"
        msg = str(resp.get("msg") or ("注销成功" if ok else "注销失败"))
        return {
            "success": ok,
            "already_offline": False,
            "msg": msg,
            "status": status,
            "raw": resp,
        }


def default_config_path() -> Path:
    return Path(__file__).resolve().parent / "config.json"


def load_settings(config_path: Path) -> dict[str, Any]:
    """读取配置文件并应用环境变量覆盖。"""
    settings: dict[str, Any] = {
        "username": "",
        "password": "",
        "isp": "",
        "interval": DEFAULT_INTERVAL,
        "ethernet_interface": DEFAULT_ETHERNET_INTERFACE,
        "portal_host": DEFAULT_PORTAL_HOST,
        "eportal_port": DEFAULT_EPORTAL_PORT,
        "verify_ssl": False,
    }
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"配置文件格式错误（应为 JSON 对象）: {config_path}")
        settings.update(data)

    if os.environ.get("NJUPT_USER"):
        settings["username"] = os.environ["NJUPT_USER"]
    if os.environ.get("NJUPT_PASS"):
        settings["password"] = os.environ["NJUPT_PASS"]
    if "NJUPT_ISP" in os.environ:
        settings["isp"] = os.environ["NJUPT_ISP"]
    if os.environ.get("NJUPT_ETH_IFACE"):
        settings["ethernet_interface"] = os.environ["NJUPT_ETH_IFACE"]

    return settings


def decode_command_output(raw: bytes) -> str:
    """解码命令行输出，优先 UTF-8，回退 GBK 与系统默认编码。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    fallback = locale.getpreferredencoding(False) or "utf-8"
    return raw.decode(fallback, errors="replace")


def parse_netsh_interfaces(text: str) -> list[dict[str, str]]:
    """解析 `netsh interface show interface` 的输出为接口状态列表。"""
    items: list[dict[str, str]] = []
    past_sep = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not past_sep:
            if set(stripped) == {"-"}:
                past_sep = True
            continue
        parts = re.split(r"\s{2,}", stripped, maxsplit=3)
        if len(parts) < 4:
            parts = stripped.split(None, 3)
        if len(parts) < 4:
            continue
        items.append(
            {
                "admin_state": parts[0].strip(),
                "state": parts[1].strip(),
                "type": parts[2].strip(),
                "name": parts[3].strip(),
            }
        )
    return items


def is_ethernet_connected(interface_name: str = DEFAULT_ETHERNET_INTERFACE) -> bool:
    """检查指定（或自动匹配的物理）以太网接口是否处于已连接状态。"""
    try:
        proc = subprocess.run(
            ["netsh", "interface", "show", "interface"],
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False

    if proc.returncode != 0:
        return False

    items = parse_netsh_interfaces(decode_command_output(proc.stdout))

    def is_up(item: dict[str, str]) -> bool:
        return (
            item["admin_state"].strip().lower() in ("enabled", "已启用")
            and item["state"].strip().lower() in ("connected", "已连接")
        )

    target = (interface_name or "").strip()
    if target and target.lower() != "auto":
        return any(is_up(i) and i["name"].strip().lower() == target.lower() for i in items)

    return any(
        is_up(i)
        and ("以太网" in i["name"].lower() or "ethernet" in i["name"].lower())
        and not any(k in i["name"].lower() for k in VIRTUAL_INTERFACE_KEYWORDS)
        for i in items
    )


def setup_logger(log_path: Path) -> logging.Logger:
    """配置同时输出到滚动日志文件与控制台（pythonw 下跳过控制台）的日志器。"""
    logger = logging.getLogger("njupt_net")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    file_handler = logging.handlers.RotatingFileHandler(
        log_path,
        maxBytes=1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    if sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(fmt)
        logger.addHandler(stream_handler)

    return logger


def interactive_init(config_path: Path) -> int:
    """交互式生成 config.json。"""
    print("=== 南邮校园网自动登录配置向导 ===")
    username = input("请输入学号/账号: ").strip()
    if not username:
        print("错误：账号不能为空。", file=sys.stderr)
        return 1

    password = getpass.getpass("请输入密码（输入时不显示）: ")
    if not password:
        print("错误：密码不能为空。", file=sys.stderr)
        return 1

    print("请选择运营商：")
    print("  1. 校园网 (默认)")
    print("  2. 中国电信 (@njxy)")
    print("  3. 中国移动 (@cmcc)")
    choice = input("输入编号 [1/2/3，默认 1]: ").strip() or "1"
    isp_map = {"1": "", "2": "@njxy", "3": "@cmcc"}
    if choice not in isp_map:
        print("错误：无效的运营商编号。", file=sys.stderr)
        return 1
    isp = isp_map[choice]

    raw_interval = input(f"后台守护检测间隔秒数 [默认 {DEFAULT_INTERVAL}]: ").strip()
    if raw_interval:
        try:
            interval = max(5, int(raw_interval))
        except ValueError:
            print("错误：检测间隔必须是整数。", file=sys.stderr)
            return 1
    else:
        interval = DEFAULT_INTERVAL

    raw_eth = input(f"监听的以太网接口名称 [默认 {DEFAULT_ETHERNET_INTERFACE}，可填 auto]: ").strip()
    ethernet_interface = raw_eth or DEFAULT_ETHERNET_INTERFACE

    payload = {
        "username": username,
        "password": password,
        "isp": isp,
        "interval": interval,
        "ethernet_interface": ethernet_interface,
        "portal_host": DEFAULT_PORTAL_HOST,
        "eportal_port": DEFAULT_EPORTAL_PORT,
        "verify_ssl": False,
    }
    config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"配置已保存至: {config_path}")
    print(f"运营商: {ISP_LABELS[isp]}，检测间隔: {interval}s，以太网接口: {ethernet_interface}")
    return 0


def format_status(
    status: dict[str, Any],
    eth_interface: str | None = None,
    eth_connected: bool | None = None,
) -> str:
    online = status.get("result") == 1
    ip = str(status.get("v46ip", "")).strip() or "未知"
    ac_ip = str(status.get("v4serip", "")).strip() or "未知"
    lines: list[str] = []
    if eth_connected is not None:
        lines.append(
            f"以太网状态: {'已连接' if eth_connected else '未连接'} (接口: {eth_interface or DEFAULT_ETHERNET_INTERFACE})"
        )
    lines.extend(
        [
            f"状态: {'在线' if online else '离线'}",
            f"本机 IP: {ip}",
            f"Portal 服务器: {ac_ip}",
        ]
    )
    if online:
        uid = str(status.get("uid", "")).strip()
        nid = str(status.get("NID", "")).strip()
        online_time = str(status.get("online_time", "")).strip()
        if uid:
            lines.append(f"当前账号: {uid}")
        if nid:
            lines.append(f"姓名/标识: {nid}")
        if online_time:
            lines.append(f"上线时间: {online_time}")
    return "\n".join(lines)


def create_client(settings: dict[str, Any]) -> NjuptNetClient:
    return NjuptNetClient(
        portal_host=str(settings.get("portal_host") or DEFAULT_PORTAL_HOST),
        eportal_port=int(settings.get("eportal_port") or DEFAULT_EPORTAL_PORT),
        verify_ssl=bool(settings.get("verify_ssl", False)),
    )


def run_once(client: NjuptNetClient, settings: dict[str, Any]) -> int:
    username = str(settings.get("username") or "").strip()
    password = str(settings.get("password") or "")
    isp = str(settings.get("isp") or "")
    if not username or not password:
        print(
            "未配置账号或密码。请先运行 `python njupt_net.py --init`，或设置环境变量 NJUPT_USER / NJUPT_PASS。",
            file=sys.stderr,
        )
        return 1

    res = client.login(username=username, password=password, isp=isp)
    status = res["status"]
    ip = str(status.get("v46ip", "")).strip()
    if res["already_online"]:
        uid = str(status.get("uid", "")).strip()
        print(f"当前已在线（IP: {ip}" + (f", 账号: {uid}" if uid else "") + "）")
        return 0
    if res["success"]:
        print(f"登录成功（IP: {ip}）: {res['msg']}")
        return 0
    print(f"登录失败（IP: {ip}）: {res['msg']}", file=sys.stderr)
    return 1


def run_daemon(
    client: NjuptNetClient,
    settings: dict[str, Any],
    interval: int,
    logger: logging.Logger,
) -> int:
    username = str(settings.get("username") or "").strip()
    password = str(settings.get("password") or "")
    isp = str(settings.get("isp") or "")
    if not username or not password:
        logger.error("未配置账号或密码，守护进程退出。请先运行 `python njupt_net.py --init`。")
        return 1

    isp_desc = ISP_LABELS.get(normalize_isp(isp), isp or "校园网")
    logger.info("南邮校园网守护已启动 | 账号: %s | 运营商: %s | 检测间隔: %ds", username, isp_desc, interval)

    last_online: bool | None = None
    while True:
        try:
            status = client.check_status()
            online = status.get("result") == 1
            ip = str(status.get("v46ip", "")).strip()
            if online:
                if last_online is not True:
                    uid = str(status.get("uid", "")).strip()
                    logger.info("校园网在线 (IP: %s, 账号: %s)", ip, uid or username)
                last_online = True
            else:
                logger.warning("检测到校园网离线 (IP: %s)，正在尝试自动登录...", ip or "未知")
                res = client.login(username=username, password=password, isp=isp)
                if res["success"]:
                    logger.info("自动登录成功 (IP: %s): %s", ip or "未知", res["msg"])
                    last_online = True
                else:
                    logger.error("自动登录失败 (IP: %s): %s", ip or "未知", res["msg"])
                    last_online = False
        except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError, OSError) as exc:
            logger.warning("网络检测或认证异常: %s", exc)
            last_online = False

        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            logger.info("收到中断信号，守护进程退出。")
            return 0


def run_on_ethernet(
    client: NjuptNetClient,
    settings: dict[str, Any],
    logger: logging.Logger,
    interface_name: str = DEFAULT_ETHERNET_INTERFACE,
    retries: int = DEFAULT_ETHERNET_RETRIES,
    retry_delay: float = DEFAULT_ETHERNET_RETRY_DELAY,
) -> int:
    """仅在以太网已连接时执行校园网认证，并对刚接入网络时的临时异常进行重试。"""
    if not is_ethernet_connected(interface_name):
        logger.info("未检测到以太网连接 (接口: %s)，跳过本次认证", interface_name)
        return 0

    username = str(settings.get("username") or "").strip()
    password = str(settings.get("password") or "")
    isp = str(settings.get("isp") or "")
    if not username or not password:
        logger.error("未配置账号或密码，无法执行以太网自动登录。请先运行 `python njupt_net.py --init`。")
        return 1

    logger.info("检测到以太网已连接 (接口: %s)，开始检查校园网认证状态...", interface_name)
    total_attempts = max(1, retries)
    for attempt in range(1, total_attempts + 1):
        try:
            res = client.login(username=username, password=password, isp=isp)
            ip = str(res["status"].get("v46ip", "")).strip() or "未知"
            if res["already_online"]:
                logger.info("以太网已连接，校园网当前已在线 (IP: %s)", ip)
                return 0
            if res["success"]:
                logger.info("检测到以太网连接，自动登录成功 (IP: %s): %s", ip, res["msg"])
                return 0
            logger.error("以太网自动登录失败 (IP: %s): %s", ip, res["msg"])
            return 1
        except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError, OSError) as exc:
            logger.warning("第 %d/%d 次以太网自动登录遇到临时异常: %s", attempt, total_attempts, exc)
            if attempt < total_attempts:
                time.sleep(retry_delay)
            else:
                logger.error("以太网自动登录在 %d 次尝试后仍失败", total_attempts)
                return 1
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="南京邮电大学校园网 (p.njupt.edu.cn) 自动登录与断线重连工具"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="查看当前校园网在线状态")
    mode.add_argument("--logout", action="store_true", help="注销当前校园网登录")
    mode.add_argument("--init", action="store_true", help="交互式创建 config.json 配置文件")
    mode.add_argument("--daemon", action="store_true", help="后台守护模式：定时检测并在离线时自动重连")
    mode.add_argument("--on-ethernet", action="store_true", help="检测到以太网已连接时执行一次自动登录（带短暂重试）")
    parser.add_argument("--config", type=Path, default=default_config_path(), help="指定配置文件路径")
    parser.add_argument("--interval", type=int, default=None, help="覆盖守护模式检测间隔（秒）")
    parser.add_argument(
        "--interface",
        type=str,
        default=None,
        help="指定监听/检测的以太网接口名称（默认使用配置中的 ethernet_interface 或 '以太网'，可填 auto）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path: Path = args.config.resolve()

    if args.init:
        return interactive_init(config_path)

    try:
        settings = load_settings(config_path)
    except Exception as exc:
        print(f"读取配置失败: {exc}", file=sys.stderr)
        return 1

    client = create_client(settings)
    eth_iface = args.interface or str(settings.get("ethernet_interface") or DEFAULT_ETHERNET_INTERFACE)

    if args.status:
        try:
            eth_up = is_ethernet_connected(eth_iface)
            status = client.check_status()
            print(format_status(status, eth_interface=eth_iface, eth_connected=eth_up))
            return 0
        except Exception as exc:
            print(f"查询状态失败: {exc}", file=sys.stderr)
            return 1

    if args.logout:
        try:
            res = client.logout()
            print(res["msg"])
            return 0 if res["success"] else 1
        except Exception as exc:
            print(f"注销失败: {exc}", file=sys.stderr)
            return 1

    if args.on_ethernet:
        log_path = Path(__file__).resolve().parent / "njupt_net.log"
        logger = setup_logger(log_path)
        return run_on_ethernet(client, settings, logger, eth_iface)

    if args.daemon:
        interval = args.interval if args.interval is not None else int(settings.get("interval") or DEFAULT_INTERVAL)
        interval = max(5, interval)
        log_path = Path(__file__).resolve().parent / "njupt_net.log"
        logger = setup_logger(log_path)
        return run_daemon(client, settings, interval, logger)

    try:
        return run_once(client, settings)
    except Exception as exc:
        print(f"连接校园网失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
