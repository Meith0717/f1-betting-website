#!/usr/bin/env python3
"""
Test script to verify betting form functionality.
Tests that all drivers are selectable for fastest lap.
"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def test_betting_form_javascript():
    """Test that the betting form JavaScript allows all drivers for fastest lap."""

    # Get the path to betting_form.js (one level up from tests dir, then into app/static/js)
    js_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "app",
        "static",
        "js",
        "betting_form.js",
    )

    # Read the JavaScript file
    with open(js_path, "r") as f:
        js_content = f.read()

    # Test 1: Fastest lap should not be in positionSelects array
    position_selects_section = js_content.split("positionSelects = [")[1].split("]")[0]
    assert "fastest_lap" not in position_selects_section, \
        "Fastest lap still in positionSelects array"

    # Test 2: Fastest lap should be a separate variable
    assert "const fastestLapSelect = document.getElementById('fastest_lap')" in js_content, \
        "Fastest lap not properly separated"

    # Test 3: Podium positions should still prevent duplicates
    assert "Prevent duplicate selections in podium positions" in js_content, \
        "Podium duplicate prevention missing"


if __name__ == "__main__":
    test_betting_form_javascript()
    print("All tests passed!")
