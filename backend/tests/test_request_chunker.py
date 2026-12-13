import importlib.util
import pathlib
import unittest
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "app" / "gpt" / "request_chunker.py"
spec = importlib.util.spec_from_file_location("request_chunker", MODULE_PATH)
if spec is None or spec.loader is None:
    raise ImportError("request_chunker module spec not found")
request_chunker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(request_chunker)
RequestChunker = request_chunker.RequestChunker


@dataclass
class DummySeg:
    start: float
    end: float
    text: str


def build_messages(segments, image_urls, **_):
    content = [{"type": "text", "text": "".join(s.text for s in segments)}]
    for url in image_urls:
        content.append({"type": "image_url", "image_url": {"url": url, "detail": "auto"}})
    return [{"role": "user", "content": content}]


def size_estimator(messages):
    size = 0
    for part in messages[0]["content"]:
        if part["type"] == "text":
            size += len(part["text"])
        else:
            size += len(part["image_url"]["url"])
    return size


class TestRequestChunker(unittest.TestCase):
    def test_chunk_segments_preserves_order_and_content(self):
        segments = [
            DummySeg(0, 1, "aaaa"),
            DummySeg(1, 2, "bbbb"),
            DummySeg(2, 3, "cccc"),
        ]
        chunker = RequestChunker(build_messages, max_bytes=8, size_estimator=size_estimator)
        chunks = chunker.chunk(segments, [])
        texts = ["".join(seg.text for seg in c.segments) for c in chunks]
        self.assertEqual("".join(texts), "aaaabbbbcccc")
        self.assertTrue(all(texts))

    def test_chunk_images_distributed_across_batches(self):
        segments = [DummySeg(0, 1, "aa")]
        images = ["i" * 6, "j" * 6, "k" * 6]
        chunker = RequestChunker(build_messages, max_bytes=10, size_estimator=size_estimator)
        chunks = chunker.chunk(segments, images)
        all_images = [img for c in chunks for img in c.image_urls]
        self.assertEqual(all_images, images)

    def test_chunk_images_are_not_front_loaded_when_multiple_segment_chunks(self):
        segments = [
            DummySeg(0, 1, "aaaaaa"),
            DummySeg(1, 2, "bbbbbb"),
            DummySeg(2, 3, "cccccc"),
        ]
        images = ["11111", "22222", "33333"]
        chunker = RequestChunker(build_messages, max_bytes=12, size_estimator=size_estimator)
        chunks = chunker.chunk(segments, images)

        self.assertGreaterEqual(len(chunks), 3)
        image_counts = [len(c.image_urls) for c in chunks]
        self.assertGreater(image_counts[1], 0)
        self.assertGreater(image_counts[2], 0)
        all_images = [img for c in chunks for img in c.image_urls]
        self.assertEqual(all_images, images)

    def test_split_oversized_segment(self):
        segments = [DummySeg(0, 1, "x" * 25)]
        chunker = RequestChunker(build_messages, max_bytes=10, size_estimator=size_estimator)
        chunks = chunker.chunk(segments, [])
        combined = "".join(seg.text for c in chunks for seg in c.segments)
        self.assertEqual(combined, "x" * 25)

    def test_max_images_caps_each_chunk_and_keeps_order(self):
        segments = [DummySeg(i, i + 1, "s") for i in range(10)]
        images = [f"img{i:02d}" for i in range(23)]
        chunker = RequestChunker(build_messages, max_bytes=10_000, size_estimator=size_estimator, max_images=5)
        chunks = chunker.chunk(segments, images)
        self.assertEqual(len(chunks), 5)
        self.assertTrue(all(len(c.image_urls) <= 5 for c in chunks))
        self.assertEqual([img for c in chunks for img in c.image_urls], images)
        # 转写也跟着分到每一批里，图片不会和自己那段转写分开
        self.assertTrue(all(c.segments for c in chunks))
        self.assertEqual([seg.start for c in chunks for seg in c.segments], list(range(10)))

    def test_images_over_byte_budget_spread_with_transcript(self):
        # 文字一批就放得下，但加上图片超了：以前图片先塞满第一批，现在按总量均分
        segments = [DummySeg(i, i + 1, "t" * 10) for i in range(8)]
        images = ["x" * 30 for _ in range(12)]
        chunker = RequestChunker(build_messages, max_bytes=120, size_estimator=size_estimator)
        chunks = chunker.chunk(segments, images)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertLessEqual(size_estimator(build_messages(c.segments, c.image_urls)), 120)
            self.assertTrue(c.segments)
        self.assertEqual([img for c in chunks for img in c.image_urls], images)
        self.assertEqual("".join(seg.text for c in chunks for seg in c.segments), "t" * 80)

    def test_images_without_segments(self):
        images = ["a" * 4, "b" * 4, "c" * 4]
        chunker = RequestChunker(build_messages, max_bytes=100, size_estimator=size_estimator, max_images=2)
        chunks = chunker.chunk([], images)
        self.assertEqual([c.image_urls for c in chunks], [["aaaa", "bbbb"], ["cccc"]])

    def test_group_texts_by_budget(self):
        chunker = RequestChunker(build_messages, max_bytes=10, size_estimator=size_estimator)

        def build_text_messages(texts, *_args, **_kwargs):
            content = [{"type": "text", "text": "".join(texts)}]
            return [{"role": "user", "content": content}]

        groups = chunker.group_texts_by_budget(["aaaaa", "bbbbb", "ccccc"], build_text_messages)
        self.assertEqual(groups, [["aaaaa", "bbbbb"], ["ccccc"]])


if __name__ == "__main__":
    unittest.main()
