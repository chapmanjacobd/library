from types import SimpleNamespace

from library.utils import arg_utils


def test_override_config_keeps_saved_extractor_config():
    args = SimpleNamespace(
        defaults={},
        extractor_config={"ext": []},
        ext=(),
        profiles=["filesystem"],
        verbose=0,
    )
    saved = {
        "ext": [".mp4"],
        "profiles": ["video"],
        "prog": "library database add filesystem",
    }

    overridden = arg_utils.override_config(args, saved)

    assert overridden.extractor_config == saved
