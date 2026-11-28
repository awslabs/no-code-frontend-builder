# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for resolved path containment."""

from validation import validate_path_within_directory


def test_path_within_directory_rejects_a_sibling_with_the_same_prefix(tmp_path):
    base = tmp_path / 'projects'
    sibling = tmp_path / 'projects-other'
    base.mkdir()
    sibling.mkdir()

    assert validate_path_within_directory(base / 'project' / 'src', base)
    assert not validate_path_within_directory(sibling / 'secret.txt', base)
