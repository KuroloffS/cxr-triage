"""Runs the real NIH DenseNet. Skipped if torchxrayvision weights cannot be loaded."""
import pytest

from .conftest import make_cxr


@pytest.fixture(scope="module")
def model():
    try:
        from triage.model import TriageModel
        return TriageModel()
    except Exception as e:  # no network for first weight download
        pytest.skip(f"model unavailable: {e}")


def test_predict_shapes_and_ranges(model):
    ds = make_cxr(size=600)
    p = model.predict(ds)
    assert len(p.scores) == 14                                   # the 14 ChestX-ray14 labels
    assert all(0 <= v <= 1 for v in p.scores.values())
    assert p.heatmap.shape == p.display.shape == (600, 600)
    assert 0 <= p.heatmap.min() and p.heatmap.max() in (0.0, 1.0)  # rescaled so the peak is exactly 1
    assert p.heatmap_finding == max(p.scores, key=p.scores.get)


def test_monochrome1_is_inverted(model):
    from triage.model import dicom_to_uint8
    ds = make_cxr()
    a = dicom_to_uint8(ds)
    ds.PhotometricInterpretation = "MONOCHROME1"
    assert abs(int(dicom_to_uint8(ds).mean()) - (255 - int(a.mean()))) <= 2
