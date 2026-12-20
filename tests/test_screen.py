import pytest
from PIL import Image

from localdive.agent import screen


def test_changed_identical_and_different():
    a = Image.new("RGB", (320, 180), (10, 10, 10))
    assert not screen.changed(a, a.copy())
    b = Image.new("RGB", (320, 180), (200, 200, 200))
    assert screen.changed(a, b)


def test_changed_ignores_tiny_noise():
    a = Image.new("RGB", (320, 180), (100, 100, 100))
    b = a.copy()
    b.putpixel((3, 3), (110, 110, 110))
    assert not screen.changed(a, b)


@pytest.mark.desktop
def test_capture_matches_size():
    img = screen.capture()
    assert img.size == screen.size()
