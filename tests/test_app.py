import os
import re
import tempfile
import unittest

os.environ.setdefault("BLOODLINE_SECRET_KEY", "test-only-not-for-reuse")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import backend


class BloodlineSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_file = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        cls.db_file.close()
        backend.backend.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{cls.db_file.name}",
            WTF_CSRF_ENABLED=False,
        )

    def setUp(self):
        with backend.backend.app_context():
            backend.db.drop_all()
            backend.db.create_all()
        self.client = backend.backend.test_client()

    @classmethod
    def tearDownClass(cls):
        with backend.backend.app_context():
            backend.db.session.remove()
            backend.db.drop_all()
        os.unlink(cls.db_file.name)

    def token(self, path):
        html = self.client.get(path).get_data(as_text=True)
        match = re.search(r'name="_csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match, f"No CSRF field on {path}")
        return match.group(1)

    def ensure_admin(self):
        with backend.backend.app_context():
            if not backend.Admin.query.first():
                admin = backend.Admin(
                    admin_id="ADM-TEST",
                    name="Test Admin",
                    username="testadmin",
                    email=None,
                    password=backend.generate_password_hash("long-test-password-123"),
                    phone_no="9000000000",
                    manages="Operations",
                    handles="Test",
                )
                backend.db.session.add(admin)
                backend.db.session.commit()

    def login_admin(self):
        self.ensure_admin()
        token = self.token("/login")
        response = self.client.post(
            "/login",
            data={
                "_csrf_token": token,
                "username": "testadmin",
                "password": "long-test-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)

    def create_donor_record(self, donor_id="DNR-TEST", phone="9000000099", blood_group="O+"):
        self.ensure_admin()
        with backend.backend.app_context():
            donor = backend.db.session.get(backend.Donor, donor_id)
            if not donor:
                first_admin = backend.Admin.query.first()
                assert first_admin is not None
                donor = backend.Donor(
                    donor_id=donor_id,
                    name="Test Donor",
                    email=None,
                    age=25,
                    gender="other",
                    blood_group=blood_group,
                    phone_no=phone,
                    city="Test City",
                    availability="available",
                    password=backend.generate_password_hash("long-donor-password-123"),
                    admin_id=first_admin.admin_id,
                )
                backend.db.session.add(donor)
                backend.db.session.commit()

    def login_donor(self, phone="9000000099"):
        self.create_donor_record(phone=phone)
        token = self.token("/login")
        response = self.client.post(
            "/login",
            data={
                "_csrf_token": token,
                "username": phone,
                "password": "long-donor-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_first_run_setup_creates_first_admin_and_closes(self):
        token = self.token("/setup")
        response = self.client.post(
            "/setup",
            data={
                "_csrf_token": token,
                "name": "First Admin",
                "username": "firstadmin",
                "phone": "9000000001",
                "password": "long-first-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/setup").status_code, 302)

    def test_root_and_login_redirect_to_setup_when_no_admin_exists(self):
        root_res = self.client.get("/")
        self.assertEqual(root_res.status_code, 302)
        self.assertIn("/setup", root_res.location or "")
        login_res = self.client.get("/login")
        self.assertEqual(login_res.status_code, 302)
        self.assertIn("/setup", login_res.location or "")

    def test_csrf_rejects_missing_token(self):
        self.login_admin()
        self.assertEqual(self.client.post("/request").status_code, 400)

    def test_administrator_pages_render(self):
        self.login_admin()
        for path in [
            "/",
            "/admin",
            "/admin/list",
            "/donor",
            "/donor/list",
            "/request",
            "/request/list",
            "/donation",
            "/donation/list",
            "/profile",
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_donors_cannot_open_administrator_data_views(self):
        self.login_donor()
        for path in [
            "/admin",
            "/admin/list",
            "/donor",
            "/donor/list",
            "/request",
            "/request/list",
            "/donation",
            "/donation/list",
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 302)

    def test_donor_registration_blocks_admin_role_and_duplicate_phone(self):
        self.ensure_admin()
        token = self.token("/register")

        # Cannot self-register as admin
        res_admin = self.client.post(
            "/register",
            data={
                "_csrf_token": token,
                "role": "admin",
                "name": "Attacker",
                "phone": "9111111111",
                "password": "long-password-1234",
                "age": "24",
                "gender": "other",
                "bloodGroup": "O+",
                "city": "Pune",
            },
        )
        self.assertEqual(res_admin.status_code, 302)
        with backend.backend.app_context():
            self.assertEqual(backend.Admin.query.count(), 1)

        # Valid donor registration
        res_ok = self.client.post(
            "/register",
            data={
                "_csrf_token": token,
                "name": "New Donor",
                "phone": "9111111112",
                "email": "donor@example.com",
                "password": "long-password-1234",
                "age": "24",
                "gender": "female",
                "bloodGroup": "A+",
                "city": "Pune",
            },
        )
        self.assertEqual(res_ok.status_code, 302)

        # Logout and try duplicate phone
        logout_token = self.token("/profile")
        self.client.post("/logout", data={"_csrf_token": logout_token})
        token2 = self.token("/register")
        res_dup = self.client.post(
            "/register",
            data={
                "_csrf_token": token2,
                "name": "Duplicate Donor",
                "phone": "9111111112",
                "password": "long-password-1234",
                "age": "not-a-number",
                "gender": "male",
                "bloodGroup": "A+",
                "city": "Pune",
            },
        )
        self.assertEqual(res_dup.status_code, 200)
        self.assertIn("already exists", res_dup.get_data(as_text=True))

    def test_profile_enforces_password_length_and_donor_updates(self):
        self.login_donor()
        token = self.token("/profile")
        # Short password must be rejected cleanly
        res_short = self.client.post(
            "/profile",
            data={
                "_csrf_token": token,
                "name": "Test Donor",
                "phone": "9000000099",
                "email": "",
                "bloodGroup": "O+",
                "availability": "unavailable",
                "age": "26",
                "city": "Mumbai",
                "gender": "other",
                "password": "short",
            },
        )
        self.assertEqual(res_short.status_code, 200)
        self.assertIn("at least 12 characters", res_short.get_data(as_text=True))

        # Valid update
        res_ok = self.client.post(
            "/profile",
            data={
                "_csrf_token": token,
                "name": "Updated Donor",
                "phone": "9000000088",
                "email": "updated@example.com",
                "bloodGroup": "B+",
                "availability": "unavailable",
                "age": "27",
                "city": "Mumbai",
                "gender": "male",
                "password": "",
            },
        )
        self.assertEqual(res_ok.status_code, 302)
        with backend.backend.app_context():
            donor = backend.db.session.get(backend.Donor, "DNR-TEST")
            assert donor is not None
            self.assertEqual(donor.name, "Updated Donor")
            self.assertEqual(donor.phone_no, "9000000088")
            self.assertEqual(donor.availability, "unavailable")

    def test_next_redirect_works_for_local_path_and_blocks_external(self):
        self.ensure_admin()
        res_protected = self.client.get("/request/list")
        self.assertEqual(res_protected.status_code, 302)
        self.assertIn("next=/request/list", res_protected.location or "")

        token = self.token("/login")
        res_login = self.client.post(
            "/login?next=/request/list",
            data={
                "_csrf_token": token,
                "username": "testadmin",
                "password": "long-test-password-123",
            },
        )
        self.assertEqual(res_login.status_code, 302)
        self.assertTrue((res_login.location or "").endswith("/request/list"))

        # External next URL must be ignored
        logout_token = self.token("/profile")
        self.client.post("/logout", data={"_csrf_token": logout_token})
        token2 = self.token("/login")
        res_ext = self.client.post(
            "/login?next=https://evil.example/phish",
            data={
                "_csrf_token": token2,
                "username": "testadmin",
                "password": "long-test-password-123",
            },
        )
        self.assertEqual(res_ext.status_code, 302)
        self.assertNotIn("evil.example", res_ext.location or "")

    def test_donor_and_request_crud_and_validation(self):
        self.login_admin()

        # Create donor with invalid age should return 200 with error, not 500
        d_token = self.token("/donor")
        res_bad_donor = self.client.post(
            "/donor",
            data={
                "_csrf_token": d_token,
                "donorId": "DNR-BAD",
                "name": "Bad Age",
                "age": "abc",
                "gender": "male",
                "bloodGroup": "O+",
                "phone": "9222222222",
                "city": "Pune",
                "availability": "available",
                "password": "valid-long-password-123",
            },
        )
        self.assertEqual(res_bad_donor.status_code, 200)
        self.assertIn("Age must be a whole number", res_bad_donor.get_data(as_text=True))

        # Create valid donor
        res_good_donor = self.client.post(
            "/donor",
            data={
                "_csrf_token": d_token,
                "donorId": "DNR-GOOD",
                "name": "Good Donor",
                "email": "good@example.com",
                "age": "30",
                "gender": "female",
                "bloodGroup": "A-",
                "phone": "9222222223",
                "city": "Pune",
                "availability": "available",
                "password": "valid-long-password-123",
            },
        )
        self.assertEqual(res_good_donor.status_code, 302)

        # Edit donor
        edit_token = self.token("/donor/edit/DNR-GOOD")
        res_edit_donor = self.client.post(
            "/donor/edit/DNR-GOOD",
            data={
                "_csrf_token": edit_token,
                "name": "Good Donor Edited",
                "email": "good@example.com",
                "age": "31",
                "gender": "female",
                "bloodGroup": "A-",
                "phone": "9222222223",
                "city": "Nashik",
                "availability": "unavailable",
                "lastDonation": "",
                "password": "",
            },
        )
        self.assertEqual(res_edit_donor.status_code, 302)
        with backend.backend.app_context():
            d = backend.db.session.get(backend.Donor, "DNR-GOOD")
            assert d is not None
            self.assertEqual(d.city, "Nashik")
            self.assertEqual(d.availability, "unavailable")

        # Create request, edit request, update status
        r_token = self.token("/request")
        res_req = self.client.post(
            "/request",
            data={
                "_csrf_token": r_token,
                "requestId": "REQ-CRUD",
                "patientName": "Patient One",
                "bloodGroup": "A-",
                "units": "2",
                "hospitalName": "City Hospital",
                "city": "Pune",
                "contactNo": "9333333333",
                "requestDate": backend.date.today().isoformat(),
                "urgency": "high",
            },
        )
        self.assertEqual(res_req.status_code, 302)

        status_token = self.token("/request/list")
        res_status = self.client.post(
            "/request/status/REQ-CRUD/in-progress",
            data={"_csrf_token": status_token},
        )
        self.assertEqual(res_status.status_code, 302)
        with backend.backend.app_context():
            req_crud = backend.db.session.get(backend.BloodRequest, "REQ-CRUD")
            assert req_crud is not None
            self.assertEqual(req_crud.status, "in-progress")

    def test_donation_does_not_automatically_fulfill_request(self):
        self.login_admin()
        with backend.backend.app_context():
            admin = backend.Admin.query.first()
            assert admin is not None
            donor = backend.Donor.query.filter_by(donor_id="DNR-UNIT").first()
            if not donor:
                donor = backend.Donor(
                    donor_id="DNR-UNIT",
                    name="Unit Donor",
                    email=None,
                    age=25,
                    gender="other",
                    blood_group="O+",
                    phone_no="9000000011",
                    city="Test City",
                    availability="available",
                    password=backend.generate_password_hash("long-donor-password-456"),
                    admin_id=admin.admin_id,
                )
                backend.db.session.add(donor)
            req = backend.BloodRequest.query.filter_by(request_id="REQ-UNIT").first()
            if not req:
                req = backend.BloodRequest(
                    request_id="REQ-UNIT",
                    patient_name="Test Patient",
                    blood_group="O+",
                    units_required=4,
                    hospital_name="Test Hospital",
                    city="Test City",
                    contact_no="9000000012",
                    request_date=backend.date.today(),
                    urgency="normal",
                    status="pending",
                    admin_id=admin.admin_id,
                )
                backend.db.session.add(req)
            backend.db.session.commit()

        token = self.token("/donation")
        # Mismatched blood group is rejected
        res_mismatch = self.client.post(
            "/donation",
            data={
                "_csrf_token": token,
                "donorId": "DNR-UNIT",
                "requestId": "REQ-UNIT",
                "donationId": "DON-MISMATCH",
                "donationDate": backend.date.today().isoformat(),
                "bloodGroup": "AB-",
                "units": "1",
                "location": "Test Center",
                "notes": "",
            },
        )
        self.assertEqual(res_mismatch.status_code, 200)
        self.assertIn("must match", res_mismatch.get_data(as_text=True))

        # Valid donation
        response = self.client.post(
            "/donation",
            data={
                "_csrf_token": token,
                "donorId": "DNR-UNIT",
                "requestId": "REQ-UNIT",
                "donationId": "DON-UNIT",
                "donationDate": backend.date.today().isoformat(),
                "bloodGroup": "O+",
                "units": "1",
                "location": "Test Center",
                "notes": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        with backend.backend.app_context():
            req_unit = backend.db.session.get(backend.BloodRequest, "REQ-UNIT")
            donor_unit = backend.db.session.get(backend.Donor, "DNR-UNIT")
            assert req_unit is not None and donor_unit is not None
            self.assertEqual(req_unit.status, "pending")
            self.assertEqual(donor_unit.last_donation_date, backend.date.today())

        # Linked donor & request cannot be deleted while donation exists
        del_token = self.token("/donor/list")
        self.client.post("/donor/delete/DNR-UNIT", data={"_csrf_token": del_token})
        self.client.post("/request/delete/REQ-UNIT", data={"_csrf_token": del_token})
        with backend.backend.app_context():
            self.assertIsNotNone(backend.db.session.get(backend.Donor, "DNR-UNIT"))
            self.assertIsNotNone(backend.db.session.get(backend.BloodRequest, "REQ-UNIT"))

        # Deleting donation recalculates donor.last_donation_date
        self.client.post("/donation/delete/DON-UNIT", data={"_csrf_token": del_token})
        with backend.backend.app_context():
            donor_after = backend.db.session.get(backend.Donor, "DNR-UNIT")
            assert donor_after is not None
            self.assertIsNone(donor_after.last_donation_date)

    def test_404_renders_cleanly(self):
        res = self.client.get("/does-not-exist")
        self.assertEqual(res.status_code, 404)
        self.assertIn("Page Not Found", res.get_data(as_text=True))

    def test_login_page_never_exposes_demo_credentials(self):
        self.ensure_admin()
        prev = os.environ.get("BLOODLINE_DEMO_DATA")
        os.environ["BLOODLINE_DEMO_DATA"] = "1"
        try:
            html = self.client.get("/login").get_data(as_text=True)
            self.assertNotIn("admin123", html)
            self.assertNotIn("donor123", html)
            self.assertNotIn("Demo Mode Credentials", html)
        finally:
            if prev is None:
                os.environ.pop("BLOODLINE_DEMO_DATA", None)
            else:
                os.environ["BLOODLINE_DEMO_DATA"] = prev


if __name__ == "__main__":
    unittest.main()
