import tempfile
import unittest
from pathlib import Path

from app.open_pipeline import _scene_html, load_preset


class OpenPipelinePresetTests(unittest.TestCase):
    def test_all_named_presets_resolve(self):
        self.assertEqual(load_preset("Story Mode")["name"], "Story Mode")
        self.assertEqual(load_preset("Bhakti Status")["name"], "Bhakti Status")
        self.assertEqual(load_preset("Fact Reel")["name"], "Fact Reel")

    def test_scene_html_uses_preset_motion_and_caption_style(self):
        with tempfile.TemporaryDirectory() as tmp:
            preset = load_preset("Bhakti Status")
            path = _scene_html(
                {"narration": "जय श्री राम", "prompt": "A devotional sunrise"},
                1, 6.0, preset, "/* bundled gsap test stub */", Path(tmp)
            )
            html = path.read_text(encoding="utf-8")
            self.assertIn('data-composition-id="prince-scene-01"', html)
            self.assertIn('data-start="0"', html)
            self.assertIn('data-duration="6.000"', html)
            self.assertIn("background:linear-gradient(120deg,#241b10e8", html)
            self.assertIn("sine.inOut", html)
            self.assertIn("PRINCE · @princeurfsmart", html)


if __name__ == "__main__":
    unittest.main()
