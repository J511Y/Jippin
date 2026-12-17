"""The offline CPU reader must preserve mask semantics and bound temporary work."""

from types import SimpleNamespace

import pytest

import mask_memory


def _reader():
    processor_type = type(
        "Mask2FormerImageProcessor",
        (),
        {
            "__module__": "transformers.models.mask2former.image_processing_mask2former",
            "__call__": lambda self, **kwargs: kwargs,
            "post_process_instance_segmentation": lambda self, *a, **kw: "original",
        },
    )
    return processor_type()


def test_only_known_offline_cpu_processor_is_wrapped():
    base = _reader()
    for device, version in (("cuda", "4.46.3"), ("cpu", "5.0.0")):
        assert mask_memory.for_reader(base, device_type=device, version=version) is base
    other = object()
    assert mask_memory.for_reader(other, device_type="cpu", version="4.46.3") is other
    reader = mask_memory.for_reader(base, device_type="cpu", version="4.46.3")
    assert reader is not base
    assert reader(images=["frame"]) == {"images": ["frame"]}
    assert reader.post_process_instance_segmentation("other", 0.5) == "original"


def _call(outputs, **options):
    processor = mask_memory.for_reader(_reader(), device_type="cpu", version="4.46.3")
    return processor.post_process_instance_segmentation(
        outputs,
        **{
            "threshold": 0.35,
            "target_sizes": [(21, 47)],
            "return_binary_maps": True,
            "mask_threshold": 0.5,
            **options,
        },
    )


def _input(torch, n):
    return SimpleNamespace(
        class_queries_logits=torch.tensor([[[9.0, -9.0, -9.0]]]).repeat(1, n, 1),
        masks_queries_logits=torch.ones((1, n, 6, 9)),
    )


def test_other_modes_fall_back_without_interpreting_outputs():
    torch = pytest.importorskip("torch")
    outputs = _input(torch, 2)
    for change in (
        {"return_binary_maps": False},
        {"return_coco_annotation": True},
        {"target_sizes": None},
        {"target_sizes": [(25, 45), (25, 45)]},
        {"target_sizes": [(991, 1)]},
        {"mask_threshold": 0.3},
    ):
        assert _call(outputs, **change) == "original"
    outputs.masks_queries_logits = outputs.masks_queries_logits.half()
    assert _call(outputs) == "original"


def test_empty_output_and_masks_that_disappear_when_scaled_down():
    torch = pytest.importorskip("torch")
    outputs = _input(torch, 4)
    outputs.masks_queries_logits.fill_(-1)
    outputs.masks_queries_logits[0, 0, -1, -1] = 8
    assert len(_call(outputs)[0]["segments_info"]) == 1
    for result in (
        _call(outputs, target_sizes=[(1, 1)]),
        _call(outputs, threshold=1.0),
    ):
        assert result[0]["segments_info"] == []
        assert result[0]["segmentation"].eq(-1).all()
        assert result[0]["segmentation"].ndim == 2


def test_repeated_query_keeps_both_labels_and_global_order():
    torch = pytest.importorskip("torch")
    outputs = _input(torch, 3)
    outputs.class_queries_logits[0, 0, 1] = 9
    outputs.class_queries_logits[0, 2, 2] = 50
    outputs.masks_queries_logits.mul_(12)
    outputs.masks_queries_logits[0, 0, :, :5] = -12
    expected, indices = (
        outputs.class_queries_logits[0]
        .softmax(-1)[:, :-1]
        .flatten()
        .topk(3, sorted=False)
    )
    result = _call(outputs)[0]
    masks = result["segmentation"]
    assert masks.shape == (3, 21, 47) and masks.dtype == torch.float32
    assert len(result["segments_info"]) == 3
    for i, item in enumerate(result["segments_info"]):
        assert item["id"] == i and item["label_id"] == int(indices[i] % 2)
        assert item["was_fused"] is False
        assert 0 < item["score"] <= float(expected[i])
        assert masks[i, 0, 0] == int(indices[i] // 2 == 1)
        assert masks[i, -1, -1] == 1


def test_low_probability_and_background_never_expand_to_full_sheet(monkeypatch):
    torch = pytest.importorskip("torch")
    inputs = _input(torch, 300)
    inputs.class_queries_logits[0, 19:, 2] = 60
    inputs.masks_queries_logits[0, 5:9].fill_(-1)
    sizes = []
    resize = torch.nn.functional.interpolate

    def observe(data, **kw):
        sizes.append((kw["mode"], data.shape[1]))
        return resize(data, **kw)

    monkeypatch.setattr(torch.nn.functional, "interpolate", observe)
    result = _call(inputs)[0]
    assert len(result["segments_info"]) == 15
    assert max(n for _, n in sizes) <= 8
    assert sum(n for k, n in sizes if k == "bilinear") == 19
    assert sum(n for k, n in sizes if k == "nearest") == 15


def test_exact_match_with_installed_private_reader():
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    if transformers.__version__ != "4.46.3":
        pytest.skip("compare only with the reader version used on the private host")
    original = transformers.Mask2FormerImageProcessor()
    gen = torch.Generator().manual_seed(274)
    inputs = SimpleNamespace(
        class_queries_logits=torch.randn((1, 21, 5), generator=gen),
        masks_queries_logits=torch.randn((1, 21, 17, 21), generator=gen),
    )
    for size in ((89, 103), (35, 31), (1, 1)):
        options = dict(
            target_sizes=[size],
            threshold=0.18,
            mask_threshold=0.5,
            return_binary_maps=True,
        )
        expected = original.post_process_instance_segmentation(inputs, **options)[0]
        actual = _call(inputs, **options)[0]
        assert actual["segments_info"] == expected["segments_info"]
        torch.testing.assert_close(
            actual["segmentation"], expected["segmentation"], rtol=0, atol=0
        )
