"""测试公共夹具：原始响应存储重定向到临时目录，不污染仓库 var/。"""
import pytest


@pytest.fixture(autouse=True)
def _raw_payload_dir(tmp_path, settings):
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw_payloads"
