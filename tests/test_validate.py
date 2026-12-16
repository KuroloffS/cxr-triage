import pytest

from triage.config import Settings
from triage.validate import check

from .conftest import make_cxr


@pytest.mark.parametrize("kw", [{"view": "PA"}, {"view": "AP"}, {"modality": "CR"}])
def test_accepts_frontal_chest(kw):
    assert check(make_cxr(**kw), Settings()) is None


@pytest.mark.parametrize("kw, words", [
    ({"view": "LL"}, "lateral"),
    ({"body": "KNEE"}, "KNEE"),
    ({"modality": "CT"}, "modality CT"),
    ({"size": 128}, "too small"),
])
def test_rejects(kw, words):
    assert words in check(make_cxr(**kw), Settings())
