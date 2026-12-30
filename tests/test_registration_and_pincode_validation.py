"""
COSTUME STORE — Registration Hardening & Complete PIN Code Verification Suite
Tests for:
1. Multi-layered Name Validation (heuristics, keyboard mash, consonant clusters, vowel patterns)
2. Strict Email Validation (syntax, domain labels, TLD, vowelless domains, case-insensitivity)
3. Complete Indian Postal PIN Code Dataset (36 States/UTs, 782 Districts, 19,295 PINs, cascading resets)
"""
import os
import unittest
import json
from app import app, db, User
from india_locations import (
    INDIA_STATES_AND_DISTRICTS,
    DISTRICT_PINCODES,
    get_all_states,
    get_districts_for_state,
    get_pincodes_for_district,
    is_valid_state,
    is_valid_district,
    is_valid_pincode,
    validate_full_name,
    validate_email_address,
    normalize_full_name
)
from tests.test_isolation_helper import (
    setup_isolated_test_db,
    teardown_isolated_test_db,
    assert_not_production_db
)


class RegistrationAndPincodeValidationTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db)

    # ==========================================
    # 1. NAME VALIDATION TESTS
    # ==========================================

    def test_legitimate_multi_part_names(self):
        valid_names = [
            "Kamalakannan",
            "Kamal Kumar",
            "John Peter",
            "Dr. B. R. Ambedkar",
            "Priyadharshini Raman",
            "Venkat Ramanathan"
        ]
        for name in valid_names:
            ok, msg = validate_full_name(name)
            self.assertTrue(ok, f"Expected '{name}' to be valid, got: {msg}")

    def test_names_with_hyphens(self):
        hyphenated_names = [
            "Anne-Marie",
            "Mary-Jane",
            "Jean-Luc",
            "Sarah-Louise"
        ]
        for name in hyphenated_names:
            ok, msg = validate_full_name(name)
            self.assertTrue(ok, f"Expected '{name}' to be valid, got: {msg}")

    def test_names_with_apostrophes(self):
        apostrophe_names = [
            "O'Connor",
            "D'Souza",
            "O'Brien",
            "D'Angelo"
        ]
        for name in apostrophe_names:
            ok, msg = validate_full_name(name)
            self.assertTrue(ok, f"Expected '{name}' to be valid, got: {msg}")

    def test_numeric_characters_rejected(self):
        numeric_names = ["123456", "Kamal123", "User99", "777"]
        for name in numeric_names:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected '{name}' to be rejected")
            self.assertIn("English letters only", msg)

    def test_unsupported_symbols_and_emojis_rejected(self):
        invalid_symbols = ["@#$%^", "Kamal@Kumar", "John!", "User?", "Kamal 😃", "Priya ✨"]
        for name in invalid_symbols:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected '{name}' to be rejected")

    def test_keyboard_mash_strings_rejected(self):
        mash_names = [
            "asdfasdf",
            "qwertyuiop",
            "zxcvbnm",
            "fagcvcbgjfcgtgj",
            "fgcnvcbcgjfctgj",
            "dfghjkl",
            "poiuytrewq"
        ]
        for name in mash_names:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected keyboard mash '{name}' to be rejected")

    def test_excessive_repeated_characters_rejected(self):
        repeat_names = ["aaaaaaaa", "bbbbbbbb", "Jooohn", "Kaaamal"]
        for name in repeat_names:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected '{name}' with repeated chars to be rejected")
            self.assertIn("repeated characters", msg)

    def test_vowelless_strings_rejected(self):
        vowelless = ["bcdfgh", "zxcvb", "mnbvc", "fgcnvcbcgjfctgj"]
        for name in vowelless:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected vowelless '{name}' to be rejected")

    def test_whitespace_trimming_and_normalization(self):
        raw = "   Kamal     Kumar    "
        normalized = normalize_full_name(raw)
        self.assertEqual(normalized, "Kamal Kumar")
        ok, msg = validate_full_name(raw)
        self.assertTrue(ok, f"Expected '{raw}' to be accepted after normalization, got: {msg}")

    def test_too_short_or_empty_names(self):
        invalid_short = ["", "   ", "A"]
        for name in invalid_short:
            ok, msg = validate_full_name(name)
            self.assertFalse(ok, f"Expected '{name}' to be rejected")

    # ==========================================
    # 2. EMAIL VALIDATION TESTS
    # ==========================================

    def test_valid_customer_emails(self):
        valid_emails = [
            "kamal@gmail.com",
            "john.doe@example.com",
            "anne-marie@yahoo.com",
            "user123@outlook.com",
            "priya.raman@college.ac.in",
            "support@costumestore.co.in"
        ]
        for email in valid_emails:
            ok, msg = validate_email_address(email)
            self.assertTrue(ok, f"Expected '{email}' to be valid, got: {msg}")

    def test_missing_at_symbol_rejected(self):
        invalid = ["abc", "12345", "asdfasdf", "kamalgmail.com"]
        for email in invalid:
            ok, msg = validate_email_address(email)
            self.assertFalse(ok, f"Expected '{email}' to be rejected")

    def test_missing_local_or_domain_rejected(self):
        invalid = ["@gmail.com", "abc@", "test@", "@"]
        for email in invalid:
            ok, msg = validate_email_address(email)
            self.assertFalse(ok, f"Expected '{email}' to be rejected")

    def test_consecutive_dots_rejected(self):
        invalid = ["abc@gmail..com", "kamal..kumar@gmail.com", "user@sub..domain.com"]
        for email in invalid:
            ok, msg = validate_email_address(email)
            self.assertFalse(ok, f"Expected '{email}' with consecutive dots to be rejected")

    def test_single_letter_or_invalid_tld_rejected(self):
        invalid = ["abc@gmail.c", "user@site.12", "test@domain.c0m"]
        for email in invalid:
            ok, msg = validate_email_address(email)
            self.assertFalse(ok, f"Expected '{email}' to be rejected due to invalid TLD")

    def test_vowelless_domain_rejected(self):
        # image1 screenshot example: ghf@cdf.cv
        invalid = ["ghf@cdf.cv", "user@zxc.com", "test@bcdf.org"]
        for email in invalid:
            ok, msg = validate_email_address(email)
            self.assertFalse(ok, f"Expected '{email}' with vowelless domain to be rejected")

    def test_email_case_normalization_and_uniqueness(self):
        # Create a test customer
        existing = User(
            name="Existing Customer",
            email="existing.customer@example.com",
            address="123 MG Road, Bengaluru, Karnataka - 560001",
            phone="9876543210",
            password="Password@123",
            is_admin=False
        )
        db.session.add(existing)
        db.session.commit()

        # Attempt to register with uppercase variant
        resp = self.client.post('/register', data={
            'name': 'Duplicate Person',
            'email': 'EXISTING.CUSTOMER@EXAMPLE.COM',
            'phone': '9876543211',
            'street_address': 'Flat 101, Sunrise Heights, 4th Cross Road',
            'state': 'Karnataka',
            'city': 'Bengaluru Urban',
            'pincode': '560001',
            'password': 'Password@123',
            'confirm_password': 'Password@123'
        }, follow_redirects=True)

        html = resp.get_data(as_text=True)
        self.assertIn("already registered", html)

    def test_customer_registration_rejects_localhost(self):
        resp = self.client.post('/register', data={
            'name': 'Localhost Tester',
            'email': 'admin@localhost',
            'phone': '9876543212',
            'street_address': 'Flat 202, Moonlight Residency, 8th Main Road',
            'state': 'Karnataka',
            'city': 'Bengaluru Urban',
            'pincode': '560001',
            'password': 'Password@123',
            'confirm_password': 'Password@123'
        }, follow_redirects=True)

        html = resp.get_data(as_text=True)
        self.assertIn("reserved for local administrator provisioning", html)

    # ==========================================
    # 3. COMPLETE INDIAN PIN CODE DATASET TESTS
    # ==========================================

    def test_all_36_states_and_uts_coverage(self):
        states = get_all_states()
        self.assertEqual(len(states), 36, "Must cover all 28 States and 8 Union Territories (36 total)")

        # Verify key territories
        self.assertIn("Puducherry", states)
        self.assertIn("Delhi", states)
        self.assertIn("Ladakh", states)
        self.assertIn("Jammu and Kashmir", states)
        self.assertIn("Chandigarh", states)
        self.assertIn("Andaman and Nicobar Islands", states)
        self.assertIn("Dadra and Nagar Haveli and Daman and Diu", states)
        self.assertIn("Lakshadweep", states)

    def test_all_districts_have_pincodes(self):
        total_districts = 0
        missing = []
        for state, dist_list in INDIA_STATES_AND_DISTRICTS.items():
            for dist in dist_list:
                total_districts += 1
                pins = get_pincodes_for_district(state, dist)
                if not pins or len(pins) == 0:
                    missing.append(f"{state}|{dist}")

        self.assertEqual(total_districts, 782, "Total districts across all 36 States/UTs must be 782")
        self.assertEqual(len(missing), 0, f"Every district must have PIN codes. Missing: {missing}")

    def test_puducherry_complete_authentic_coverage(self):
        # Address image2 screenshot issue: Puducherry had only 3 mock PINs
        pud_pins = get_pincodes_for_district("Puducherry", "Puducherry")
        self.assertGreaterEqual(len(pud_pins), 20, "Puducherry district must have full authentic coverage (20+ PINs)")
        self.assertIn("605001", pud_pins)
        self.assertIn("605002", pud_pins)
        self.assertIn("605004", pud_pins)
        self.assertIn("605009", pud_pins)
        self.assertIn("605110", pud_pins)

        # Other Puducherry districts
        karaikal_pins = get_pincodes_for_district("Puducherry", "Karaikal")
        self.assertEqual(len(karaikal_pins), 8)
        self.assertIn("609601", karaikal_pins)

        mahe_pins = get_pincodes_for_district("Puducherry", "Mahe")
        self.assertIn("673310", mahe_pins)

        yanam_pins = get_pincodes_for_district("Puducherry", "Yanam")
        self.assertIn("533464", yanam_pins)

    def test_invalid_pincode_formats_rejected(self):
        invalid_pins = ["12345", "1234567", "012345", "abcdef", "12345A", ""]
        for pin in invalid_pins:
            self.assertFalse(is_valid_pincode(pin))

    def test_pincode_wrong_district_rejected(self):
        # 605001 is in Puducherry district, must be rejected for Karaikal
        self.assertFalse(is_valid_pincode("605001", "Puducherry", "Karaikal"))
        # 560001 is in Bengaluru Urban, must be rejected for Mysuru
        self.assertFalse(is_valid_pincode("560001", "Karnataka", "Mysuru (Mysore)"))

    def test_pincode_wrong_state_rejected(self):
        # 605001 is in Puducherry, must be rejected for Karnataka
        self.assertFalse(is_valid_pincode("605001", "Karnataka", "Bengaluru Urban"))
        # 110001 is in Delhi, must be rejected for Tamil Nadu
        self.assertFalse(is_valid_pincode("110001", "Tamil Nadu", "Chennai"))

    def test_no_duplicate_pincodes_per_district(self):
        for key, pins in DISTRICT_PINCODES.items():
            self.assertEqual(len(pins), len(set(pins)), f"District {key} contains duplicate PIN codes")

    def test_searchable_dropdown_filtering_logic(self):
        # Simulates client-side searchable filter: searching '6050' in Puducherry
        pud_pins = get_pincodes_for_district("Puducherry", "Puducherry")
        filtered = [p for p in pud_pins if "6050" in p]
        self.assertTrue(len(filtered) > 0)
        self.assertTrue(all(p.startswith("6050") for p in filtered))
        self.assertIn("605001", filtered)
        self.assertNotIn("605110", filtered)


if __name__ == '__main__':
    unittest.main()
