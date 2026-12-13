import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from pathlib import Path


def _install_stubs():
    app_mod = types.ModuleType("app")
    gpt_pkg = types.ModuleType("app.gpt")
    models_pkg = types.ModuleType("app.models")

    base_mod = types.ModuleType("app.gpt.base")

    class _GPT:
        pass

    base_mod.GPT = _GPT

    prompt_builder_mod = types.ModuleType("app.gpt.prompt_builder")

    def _generate_base_prompt(**_kwargs):
        return "prompt"

    prompt_builder_mod.generate_base_prompt = _generate_base_prompt

    prompt_mod = types.ModuleType("app.gpt.prompt")
    prompt_mod.BASE_PROMPT = ""
    prompt_mod.AI_SUM = ""
    prompt_mod.SCREENSHOT = ""
    prompt_mod.LINK = ""
    prompt_mod.MERGE_PROMPT = "merge"

    utils_mod = types.ModuleType("app.gpt.utils")

    def _fix_markdown(text):
        return text

    utils_mod.fix_markdown = _fix_markdown

    request_chunker_mod = types.ModuleType("app.gpt.request_chunker")

    class _RequestChunker:
        def __init__(self, *_args, **_kwargs):
            pass

        def group_texts_by_budget(self, texts, _builder, **_kwargs):
            return [texts]

    request_chunker_mod.RequestChunker = _RequestChunker

    gpt_model_mod = types.ModuleType("app.models.gpt_model")

    class _GPTSource:
        pass

    gpt_model_mod.GPTSource = _GPTSource

    transcriber_model_mod = types.ModuleType("app.models.transcriber_model")

    class _TranscriptSegment:
        def __init__(self, **kwargs):
            self.start = kwargs.get("start", 0)
            self.end = kwargs.get("end", 0)
            self.text = kwargs.get("text", "")

    transcriber_model_mod.TranscriptSegment = _TranscriptSegment

    sys.modules.setdefault("app", app_mod)
    sys.modules.setdefault("app.gpt", gpt_pkg)
    sys.modules.setdefault("app.models", models_pkg)
    sys.modules["app.gpt.base"] = base_mod
    sys.modules["app.gpt.prompt_builder"] = prompt_builder_mod
    sys.modules["app.gpt.prompt"] = prompt_mod
    sys.modules["app.gpt.utils"] = utils_mod
    sys.modules["app.gpt.request_chunker"] = request_chunker_mod
    sys.modules["app.models.gpt_model"] = gpt_model_mod
    sys.modules["app.models.transcriber_model"] = transcriber_model_mod


def _load_universal_gpt_class():
    _install_stubs()
    root = pathlib.Path(__file__).resolve().parents[1]
    module_path = root / "app" / "gpt" / "universal_gpt.py"
    spec = importlib.util.spec_from_file_location("universal_gpt", module_path)
    if spec is None or spec.loader is None:
        raise ImportError("universal_gpt module spec not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.UniversalGPT


UniversalGPT = _load_universal_gpt_class()


class _FailingCompletions:
    def create(self, **_kwargs):
        raise Exception("Error code: 524 - bad_response_status_code")


class _DummyChat:
    def __init__(self):
        self.completions = _FailingCompletions()


class _DummyModels:
    @staticmethod
    def list():
        return []


class _DummyClient:
    def __init__(self):
        self.chat = _DummyChat()
        self.models = _DummyModels()


class TestUniversalGPTCheckpoint(unittest.TestCase):
    def test_merge_524_error_persists_checkpoint(self):
        original_attempts = os.environ.get("OPENAI_RETRY_ATTEMPTS")
        os.environ["OPENAI_RETRY_ATTEMPTS"] = "1"
        gpt = UniversalGPT(_DummyClient(), model="mock-model")
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                gpt.checkpoint_dir = Path(tmp_dir)

                with self.assertRaises(Exception):
                    gpt._merge_partials(["part-a", "part-b"], "task-1", "sig-1")

                checkpoint_path = gpt._checkpoint_path("task-1")
                self.assertTrue(checkpoint_path.exists())
                payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["phase"], "merge")
                self.assertEqual(payload["partials"], ["part-a", "part-b"])
        finally:
            if original_attempts is None:
                os.environ.pop("OPENAI_RETRY_ATTEMPTS", None)
            else:
                os.environ["OPENAI_RETRY_ATTEMPTS"] = original_attempts


class _SizeLimitedCompletions:
    """请求里超过 2 张图就回 413，否则回一条带图片数的假回复。"""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        content = kwargs["messages"][0]["content"]
        images = [p for p in content if isinstance(p, dict) and p.get("type") == "image_url"] if isinstance(content, list) else []
        self.calls.append(len(images))
        if len(images) > 2:
            raise Exception("Error code: 413 - {'error': {'type': 'request_too_large', 'message': 'Request exceeds the maximum size'}}")
        msg = types.SimpleNamespace(content=f"note-{len(images)}")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


class TestUniversalGPTTooLarge(unittest.TestCase):
    def _gpt(self):
        client = _DummyClient()
        client.chat.completions = _SizeLimitedCompletions()
        return UniversalGPT(client, model="mock-model"), client.chat.completions

    def _source(self):
        src = types.SimpleNamespace(title="t", tags=None, _format=[], style=None, extras=None)
        return src

    def test_413_splits_chunk_in_half_and_merges(self):
        gpt, completions = self._gpt()
        segs = [types.SimpleNamespace(start=i, end=i + 1, text=f"s{i}") for i in range(4)]
        images = [f"data:image/jpeg;base64,{i}" for i in range(4)]
        out = gpt._summarize_payload(segs, images, self._source())
        # 4 张 → 413；拆成 2+2 各成功；再合并一次（纯文字）
        self.assertEqual(completions.calls, [4, 2, 2, 0])
        self.assertEqual(out, "note-0")

    def test_413_gives_up_after_max_splits(self):
        gpt, completions = self._gpt()
        gpt._MAX_TOO_LARGE_SPLITS = 1
        segs = [types.SimpleNamespace(start=0, end=1, text="s")]
        images = [f"data:image/jpeg;base64,{i}" for i in range(12)]
        with self.assertRaises(Exception) as ctx:
            gpt._summarize_payload(segs, images, self._source())
        self.assertIn("413", str(ctx.exception))
        self.assertEqual(completions.calls, [12, 6])

    def test_other_errors_are_not_split(self):
        gpt, _ = self._gpt()
        gpt.client.chat.completions = _FailingCompletions()
        gpt._max_retry_attempts = 1
        with self.assertRaises(Exception):
            gpt._summarize_payload([], ["a", "b", "c"], self._source())


if __name__ == "__main__":
    unittest.main()
