# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_user_docs_under_docs_en_use_rst_only() -> None:
    docs_en = REPO_ROOT / 'docs' / 'en'
    assert docs_en.is_dir()
    assert sorted(docs_en.rglob('*.md')) == []
