"""Bound mask interpolation on the private CPU reader for Work originals."""

from __future__ import annotations

_CHUNK = 8
_GRID = (384, 384)


def for_reader(processor, *, device_type, version):
    """Use the same scoring grid and rules as the installed 4.46.3 reader."""
    cls = type(processor)
    if (
        device_type == "cpu"
        and version == "4.46.3"
        and cls.__name__ == "Mask2FormerImageProcessor"
        and cls.__module__
        == "transformers.models.mask2former.image_processing_mask2former"
    ):
        return _Reader(processor)
    return processor


class _Reader:
    """Only the offline handler's one-sheet binary-map call is specialized."""

    def __init__(self, processor):
        self._processor = processor

    def __call__(self, *args, **kwargs):
        return self._processor(*args, **kwargs)

    def post_process_instance_segmentation(self, outputs, *args, **kwargs):
        if not args and _supported(outputs, kwargs):
            return _binary_maps(outputs, kwargs["target_sizes"][0], kwargs["threshold"])
        return self._processor.post_process_instance_segmentation(
            outputs, *args, **kwargs
        )


def _supported(outputs, options):
    import torch

    if (
        options.keys()
        != {"threshold", "mask_threshold", "return_binary_maps", "target_sizes"}
        or options["return_binary_maps"] is not True
        or options["mask_threshold"] != 0.5
        or not isinstance(options["threshold"], float)
        or not 0 < options["threshold"] <= 1
    ):
        return False
    sizes = options["target_sizes"]
    if not (
        isinstance(sizes, list)
        and len(sizes) == 1
        and isinstance(sizes[0], tuple)
        and len(sizes[0]) == 2
        and all(type(n) is int and 0 < n <= 990 for n in sizes[0])
    ):
        return False
    logits = outputs.class_queries_logits
    masks = outputs.masks_queries_logits
    return (
        logits.ndim == 3
        and masks.ndim == 4
        and logits.shape[0] == 1
        and logits.shape[:2] == masks.shape[:2]
        and logits.shape[1] > 0
        and logits.shape[2] > 1
        and logits.dtype == masks.dtype == torch.float32
        and logits.device.type == masks.device.type == "cpu"
        and not logits.requires_grad
        and not masks.requires_grad
    )


def _binary_maps(outputs, size, threshold):
    import torch
    from torch.nn.functional import interpolate

    logits = outputs.class_queries_logits[0]
    masks = outputs.masks_queries_logits
    count, classes = logits.shape
    # Keep global top-k order, including distinct labels of the same query.
    # A binary mask's mean sigmoid cannot increase a class score.
    scores = logits.softmax(-1)[:, :-1]
    top, indices = scores.flatten().topk(count, sorted=False)
    selected = [i for i, score in enumerate(top.tolist()) if score >= threshold]
    queries = indices // (classes - 1)
    labels = (indices % (classes - 1)).tolist()
    accepted = []
    for offset in range(0, len(selected), _CHUNK):
        positions = selected[offset : offset + _CHUNK]
        grid = interpolate(
            masks.index_select(1, queries[positions]),
            size=_GRID,
            mode="bilinear",
            align_corners=False,
        )[0]
        binary = (grid > 0).float()
        area = binary.flatten(1).sum(1)
        mass = (grid.sigmoid() * binary).flatten(1).sum(1)
        confidence = top[positions] * (mass / (area + 1e-6))
        for i, score in enumerate(confidence.tolist()):
            if score >= threshold:
                # A byte copy releases the rest of this chunk immediately.
                accepted.append(
                    (labels[positions[i]], round(score, 6), binary[i].byte())
                )

    # Only passing masks need the original size. Write directly into the final
    # float32 stack and check emptiness after nearest-neighbour resampling.
    stack = torch.empty((len(accepted), *size), dtype=torch.float32)
    segments = []
    for label, score, mask in accepted:
        plane = interpolate(mask[None, None].float(), size=size, mode="nearest")[0, 0]
        if not plane.any():
            continue
        index = len(segments)
        stack[index].copy_(plane)
        segments.append(
            {"id": index, "label_id": label, "score": score, "was_fused": False}
        )
    segmentation = stack[: len(segments)] if segments else torch.full(size, -1.0)
    return [{"segmentation": segmentation, "segments_info": segments}]
