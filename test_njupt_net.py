import logging
import subprocess
import unittest
from unittest.mock import patch

from njupt_net import (
    NjuptNetClient,
    is_ethernet_connected,
    normalize_isp,
    parse_jsonp,
    parse_netsh_interfaces,
    run_on_ethernet,
)


class ParseJsonpTests(unittest.TestCase):
    def test_parses_whitespace_and_chinese(self) -> None:
        raw = '   dr1002({"result":0,"msg":"认证成功！","v46ip":"10.161.148.219"})   \n'
        parsed = parse_jsonp(raw)
        self.assertEqual(parsed["result"], 0)
        self.assertEqual(parsed["msg"], "认证成功！")
        self.assertEqual(parsed["v46ip"], "10.161.148.219")

    def test_invalid_inputs_raise_value_error(self) -> None:
        for bad in ("", "   ", "not jsonp", "dr1002([1,2,3])", "dr1002({bad json})"):
            with self.assertRaises(ValueError):
                parse_jsonp(bad)


class IspAndAccountTests(unittest.TestCase):
    def test_normalize_isp_all_variants(self) -> None:
        self.assertEqual(normalize_isp(""), "")
        self.assertEqual(normalize_isp("campus"), "")
        self.assertEqual(normalize_isp("校园网"), "")
        self.assertEqual(normalize_isp("@njxy"), "@njxy")
        self.assertEqual(normalize_isp("telecom"), "@njxy")
        self.assertEqual(normalize_isp("CTCC"), "@njxy")
        self.assertEqual(normalize_isp("中国电信"), "@njxy")
        self.assertEqual(normalize_isp("@cmcc"), "@cmcc")
        self.assertEqual(normalize_isp("mobile"), "@cmcc")
        self.assertEqual(normalize_isp("CMCC"), "@cmcc")
        self.assertEqual(normalize_isp("中国移动"), "@cmcc")

        with self.assertRaises(ValueError):
            normalize_isp("unknown_isp")

    def test_build_account_prefix_0_and_1(self) -> None:
        self.assertEqual(NjuptNetClient.build_account("B21010101", "", 1), ",0,B21010101")
        self.assertEqual(NjuptNetClient.build_account("B21010101", "@njxy", 1), ",0,B21010101@njxy")
        self.assertEqual(NjuptNetClient.build_account("B21010101", "@cmcc", "1"), ",0,B21010101@cmcc")

        self.assertEqual(NjuptNetClient.build_account("B21010101", "", 0), "B21010101")
        self.assertEqual(NjuptNetClient.build_account("B21010101", "@njxy", 0), "B21010101@njxy")
        self.assertEqual(NjuptNetClient.build_account("B21010101", "@cmcc", "0"), "B21010101@cmcc")


class ClientFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = NjuptNetClient()

    def test_check_status_uses_online_list_in_bypass_mode(self) -> None:
        responses = [
            {
                "result": 0,
                "v46ip": "10.161.213.23",
                "v4serip": "10.10.244.11",
                "ss4": "000000000000",
                "vid": 0,
            },
            {
                "result": 1,
                "list": [
                    {
                        "user_account": "B21010101@cmcc",
                        "online_time": "2026-12-14 11:43:33",
                        "online_mac": "001122334455",
                    }
                ],
            },
        ]
        with patch.object(self.client, "_get", side_effect=responses) as mock_get:
            status = self.client.check_status()
        self.assertEqual(status["result"], 1)
        self.assertEqual(status["uid"], "B21010101@cmcc")
        self.assertEqual(status["online_time"], "2026-12-14 11:43:33")
        self.assertEqual(status["online_mac"], "001122334455")
        online_url, online_params = mock_get.call_args_list[1][0]
        self.assertIn("/eportal/portal/online_list", online_url)
        self.assertEqual(online_params["wlan_user_ip"], "MTAuMTYxLjIxMy4yMw==")

    def test_login_already_online_short_circuits(self) -> None:
        online_status = {
            "result": 1,
            "v46ip": "10.161.148.219",
            "v4serip": "10.10.244.11",
            "uid": "B21010101",
        }
        with patch.object(self.client, "_get", return_value=online_status) as mock_get:
            res = self.client.login("B21010101", "secret", "")
        self.assertTrue(res["success"])
        self.assertTrue(res["already_online"])
        self.assertEqual(mock_get.call_count, 1)

    def test_login_offline_loads_config_and_succeeds(self) -> None:
        responses = [
            {
                "result": 0,
                "v46ip": "10.161.148.219",
                "v4serip": "10.10.244.11",
                "ss4": "000000000000",
                "vid": 0,
            },
            {"result": 0, "msg": "用户不在线"},
            {
                "code": 1,
                "data": {
                    "program_index": "PYeag41738164983",
                    "page_index": "m0Q8D51738165129",
                    "login_method": 1,
                    "account_prefix": "1",
                    "no_filter_accandpwd": "0",
                },
            },
            {
                "result": 1,
                "msg": "Portal协议认证成功！",
            },
        ]
        with patch.object(self.client, "_get", side_effect=responses) as mock_get:
            res = self.client.login("B21010101", "secret", "telecom")

        self.assertTrue(res["success"])
        self.assertFalse(res["already_online"])
        self.assertEqual(res["msg"], "Portal协议认证成功！")
        self.assertEqual(mock_get.call_count, 4)

        cfg_url, cfg_params = mock_get.call_args_list[2][0]
        self.assertIn("/eportal/portal/page/loadConfig", cfg_url)
        self.assertEqual(cfg_params["wlan_user_ip"], "MTAuMTYxLjE0OC4yMTk=")
        self.assertEqual(cfg_params["wlan_ac_ip"], "")

        login_url, login_params = mock_get.call_args_list[3][0]
        self.assertIn("/eportal/portal/login", login_url)
        self.assertEqual(login_params["user_account"], ",0,B21010101@njxy")
        self.assertEqual(login_params["user_password"], "secret")
        self.assertEqual(login_params["wlan_user_ip"], "10.161.148.219")
        self.assertEqual(login_params["wlan_ac_ip"], "")
        self.assertEqual(login_params["operate"], "portal_login")
        self.assertEqual(login_params["is_base64encode"], "0")
        self.assertEqual(login_params["program_index"], "PYeag41738164983")
        self.assertEqual(login_params["page_index"], "m0Q8D51738165129")

    def test_login_failure_returns_unsuccessful_result(self) -> None:
        responses = [
            {
                "result": 0,
                "v46ip": "10.161.148.219",
                "v4serip": "10.10.244.11",
                "ss4": "000000000000",
                "vid": 0,
            },
            {"result": 0, "msg": "用户不在线"},
            {
                "code": 1,
                "data": {
                    "program_index": "PYeag41738164983",
                    "page_index": "m0Q8D51738165129",
                    "login_method": 1,
                    "account_prefix": "1",
                },
            },
            {
                "result": 0,
                "msg": "账号或密码错误",
            },
        ]
        with patch.object(self.client, "_get", side_effect=responses):
            res = self.client.login("B21010101", "wrong", "")
        self.assertFalse(res["success"])
        self.assertFalse(res["already_online"])
        self.assertEqual(res["msg"], "账号或密码错误")

    def test_login_ret_code_2_treated_as_already_online(self) -> None:
        responses = [
            {
                "result": 0,
                "v46ip": "10.161.183.99",
                "v4serip": "10.10.244.11",
                "ss4": "000000000000",
                "vid": 0,
            },
            {"result": 0, "msg": "用户不在线"},
            {
                "code": 1,
                "data": {
                    "program_index": "PYeag41738164983",
                    "page_index": "m0Q8D51738165129",
                    "login_method": 1,
                    "account_prefix": "1",
                },
            },
            {
                "result": 0,
                "ret_code": 2,
                "msg": "AC999",
            },
        ]
        with patch.object(self.client, "_get", side_effect=responses):
            res = self.client.login("B21010101", "secret", "@cmcc")
        self.assertTrue(res["success"])
        self.assertTrue(res["already_online"])
        self.assertEqual(res["msg"], "终端IP已经在线")

    def test_logout_flow(self) -> None:
        offline_responses = [
            {"result": 0, "v46ip": "10.161.148.219", "v4serip": "10.10.244.11"},
            {"result": 0, "msg": "用户不在线"},
        ]
        with patch.object(self.client, "_get", side_effect=offline_responses) as mock_get:
            res_offline = self.client.logout()
        self.assertTrue(res_offline["success"])
        self.assertTrue(res_offline["already_offline"])
        self.assertEqual(mock_get.call_count, 2)

        responses = [
            {
                "result": 1,
                "v46ip": "10.161.148.219",
                "v4serip": "10.10.244.11",
                "ss4": "000000000000",
                "vid": 0,
            },
            {
                "code": 1,
                "data": {
                    "program_index": "PYeag41738164983",
                    "page_index": "m0Q8D51738165129",
                    "login_method": 1,
                    "ac_logout": "1",
                    "register_mode": "1",
                },
            },
            {
                "result": 1,
                "msg": "注销成功",
            },
        ]
        with patch.object(self.client, "_get", side_effect=responses) as mock_get:
            res_online = self.client.logout()
        self.assertTrue(res_online["success"])
        self.assertFalse(res_online["already_offline"])
        self.assertEqual(res_online["msg"], "注销成功")
        self.assertEqual(mock_get.call_count, 3)
        logout_url, logout_params = mock_get.call_args_list[2][0]
        self.assertIn("/eportal/portal/logout", logout_url)
        self.assertEqual(logout_params["wlan_user_ip"], "10.161.148.219")
        self.assertEqual(logout_params["wlan_ac_ip"], "")
        self.assertEqual(logout_params["user_account"], "drcom")


