# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright (c) 2021 ScyllaDB

from unittest.mock import patch

import pytest

from utils.get_supported_scylla_base_versions import UpgradeBaseVersion

url_base = "http://downloads.scylladb.com/unstable/scylla"


def general_test(scylla_repo="", linux_distro="", cloud_provider=None, base_version_all_sts_versions=False):
    """Return the base-version list that UpgradeBaseVersion selects for the given repo and distro."""
    version_detector = UpgradeBaseVersion(scylla_repo, linux_distro, None, base_version_all_sts_versions)
    version_detector.set_start_support_version(cloud_provider)
    _, version_list = version_detector.get_version_list()
    return version_list


SUPPORTED_VERSIONS_2025 = ["2024.1", "2024.2", "2025.1", "2025.2", "2025.3", "2025.4"]
SUPPORTED_VERSIONS_2026 = [*SUPPORTED_VERSIONS_2025, "2026.1"]


@pytest.mark.parametrize(
    "target_branch,target_rc_only,base_version_all_sts_versions,supported_versions,expected_version_set",
    [
        pytest.param("2025.1", False, False, SUPPORTED_VERSIONS_2025, {"2024.1", "2024.2", "2025.1"}, id="2025.1"),
        pytest.param("2025.2", False, False, SUPPORTED_VERSIONS_2025, {"2025.1", "2025.2"}, id="2025.2"),
        pytest.param("2025.3", False, False, SUPPORTED_VERSIONS_2025, {"2025.1", "2025.2", "2025.3"}, id="2025.3"),
        pytest.param(
            "2025.4",
            True,
            True,
            SUPPORTED_VERSIONS_2025,
            {"2025.1", "2025.2", "2025.3"},
            id="2025.4-rc-all-sts",
        ),
        pytest.param(
            "2025.4",
            False,
            True,
            SUPPORTED_VERSIONS_2025,
            {"2025.1", "2025.2", "2025.3", "2025.4"},
            id="2025.4-all-sts",
        ),
        pytest.param(
            "2026.1",
            True,
            True,
            SUPPORTED_VERSIONS_2026,
            {"2025.1", "2025.2", "2025.3", "2025.4"},
            id="2026.1-rc-all-sts",
        ),
        pytest.param(
            "2026.1",
            False,
            True,
            SUPPORTED_VERSIONS_2026,
            {"2025.1", "2025.2", "2025.3", "2025.4", "2026.1"},
            id="2026.1-all-sts",
        ),
        pytest.param("2026.1", False, False, SUPPORTED_VERSIONS_2026, {"2025.1", "2025.4", "2026.1"}, id="2026.1"),
    ],
)
def test_upgrade_matrix_stages(
    target_branch, target_rc_only, base_version_all_sts_versions, supported_versions, expected_version_set
):
    """
    Test that target branch release on Ubuntu returns correct versions while mocking available versions.

    ``supported_versions`` are the versions mocked as available, and ``expected_version_set`` the base
    versions the upgrade matrix must return for ``target_branch``:
    - When target_rc_only is True, only an RC version exists for the target branch
    - When target_rc_only is False, stable releases exist for the target branch
    - base_version_all_sts_versions considers all STS versions as base versions

    ``unsupported_versions`` is emptied for the duration of the test so the cases keep describing
    the selection algorithm alone: skipping a specific release (see ``test_unsupported_version_is_skipped``)
    is an operational decision that changes over time and must not silently rewrite these expectations.
    """
    scylla_repo = url_base + f"/branch-{target_branch}/deb/unified/latest/scylladb-{target_branch}/scylla.list"
    linux_distro = "ubuntu-focal"
    # Mock get_all_versions and get_s3_scylla_repos_mapping to simulate available versions

    mock_versions = supported_versions
    mock_repo_map = {v: f"mock_url/{v}" for v in mock_versions}
    if target_rc_only:
        mock_versions = [
            f"{target_branch}.0~rc1",
        ]
    with (
        patch("utils.get_supported_scylla_base_versions.get_all_versions", return_value=mock_versions),
        patch("utils.get_supported_scylla_base_versions.get_s3_scylla_repos_mapping", return_value=mock_repo_map),
        patch("utils.get_supported_scylla_base_versions.unsupported_versions", []),
    ):
        version_list = general_test(
            scylla_repo, linux_distro, base_version_all_sts_versions=base_version_all_sts_versions
        )
    assert set(version_list) == expected_version_set


def test_unsupported_version_is_skipped():
    """A release listed in ``unsupported_versions`` is never returned as an upgrade base version.

    2025.2 is skipped that way: its images carry a baked-in unstable repo snapshot that is pruned
    from S3 by now, so the rollback step of the rolling upgrade test cannot reinstall it (SCYLLADB-3508).
    """
    target_branch = "2026.1"
    supported_versions = ["2024.1", "2024.2", "2025.1", "2025.2", "2025.3", "2025.4", "2026.1"]
    scylla_repo = url_base + f"/branch-{target_branch}/deb/unified/latest/scylladb-{target_branch}/scylla.list"
    mock_repo_map = {v: f"mock_url/{v}" for v in supported_versions}

    with (
        patch("utils.get_supported_scylla_base_versions.get_all_versions", return_value=supported_versions),
        patch("utils.get_supported_scylla_base_versions.get_s3_scylla_repos_mapping", return_value=mock_repo_map),
        patch("utils.get_supported_scylla_base_versions.unsupported_versions", ["2025.2"]),
    ):
        version_list = general_test(scylla_repo, "ubuntu-focal", base_version_all_sts_versions=True)

    assert set(version_list) == {"2025.1", "2025.3", "2025.4", "2026.1"}


def test_master_all_sts_versions():
    """Test master branch returns both last LTS and last STS when base_version_all_sts_versions is True."""
    scylla_repo = url_base + "/master/rpm/centos/latest/scylla.repo"
    linux_distro = "centos"
    # Provide a repo map with multiple enterprise versions including LTS and STS
    mock_supported_versions = [
        "2024.1",  # LTS previous year
        "2024.2",  # STS
        "2024.5",  # STS later in year
        "2025.1",  # LTS current year
        "2025.2",  # Latest STS
    ]
    mock_repo_map = {v: f"mock_url/{v}" for v in mock_supported_versions}
    # get_all_versions should return at least one non-rc artifact per version
    with (
        patch(
            "utils.get_supported_scylla_base_versions.get_all_versions",
            return_value=["2024.1", "2024.2", "2025.1", "2025.2", "2025.3", "2025.4", "2026.1"],
        ),
        patch("utils.get_supported_scylla_base_versions.get_s3_scylla_repos_mapping", return_value=mock_repo_map),
        # keep this an algorithm test: the real skip list changes over time, see test_unsupported_version_is_skipped
        patch("utils.get_supported_scylla_base_versions.unsupported_versions", []),
    ):
        version_detector = UpgradeBaseVersion(scylla_repo, linux_distro, None, base_version_all_sts_versions=True)
        version_detector.set_start_support_version(None)
        _, version_list = version_detector.get_version_list()
    # Expect last LTS (2025.1) and last STS (2025.2)
    assert set(version_list) == {"2025.1", "2025.2"}
