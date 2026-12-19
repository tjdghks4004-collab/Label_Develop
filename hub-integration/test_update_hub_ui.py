import importlib.util
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('ui',Path(__file__).with_name('update_hub_ui.py'))
ui=importlib.util.module_from_spec(spec);spec.loader.exec_module(ui)


class UiUpdateTest(unittest.TestCase):
    def test_unknown_version_does_not_write_any_files(self):
        with tempfile.TemporaryDirectory() as directory:
            public=Path(directory)
            original={name:b'custom source' for name in ('app.mjs','login.html','style.css')}
            for name,data in original.items():(public/name).write_bytes(data)
            with self.assertRaisesRegex(RuntimeError,'no files were changed'):ui.render_updates(public)
            self.assertEqual({name:(public/name).read_bytes() for name in original},original)


if __name__=='__main__':unittest.main()
