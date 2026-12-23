"""Model changes must be constrained by the last trusted conversation snapshot."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402


class ModelChoiceTests(unittest.TestCase):
    def setUp(self):
        self.session = desktop.DesktopSession("12345678-9000-4000-8000-0123456789ab", "blender")
        self.session._session_id = "current"
        self.session._post = Mock()
        self.session._options = SimpleNamespace(model_selection=("first", ("first", "second")))
        self.intent = {
            "type": "selectModel",
            "sessionId": "current",
            "modelId": "second",
            "expectedModelId": "first",
        }

    def test_projects_only_model_ids_and_the_selection(self):
        raw = {"models": ["vendor/model-mini:2", "second"], "current": "@default"}
        view = desktop._model_selection(dict(raw, provider_config={"example": "hidden"}))
        self.assertEqual(view, raw)
        raw["models"].append("other")
        self.assertEqual(len(view["models"]), 2)

    def test_rejects_ambiguous_malformed_and_private_rows(self):
        for models in ([], ["a", "a"], ["x\n"], [None], ["https://example.test"], ["@default"]):
            with self.subTest(models=models):
                self.assertIsNone(
                    desktop._model_selection({"models": models, "current": "@default"})
                )
        self.assertIsNone(desktop._model_selection({"models": ["a"], "current": "stale"}))

    def test_only_one_write_until_a_fresh_snapshot(self):
        self.session._select_model(self.intent)
        self.session._post.assert_called_once_with(
            "selectModel",
            {"sessionId": "current", "modelId": "second", "expectedModelId": "first"},
        )
        with self.assertRaises(RuntimeError):
            self.session._select_model(self.intent)

    def test_rejects_changed_scope_and_unknown_models(self):
        for change in (
            {"sessionId": "other"},
            {"modelId": "not-listed"},
            {"expectedModelId": "stale"},
            {"global": True},
        ):
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                self.session._select_model(dict(self.intent, **change))
        self.session._post.assert_not_called()

    def test_active_turn_and_recording_cannot_change_models(self):
        for field in ("_active_run", "_dictation_recording"):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                setattr(self.session, field, "active")
                self.session._select_model(self.intent)
            setattr(self.session, field, None)
        self.session._post.assert_not_called()

    def test_send_closes_model_menu_but_keeps_composer_options(self):
        options = SimpleNamespace(model_selection=("first", ("first", "second")), keep=True)
        self.session._options = options
        self.session._grant = "a" * 64
        self.session._port = 1234
        self.session._refresh_endpoint = Mock(return_value=(1234, False))
        self.session._send = Mock(return_value={"runKey": "run"})
        result = self.session._dispatch({"type": "send", "sessionId": "current", "text": "hello"})
        self.assertEqual(result, {"runKey": "run"})
        self.assertIsNone(options.model_selection)
        self.assertTrue(options.keep)
        self.assertIsNone(self.session._active_run)
        with self.assertRaises(RuntimeError):
            self.session._select_model(self.intent)
        self.session._post.assert_not_called()

    def test_ambiguous_receipt_does_not_allow_automatic_retry(self):
        self.session._post.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.session._select_model(self.intent)
        with self.assertRaises(RuntimeError):
            self.session._select_model(self.intent)
        self.session._post.assert_called_once()
