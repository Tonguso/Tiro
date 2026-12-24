"""Run cached-media pipeline children from a source checkout without bundled Python."""
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/subs'))


@pytest.fixture(autouse=True)
def source_children(monkeypatch, tmp_path, request):
    if request.module.__name__.split('.')[-1] not in {
        'test_ass_mux', 'test_subtitle_media_matrix', 'test_supervision_matrix',
    }:
        return
    from tiro_subs import paths
    if not os.path.isfile(paths.PYTHON):
        monkeypatch.setattr(paths, 'PYTHON', sys.executable)
    # Synthetic cached media never uses the GPU. Keep child temp files and locks local.
    monkeypatch.setenv('TMP', str(tmp_path))
    monkeypatch.setenv('TEMP', str(tmp_path))
