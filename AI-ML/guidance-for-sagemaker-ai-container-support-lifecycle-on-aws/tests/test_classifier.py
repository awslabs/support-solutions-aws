# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from src.eol.classifier import classify


def test_past_eol_is_red():
    r = classify(-1)
    assert r["band"] == "PAST_EOL"
    assert r["color"] == "🔴"


def test_boundary_zero_is_runway():
    assert classify(0)["band"] == "RUNWAY"


def test_boundary_runway_edge_inclusive():
    assert classify(90)["band"] == "RUNWAY"
    assert classify(91)["band"] == "SUPPORTED"


def test_supported_is_green():
    r = classify(200)
    assert r["band"] == "SUPPORTED"
    assert r["color"] == "🟢"


def test_unknown_when_days_none():
    r = classify(None)
    assert r["band"] == "UNKNOWN"
    assert r["color"] == "⚪"


def test_recommended_target_passthrough_does_not_change_band():
    r = classify(-5, recommended_target="djl-inference:0.31.0-lmi")
    assert r["band"] == "PAST_EOL"
    assert r["recommended_target"] == "djl-inference:0.31.0-lmi"


def test_custom_runway_window():
    assert classify(120, runway_days=180)["band"] == "RUNWAY"
