import tracemalloc

from trove_ingest.metadata import _is_video


def test_video_brand_after_four_kib_is_detected():
    brands = b"xxxx" * 1021 + b"avc1"
    data = (16 + len(brands)).to_bytes(4, "big") + b"ftyptest\x00\x00\x00\x00" + brands

    assert _is_video(data, "application/octet-stream")


def test_large_ftyp_box_does_not_build_a_brand_set():
    brands = b"".join(index.to_bytes(4, "big") for index in range(100_000))
    data = (16 + len(brands)).to_bytes(4, "big") + b"ftyptest\x00\x00\x00\x00" + brands
    tracemalloc.start()
    try:
        assert not _is_video(data, "application/octet-stream")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 1024 * 1024
