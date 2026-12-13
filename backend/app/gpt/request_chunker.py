from dataclasses import dataclass
from typing import Callable, List, Optional


@dataclass
class ChunkPayload:
    segments: list
    image_urls: list


class RequestChunker:
    def __init__(self, message_builder: Callable, max_bytes: int, size_estimator: Optional[Callable] = None,
                 max_images: Optional[int] = None):
        self.message_builder = message_builder
        self.max_bytes = max_bytes
        self.size_estimator = size_estimator
        # 每个请求最多带几张图（None/<=0 = 不限）。Anthropic 单请求有图片张数和 32 MB 的上限
        self.max_images = max_images if max_images and max_images > 0 else None

    def estimate(self, messages) -> int:
        if self.size_estimator:
            return self.size_estimator(messages)
        import json
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))

    def _messages_size(self, segments, image_urls, **kwargs) -> int:
        messages = self.message_builder(segments, image_urls, **kwargs)
        return self.estimate(messages)

    def _get_text(self, segment) -> str:
        if isinstance(segment, dict):
            return segment.get("text", "")
        return getattr(segment, "text", "")

    def _make_segment(self, segment, text: str):
        if isinstance(segment, dict):
            new_seg = dict(segment)
            new_seg["text"] = text
            return new_seg
        if hasattr(segment, "__dict__"):
            data = dict(segment.__dict__)
            data["text"] = text
            return type(segment)(**data)
        return type(segment)(segment.start, segment.end, text)

    def _split_segment_to_fit(self, segment, **kwargs):
        text = self._get_text(segment)
        if not text:
            raise ValueError("empty segment cannot be split")
        lo, hi = 1, len(text)
        best = None
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = self._make_segment(segment, text[:mid])
            size = self._messages_size([candidate], [], **kwargs)
            if size <= self.max_bytes:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if best is None:
            raise ValueError("single segment too large to fit request")
        head = self._make_segment(segment, text[:best])
        tail = self._make_segment(segment, text[best:])
        return head, tail

    def chunk(self, segments: list, image_urls: list, **kwargs) -> List[ChunkPayload]:
        segments = list(segments or [])
        image_urls = list(image_urls or [])
        if not segments and not image_urls:
            return []

        chunks: List[ChunkPayload] = []
        seg_idx = 0

        while seg_idx < len(segments):
            batch_segments = []
            while seg_idx < len(segments):
                candidate = batch_segments + [segments[seg_idx]]
                size = self._messages_size(candidate, [], **kwargs)
                if size <= self.max_bytes:
                    batch_segments = candidate
                    seg_idx += 1
                    continue
                if not batch_segments:
                    head, tail = self._split_segment_to_fit(segments[seg_idx], **kwargs)
                    segments[seg_idx] = head
                    segments.insert(seg_idx + 1, tail)
                    continue
                break

            if not batch_segments:
                raise ValueError("unable to fit any content into chunk")

            chunks.append(ChunkPayload(segments=batch_segments, image_urls=[]))

        if not image_urls:
            return chunks

        return self._chunk_with_images(segments, image_urls, len(chunks), **kwargs)

    @staticmethod
    def _split_evenly(items: list, n: int) -> List[list]:
        """把 items 按顺序切成 n 份，前后份数相差不超过 1（允许空份）。"""
        size, extra = divmod(len(items), n)
        out, pos = [], 0
        for i in range(n):
            step = size + (1 if i < extra else 0)
            out.append(items[pos:pos + step])
            pos += step
        return out

    def _chunk_with_images(self, segments: list, image_urls: list, text_chunks: int, **kwargs) -> List[ChunkPayload]:
        """图片和文字一起分批：先算出最少要几批（文字预算、图片张数上限、总字节），
        再把转写和图片都按时间顺序均分到这些批里，保证每批的图片和它对应的那段转写在一起；
        某一批仍超预算就多分一批重来。"""
        total_images = len(image_urls)
        for image in image_urls:
            if self._messages_size([], [image], **kwargs) > self.max_bytes:
                raise ValueError("single image payload exceeds max_bytes")

        image_bytes = sum(len(url) for url in image_urls)
        text_bytes = self._messages_size(segments, [], **kwargs) if segments else 0
        needed = max(
            1,
            text_chunks,
            -(-(image_bytes + text_bytes) // self.max_bytes),
            -(-total_images // self.max_images) if self.max_images else 1,
        )

        while True:
            seg_groups = self._split_evenly(segments, needed) if segments else [[] for _ in range(needed)]
            img_groups = self._split_evenly(image_urls, needed)
            chunks = [ChunkPayload(segments=s, image_urls=i) for s, i in zip(seg_groups, img_groups) if s or i]
            fits = all(
                self._messages_size(c.segments, c.image_urls, **kwargs) <= self.max_bytes
                and (self.max_images is None or len(c.image_urls) <= self.max_images)
                for c in chunks
            )
            if fits:
                return chunks
            if needed >= len(segments) + total_images:
                # 已经一段/一张一批了还放不下：只可能是超长的单段转写，退回逐段切分
                break
            needed += 1

        fallback = self.chunk(segments, [], **kwargs)
        fallback.extend(ChunkPayload(segments=[], image_urls=[image]) for image in image_urls)
        return fallback

    def group_texts_by_budget(self, texts: List[str], build_messages: Callable, **kwargs) -> List[List[str]]:
        groups: List[List[str]] = []
        idx = 0
        while idx < len(texts):
            group: List[str] = []
            while idx < len(texts):
                candidate = group + [texts[idx]]
                try:
                    messages = build_messages(candidate, [], **kwargs)
                except TypeError:
                    messages = build_messages(candidate, **kwargs)
                size = self.estimate(messages)
                if size <= self.max_bytes:
                    group = candidate
                    idx += 1
                    continue
                if not group:
                    raise ValueError("single text block exceeds max_bytes")
                break
            groups.append(group)
        return groups
