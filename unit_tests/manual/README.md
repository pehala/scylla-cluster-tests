# Manual tests

Tests in this directory need real infrastructure (SSH access, cloud accounts, Docker with network access). Pytest
skips them unless it runs with `--manual`: each file sets `pytestmark = pytest.mark.manual`, and
`unit_tests/conftest.py` skips the tests with that mark. Add the mark to every new file here. Run a test by hand with
`uv run pytest --manual unit_tests/manual/<file>`.

| File | Needs | How to run |
|------|-------|------------|
| `test_manual.py` | Depends on the class (stress tools, AWS credentials) | `uv run pytest --manual unit_tests/manual/test_manual.py -k <ClassName>` |
| `test_remoter.py` | `~/.ssh/scylla_test_id_ed25519` listed in the user's `~/.ssh/authorized_keys`, local sshd | `uv run pytest --manual unit_tests/manual/test_remoter.py -k <test_name>`. The `TestRemoteCmdRunners` tests need their commented-out `parameterized.expand(...)` turned into a `pytest.mark.parametrize` first |
| `test_vector_install_script.py` | Docker, network access | `uv run pytest --manual unit_tests/manual/test_vector_install_script.py` |
| `test_kernel_panic.py` | Cloud credentials for the backend | `uv run pytest --manual unit_tests/manual/test_kernel_panic.py -v -s` |
| `test_azure_vm_provider_reboot.py` | Azure credentials | `uv run pytest --manual unit_tests/manual/test_azure_vm_provider_reboot.py -v -s` |