class EthernetDetectionTests(unittest.TestCase):
    SAMPLE_ZH = """
管理员状态     状态           类型             接口名称
-------------------------------------------------------------------------
已启用            已断开连接          专用               oc-helper
已启用            已连接            专用               VMware Network Adapter VMnet1
已启用            已连接            专用               VMware Network Adapter VMnet8
已启用            已断开连接          专用               WLAN
已启用            已连接            专用               以太网
已启用            已连接            专用               Tailscale
"""

    SAMPLE_EN = """
Admin State    State          Type             Interface Name
-------------------------------------------------------------------------
Enabled        Disconnected   Dedicated        WLAN
Enabled        Connected      Dedicated        VMware Network Adapter VMnet1
Enabled        Connected      Dedicated        Ethernet 2
"""

    def test_parse_netsh_interfaces_zh_and_en(self) -> None:
        zh = parse_netsh_interfaces(self.SAMPLE_ZH)
        self.assertEqual(len(zh), 6)
        self.assertEqual(zh[4]["name"], "以太网")
        self.assertEqual(zh[4]["state"], "已连接")

        en = parse_netsh_interfaces(self.SAMPLE_EN)
        self.assertEqual(len(en), 3)
        self.assertEqual(en[2]["name"], "Ethernet 2")
        self.assertEqual(en[2]["state"], "Connected")

    def test_is_ethernet_connected_exact_and_auto(self) -> None:
        zh_proc = subprocess.CompletedProcess([], 0, stdout=self.SAMPLE_ZH.encode("utf-8"), stderr=b"")
        with patch("njupt_net.subprocess.run", return_value=zh_proc):
            self.assertTrue(is_ethernet_connected("以太网"))
            self.assertFalse(is_ethernet_connected("WLAN"))
            self.assertTrue(is_ethernet_connected("auto"))

        disconnected_zh = self.SAMPLE_ZH.replace(
            "已启用            已连接            专用               以太网",
            "已启用            已断开连接          专用               以太网",
        )
        disc_proc = subprocess.CompletedProcess([], 0, stdout=disconnected_zh.encode("utf-8"), stderr=b"")
        with patch("njupt_net.subprocess.run", return_value=disc_proc):
            self.assertFalse(is_ethernet_connected("以太网"))
            self.assertFalse(is_ethernet_connected("auto"))

        en_proc = subprocess.CompletedProcess([], 0, stdout=self.SAMPLE_EN.encode("utf-8"), stderr=b"")
        with patch("njupt_net.subprocess.run", return_value=en_proc):
            self.assertTrue(is_ethernet_connected("Ethernet 2"))
            self.assertTrue(is_ethernet_connected("auto"))

    def test_run_on_ethernet_skips_when_disconnected(self) -> None:
        logger = logging.getLogger("test_eth_skip")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        client = NjuptNetClient()
        settings = {"username": "B21010101", "password": "secret", "isp": ""}
        with patch("njupt_net.is_ethernet_connected", return_value=False), patch.object(
            client, "login"
        ) as mock_login:
            rc = run_on_ethernet(client, settings, logger, "以太网", retries=3, retry_delay=0)
        self.assertEqual(rc, 0)
        mock_login.assert_not_called()

    def test_run_on_ethernet_retries_transient_error_then_succeeds(self) -> None:
        logger = logging.getLogger("test_eth_retry")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        client = NjuptNetClient()
        settings = {"username": "B21010101", "password": "secret", "isp": ""}
        ok_res = {
            "success": True,
            "already_online": False,
            "msg": "Portal协议认证成功！",
            "status": {"v46ip": "10.161.148.219"},
            "raw": {"result": 1},
        }
        with patch("njupt_net.is_ethernet_connected", return_value=True), patch(
            "njupt_net.time.sleep"
        ) as mock_sleep, patch.object(
            client, "login", side_effect=[RuntimeError("尚未获取到 IP"), ok_res]
        ) as mock_login:
            rc = run_on_ethernet(client, settings, logger, "以太网", retries=3, retry_delay=1.5)
        self.assertEqual(rc, 0)
        self.assertEqual(mock_login.call_count, 2)
        mock_sleep.assert_called_once_with(1.5)

    def test_run_on_ethernet_does_not_retry_auth_failure(self) -> None:
        logger = logging.getLogger("test_eth_fail")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        client = NjuptNetClient()
        settings = {"username": "B21010101", "password": "wrong", "isp": ""}
        fail_res = {
            "success": False,
            "already_online": False,
            "msg": "账号或密码错误",
            "status": {"v46ip": "10.161.148.219"},
            "raw": {"result": 0},
        }
        with patch("njupt_net.is_ethernet_connected", return_value=True), patch.object(
            client, "login", return_value=fail_res
        ) as mock_login:
            rc = run_on_ethernet(client, settings, logger, "以太网", retries=3, retry_delay=0)
        self.assertEqual(rc, 1)
        self.assertEqual(mock_login.call_count, 1)

    def test_run_on_ethernet_already_online_returns_zero(self) -> None:
        logger = logging.getLogger("test_eth_online")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        client = NjuptNetClient()
        settings = {"username": "B21010101", "password": "secret", "isp": ""}
        online_res = {
            "success": True,
            "already_online": True,
            "msg": "当前已在线",
            "status": {"v46ip": "10.161.148.219"},
            "raw": {"result": 1},
        }
        with patch("njupt_net.is_ethernet_connected", return_value=True), patch.object(
            client, "login", return_value=online_res
        ) as mock_login:
            rc = run_on_ethernet(client, settings, logger, "以太网", retries=3, retry_delay=0)
        self.assertEqual(rc, 0)
        self.assertEqual(mock_login.call_count, 1)


if __name__ == "__main__":
    unittest.main()
