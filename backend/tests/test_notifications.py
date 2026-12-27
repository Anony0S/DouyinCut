from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from app.live_monitoring import notifications


class WindowsNotificationTests(unittest.TestCase):
    def test_identity_defaults_for_frozen_and_dev_runtimes(self):
        app_id, name, protocol, _icon = notifications.resolve_toast_identity({}, frozen=True)
        self.assertEqual(app_id, "com.douyincut.desktop")
        self.assertEqual(name, "DouyinCut")
        self.assertEqual(protocol, "douyincut")

        app_id_dev, name_dev, protocol_dev, _icon_dev = notifications.resolve_toast_identity({}, frozen=False)
        self.assertEqual(app_id_dev, "com.douyincut.desktop.dev")
        self.assertEqual(name_dev, "DouyinCut Dev")
        self.assertEqual(protocol_dev, "douyincut-dev")

    def test_identity_respects_environment_overrides(self):
        app_id, name, protocol, _icon = notifications.resolve_toast_identity(
            {
                "DOUYINCUT_TOAST_APP_ID": "com.douyincut.desktop",
                "DOUYINCUT_TOAST_DISPLAY_NAME": "DouyinCut",
                "DOUYINCUT_TOAST_PROTOCOL": "DOUYINCUT",
            },
            frozen=False,
        )
        self.assertEqual(app_id, "com.douyincut.desktop")
        self.assertEqual(name, "DouyinCut")
        self.assertEqual(protocol, "douyincut")

    def test_build_launch_url_encodes_allowlisted_actions(self):
        self.assertEqual(
            notifications.build_launch_url(
                {"kind": "live-monitoring", "roomId": "room_1", "sessionId": "sess_2", "extra": "ignored"},
                protocol="douyincut",
            ),
            "douyincut://navigate?kind=live-monitoring&roomId=room_1&sessionId=sess_2",
        )
        self.assertEqual(
            notifications.build_launch_url({"kind": "finecut", "sessionId": "fc_99"}, protocol="douyincut-dev"),
            "douyincut-dev://navigate?kind=finecut&sessionId=fc_99",
        )
        self.assertEqual(
            notifications.build_launch_url(None, protocol="douyincut"),
            "douyincut://navigate?kind=restore",
        )
        self.assertEqual(
            notifications.build_launch_url({"kind": "unknown", "roomId": "x"}, protocol="douyincut"),
            "douyincut://navigate?kind=restore",
        )

    def test_show_toast_uses_douyincut_aumid_and_protocol_launch(self):
        with (
            patch.object(notifications.os, "name", "nt"),
            patch.dict(
                os.environ,
                {
                    "DOUYINCUT_TOAST_APP_ID": "com.douyincut.desktop",
                    "DOUYINCUT_TOAST_DISPLAY_NAME": "DouyinCut",
                    "DOUYINCUT_TOAST_PROTOCOL": "douyincut",
                },
                clear=False,
            ),
            patch.object(notifications, "_ensure_aumid_registered") as ensure_reg,
            patch.object(notifications, "_protocol_handler_available", return_value=True),
            patch.object(notifications.subprocess, "Popen") as popen,
        ):
            original = os.environ.pop("PYTEST_CURRENT_TEST", None)
            try:
                ok = notifications.show_toast(
                    "米妮mini 已下播",
                    "本场直播录制已结束并完成收尾",
                    action={"kind": "live-monitoring", "roomId": "m_1", "sessionId": "s_2"},
                )
            finally:
                if original is not None:
                    os.environ["PYTEST_CURRENT_TEST"] = original

        self.assertTrue(ok)
        ensure_reg.assert_called_once()
        popen.assert_called_once()
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["DOUYINCUT_TOAST_APP"], "com.douyincut.desktop")
        self.assertNotIn("WindowsPowerShell", env["DOUYINCUT_TOAST_APP"])
        self.assertEqual(
            env["DOUYINCUT_TOAST_LAUNCH"],
            "douyincut://navigate?kind=live-monitoring&roomId=m_1&sessionId=s_2",
        )

    def test_show_toast_omits_launch_url_when_protocol_not_registered(self):
        with (
            patch.object(notifications.os, "name", "nt"),
            patch.object(notifications, "_ensure_aumid_registered"),
            patch.object(notifications, "_protocol_handler_available", return_value=False),
            patch.object(notifications.subprocess, "Popen") as popen,
        ):
            original = os.environ.pop("PYTEST_CURRENT_TEST", None)
            try:
                ok = notifications.show_toast(
                    "测试标题",
                    "测试内容",
                    action={"kind": "finecut", "sessionId": "fc_1"},
                )
            finally:
                if original is not None:
                    os.environ["PYTEST_CURRENT_TEST"] = original

        self.assertTrue(ok)
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["DOUYINCUT_TOAST_LAUNCH"], "")


if __name__ == "__main__":
    unittest.main()
