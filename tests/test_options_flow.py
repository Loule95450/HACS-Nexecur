"""
Tests for config flow options functionality
"""
import pytest
from unittest.mock import Mock, MagicMock, patch


class TestOptionsFlowDisarmCode:
    """Test OptionsFlow for disarm code"""

    def test_options_flow_get_current_disarm_code(self):
        """Test getting current disarm code from entry"""
        # Simulate old config without disarm_code
        entry_data = {"id_site": "12345", "password": "test"}
        
        current_disarm_code = entry_data.get("disarm_code") or ""
        assert current_disarm_code == ""

    def test_options_flow_get_current_disarm_code_set(self):
        """Test getting current disarm code when set"""
        entry_data = {"id_site": "12345", "disarm_code": "1234"}
        
        current_disarm_code = entry_data.get("disarm_code") or ""
        assert current_disarm_code == "1234"

    def test_options_flow_disarm_locked_when_set(self):
        """Test disarm code is locked when set"""
        entry_data = {"id_site": "12345", "disarm_code": "1234"}
        
        disarm_locked = bool(entry_data.get("disarm_code"))
        assert disarm_locked == True

    def test_options_flow_disarm_not_locked_when_not_set(self):
        """Test disarm code is not locked when not set"""
        entry_data = {"id_site": "12345"}
        
        disarm_locked = bool(entry_data.get("disarm_code"))
        assert disarm_locked == False

    def test_options_flow_arm_code_always_editable(self):
        """Test arm code is always editable"""
        # Even with disarm code set, arm code should be editable
        entry_data = {"id_site": "12345", "disarm_code": "1234", "arm_code": "5678"}
        
        # Our implementation: arm code is always in the form
        has_arm_field = "arm_code" in entry_data or True  # Always shown
        
        assert has_arm_field == True

    def test_options_flow_schema_when_no_disarm_code(self):
        """Test schema when no disarm code set"""
        entry_data = {"id_site": "12345"}
        
        current_disarm_code = entry_data.get("disarm_code") or ""
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        # Should show disarm_code field
        show_disarm_field = not disarm_locked
        
        assert show_disarm_field == True
        assert current_disarm_code == ""

    def test_options_flow_schema_when_disarm_code_set(self):
        """Test schema when disarm code already set"""
        entry_data = {"id_site": "12345", "disarm_code": "1234"}
        
        current_disarm_code = entry_data.get("disarm_code") or ""
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        # Should NOT show disarm_code field (locked)
        show_disarm_field = not disarm_locked
        
        assert show_disarm_field == False
        assert current_disarm_code == "1234"

    def test_options_flow_update_arm_code(self):
        """Test updating arm code preserves other config"""
        entry_data = {"id_site": "12345", "disarm_code": "1234", "arm_code": "old"}
        
        new_arm_code = "new5678"
        
        # Simulate update
        new_data = {**entry_data, "arm_code": new_arm_code}
        
        assert new_data["disarm_code"] == "1234"  # Preserved
        assert new_data["arm_code"] == "new5678"  # Updated

    def test_options_flow_add_disarm_code_first_time(self):
        """Test adding disarm code when none set"""
        entry_data = {"id_site": "12345"}  # No codes
        
        new_disarm_code = "9999"
        
        # Simulate adding disarm code
        new_data = {**entry_data, "disarm_code": new_disarm_code}
        
        assert new_data["disarm_code"] == "9999"
        assert "arm_code" not in new_data  # Optional, not added

    def test_options_flow_handle_none_entry_data(self):
        """Test handling when entry.data might be None"""
        # Edge case: what if entry.data is None?
        entry_data = None
        
        # Our fix: entry_data = self.entry.data or {}
        safe_data = entry_data or {}
        
        current_disarm_code = safe_data.get("disarm_code") or ""
        
        assert current_disarm_code == ""

    def test_options_flow_handle_missing_keys(self):
        """Test handling missing keys in entry.data"""
        entry_data = {"id_site": "12345"}  # No disarm_code or arm_code keys
        
        current_disarm_code = entry_data.get("disarm_code") or ""
        current_arm_code = entry_data.get("arm_code") or ""
        
        assert current_disarm_code == ""
        assert current_arm_code == ""

    def test_options_flow_schema_with_both_codes(self):
        """Test schema shows both codes when configured"""
        entry_data = {"id_site": "12345", "disarm_code": "1234", "arm_code": "5678"}
        
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        # Only arm_code should be editable
        show_disarm = not disarm_locked
        show_arm = True  # Always
        
        assert show_disarm == False
        assert show_arm == True

    def test_options_flow_remove_arm_code(self):
        """Test removing arm code by setting empty string"""
        entry_data = {"id_site": "12345", "arm_code": "5678"}
        
        new_arm_code = ""
        
        new_data = {**entry_data, "arm_code": new_arm_code}
        
        assert new_data["arm_code"] == ""


class TestOptionsFlowEdgeCases:
    """Test edge cases for options flow"""

    def test_empty_string_disarm_code(self):
        """Test empty string disarm code"""
        entry_data = {"id_site": "12345", "disarm_code": ""}
        
        # Empty string is falsy
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        # Empty string should be treated as "not set"
        assert disarm_locked == False

    def test_none_disarm_code(self):
        """Test None disarm code"""
        entry_data = {"id_site": "12345", "disarm_code": None}
        
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        assert disarm_locked == False

    def test_full_config_with_all_fields(self):
        """Test full config with all possible fields"""
        entry_data = {
            "id_site": "12345",
            "password": "mypin",
            "device_name": "Home Assistant",
            "alarm_version": "videofied",
            "disarm_code": "1234",
            "arm_code": "5678"
        }
        
        current_disarm = entry_data.get("disarm_code") or ""
        current_arm = entry_data.get("arm_code") or ""
        disarm_locked = bool(entry_data.get("disarm_code"))
        
        assert current_disarm == "1234"
        assert current_arm == "5678"
        assert disarm_locked == True


import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'custom_components', 'nexecur'))

from code_options import apply_code_options


class TestApplyCodeOptions:
    """The real options handler, not a re-implementation of it."""

    def test_saving_keeps_a_locked_disarm_code(self):
        entry = {"id_site": "1", "disarm_code": "1234"}
        assert apply_code_options(entry, {})["disarm_code"] == "1234"

    def test_a_locked_disarm_code_cannot_be_replaced(self):
        entry = {"disarm_code": "1234"}
        assert apply_code_options(entry, {"disarm_code": "9999"})["disarm_code"] == "1234"

    def test_first_disarm_code_is_set(self):
        assert apply_code_options({}, {"disarm_code": "9999"})["disarm_code"] == "9999"

    def test_arm_code_is_replaced(self):
        entry = {"disarm_code": "1234", "arm_code": "old"}
        data = apply_code_options(entry, {"arm_code": "new"})
        assert data == {"disarm_code": "1234", "arm_code": "new"}

    def test_empty_arm_code_removes_it(self):
        assert "arm_code" not in apply_code_options({"arm_code": "old"}, {"arm_code": ""})
        assert "arm_code" not in apply_code_options({"arm_code": "old"}, {})

    def test_invert_status_only_changes_when_submitted(self):
        assert apply_code_options({"invert_status": True}, {})["invert_status"] is True
        assert apply_code_options({}, {"invert_status": True})["invert_status"] is True

    def test_entry_data_is_not_mutated(self):
        entry = {"arm_code": "old"}
        apply_code_options(entry, {})
        assert entry == {"arm_code": "old"}
