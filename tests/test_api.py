"""
API integration tests using FastAPI TestClient.
Auth is disabled (figtion defaults enabled=False) so no login needed.
"""
import pytest
import app.auth as auth_mod


@pytest.fixture(autouse=True)
def disable_auth(monkeypatch):
    monkeypatch.setattr(auth_mod, "cfg", {
        "enabled": False,
        "username": "admin",
        "password": "changeme",
        "secret_key": "a" * 64,
    })


class TestProductEndpoint:
    def test_get_product_returns_200(self, client):
        r = client.get("/api/product")
        assert r.status_code == 200

    def test_get_product_has_features(self, client):
        data = client.get("/api/product").json()
        wbs_areas = data["wbs_areas"]
        assert len(wbs_areas) > 0
        all_features = [f for area in wbs_areas for sa in area["sub_areas"] for f in sa["features"]]
        assert len(all_features) > 0

    def test_get_product_title(self, client):
        data = client.get("/api/product").json()
        assert "Test Product" in data["title"]


class TestAboutEndpoint:
    def test_get_about_returns_200(self, client):
        r = client.get("/api/about")
        assert r.status_code == 200

    def test_get_about_has_changelog(self, client):
        data = client.get("/api/about").json()
        assert len(data["changelog"]) > 0

    def test_get_about_has_roadmap(self, client):
        data = client.get("/api/about").json()
        section_names = [s["name"] for s in data["roadmap"]]
        assert "Backlog" in section_names

    def test_get_about_has_initiatives(self, client):
        data = client.get("/api/about").json()
        assert len(data["initiatives"]) > 0
        assert data["initiatives"][0]["name"] == "Reporting Push"
        assert data["initiatives"][0]["kind"] == "minor"


class TestRoadmapFeatures:
    def test_put_initiatives(self, client):
        r = client.put("/api/roadmap/features", json={
            "initiatives": [
                {"name": "New Push", "kind": "major", "wbs": ["1.2.2"]},
            ],
            "freeform_backlog": ["Idea from board"],
        })
        assert r.status_code == 200
        data = client.get("/api/about").json()
        names = [i["name"] for i in data["initiatives"]]
        assert "New Push" in names
        assert "Reporting Push" not in names
        section_names = [s["name"] for s in data["roadmap"]]
        assert "Backlog" in section_names
        backlog = next(s for s in data["roadmap"] if s["name"] == "Backlog")
        assert "Idea from board" in backlog["items"]

    def test_initiative_membership_does_not_change_feature_status(self, client):
        client.put("/api/roadmap/features", json={
            "initiatives": [{"name": "New Push", "kind": "minor", "wbs": ["1.1.3"]}],
            "freeform_backlog": [],
        })
        data = client.get("/api/product").json()
        all_features = [f for area in data["wbs_areas"] for sa in area["sub_areas"] for f in sa["features"]]
        f = next(x for x in all_features if x["wbs"] == "1.1.3")
        assert f["status"] == "Gap"

    def test_roadmap_page_exposes_completed_wbs_for_saved_features(self, client):
        # 1.1.1 is Live, 1.2.3 is Idea - the card only renders the not-yet-done
        # feature, but the Live one must still round-trip via data-completed-wbs
        # so a later save doesn't drop it from the initiative's membership.
        client.put("/api/roadmap/features", json={
            "initiatives": [{"name": "New Push", "kind": "minor", "wbs": ["1.1.1", "1.2.3"]}],
            "freeform_backlog": [],
        })
        html = client.get("/roadmap").text
        assert 'data-completed-wbs="1.1.1"' in html
        # 1.1.1 (Live) shows once, under Next Release - never as a feature
        # card inside the initiative's own list.
        assert html.count('data-wbs="1.1.1"') == 1


class TestPatchFeature:
    def test_patch_status(self, client):
        r = client.patch("/api/features/1.1.2", json={"status": "In-Progress"})
        assert r.status_code == 200
        data = client.get("/api/product").json()
        all_features = [
            f for area in data["wbs_areas"]
            for sa in area["sub_areas"]
            for f in sa["features"]
        ]
        f = next(x for x in all_features if x["wbs"] == "1.1.2")
        assert f["status"] == "In-Progress"

    def test_patch_scored_status_rejected(self, client):
        """Scored is derived, not settable - PATCHing it directly
        is a validation error, not a status transition."""
        r = client.patch("/api/features/1.1.2", json={"status": "Scored"})
        assert r.status_code == 422

    def test_patch_name(self, client):
        r = client.patch("/api/features/1.1.2", json={"name": "Sign Out"})
        assert r.status_code == 200

    def test_patch_notes(self, client):
        r = client.patch("/api/features/1.1.2", json={"notes": "Updated note"})
        assert r.status_code == 200

    def test_patch_score_sets_scored_stage(self, client):
        # Setting a Value score is enough to derive Scored - no status write,
        # and notes have no bearing on the stage.
        r = client.patch("/api/features/1.1.2", json={"value": 7, "effort": 3})
        assert r.status_code == 200
        data = client.get("/api/product").json()
        all_features = [
            f for area in data["wbs_areas"]
            for sa in area["sub_areas"]
            for f in sa["features"]
        ]
        f = next(x for x in all_features if x["wbs"] == "1.1.2")
        assert f["status"] == "Idea"
        assert f["stage"] == "Scored"

    def test_patch_score_value_only_defaults_effort_and_scores(self, client):
        # No effort provided - priority_score and stage should still work,
        # using a default effort of 5.
        r = client.patch("/api/features/1.1.2", json={"value": 8})
        assert r.status_code == 200
        data = client.get("/api/product").json()
        all_features = [
            f for area in data["wbs_areas"]
            for sa in area["sub_areas"]
            for f in sa["features"]
        ]
        f = next(x for x in all_features if x["wbs"] == "1.1.2")
        assert f["stage"] == "Scored"
        assert f["priority_score"] == pytest.approx(8 / 5)

    def test_patch_clear_score_reverts_to_idea_stage(self, client):
        client.patch("/api/features/1.1.2", json={"value": 7, "effort": 3})
        r = client.patch("/api/features/1.1.2", json={"value": None, "effort": None})
        assert r.status_code == 200
        data = client.get("/api/product").json()
        all_features = [
            f for area in data["wbs_areas"]
            for sa in area["sub_areas"]
            for f in sa["features"]
        ]
        f = next(x for x in all_features if x["wbs"] == "1.1.2")
        assert f["status"] == "Idea"
        assert f["stage"] == "Idea"  # notes alone don't keep it out of Ideas

    def test_patch_unknown_wbs_returns_404(self, client):
        r = client.patch("/api/features/9.9.9", json={"status": "Live"})
        assert r.status_code == 404

    def _get_feature(self, client, wbs):
        data = client.get("/api/product").json()
        all_features = [
            f for area in data["wbs_areas"]
            for sa in area["sub_areas"]
            for f in sa["features"]
        ]
        return next(x for x in all_features if x["wbs"] == wbs)

    def test_patch_status_to_live_clears_flag(self, client):
        # A gap flag means "needs attention" - once a feature ships, that
        # concern is resolved, so completing it should auto-clear the flag.
        client.patch("/api/features/1.1.2", json={"flagged": True})
        assert self._get_feature(client, "1.1.2")["flagged"] is True
        r = client.patch("/api/features/1.1.2", json={"status": "Live"})
        assert r.status_code == 200
        assert self._get_feature(client, "1.1.2")["flagged"] is False

    def test_patch_status_to_released_clears_flag(self, client):
        client.patch("/api/features/1.1.2", json={"flagged": True})
        r = client.patch("/api/features/1.1.2", json={"status": "Released"})
        assert r.status_code == 200
        assert self._get_feature(client, "1.1.2")["flagged"] is False

    def test_patch_status_to_in_progress_does_not_clear_flag(self, client):
        # Only Live/Released ("completed") auto-clear the flag - an
        # in-progress feature can still have an open concern.
        client.patch("/api/features/1.1.2", json={"flagged": True})
        r = client.patch("/api/features/1.1.2", json={"status": "In-Progress"})
        assert r.status_code == 200
        assert self._get_feature(client, "1.1.2")["flagged"] is True

    def test_patch_status_live_with_explicit_flag_respects_explicit_value(self, client):
        # If the same request explicitly sets flagged, that wins over the
        # auto-clear (e.g. re-flagging on the way to Released for a new concern).
        r = client.patch("/api/features/1.1.2", json={"status": "Live", "flagged": True})
        assert r.status_code == 200
        assert self._get_feature(client, "1.1.2")["flagged"] is True


class TestCreateFeature:
    def test_creates_feature(self, client):
        r = client.post("/api/features", json={
            "wbs_prefix": "1.1",
            "name": "MFA",
            "status": "Idea",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["name"] == "MFA"
        assert data["wbs"].startswith("1.1.")

    def test_creates_with_score(self, client):
        r = client.post("/api/features", json={
            "wbs_prefix": "1.2",
            "name": "Charts",
            "status": "Idea",
            "value": 8,
            "effort": 3,
            "notes": "A real description",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["wbs"].startswith("1.2.")
        assert data["stage"] == "Scored"

    def test_create_unknown_prefix_returns_error(self, client):
        r = client.post("/api/features", json={
            "wbs_prefix": "9.9",
            "name": "Ghost",
        })
        assert r.status_code in (400, 404)


class TestBugEndpoints:
    def test_get_bugs_returns_200(self, client):
        r = client.get("/api/bugs")
        assert r.status_code == 200

    def test_create_bug(self, client):
        r = client.post("/api/bugs", json={"title": "Test bug", "severity": "High"})
        assert r.status_code == 200
        data = r.json()
        assert data["title"] == "Test bug"
        assert data["id"] >= 1

    def test_update_bug_status(self, client):
        r = client.post("/api/bugs", json={"title": "Fix me"})
        bug_id = r.json()["id"]
        r2 = client.patch(f"/api/bugs/{bug_id}", json={"status": "Investigating"})
        assert r2.status_code == 200
        assert r2.json()["status"] == "Investigating"

    def test_close_bug(self, client):
        r = client.post("/api/bugs", json={"title": "Close me"})
        bug_id = r.json()["id"]
        r2 = client.post(f"/api/bugs/{bug_id}/close", json={"resolved_in": "0.2.0"})
        assert r2.status_code == 200
        bugs = client.get("/api/bugs").json()
        # Closing removes the bug from the active board; it lives only in the
        # Closed table afterwards.
        active_ids = [b["id"] for b in bugs["active"]]
        closed_ids = [b["id"] for b in bugs["closed"]]
        assert bug_id not in active_ids
        assert bug_id in closed_ids

    def test_update_nonexistent_bug(self, client):
        r = client.patch("/api/bugs/9999", json={"title": "Ghost"})
        assert r.status_code == 404


class TestPageRoutes:
    def test_dashboard(self, client):
        r = client.get("/dashboard")
        assert r.status_code == 200
        assert b"Test Product" in r.content

    def test_features_page(self, client):
        r = client.get("/features")
        assert r.status_code == 200

    def test_roadmap_page(self, client):
        r = client.get("/roadmap")
        assert r.status_code == 200

    def test_registry_page_redirects_to_dashboard(self, client):
        # Registry page was removed - its content folded into the Feature
        # Registry section at the bottom of the Summary/Dashboard page.
        r = client.get("/registry", follow_redirects=False)
        assert r.status_code in (302, 307)
        assert r.headers["location"].endswith("/dashboard")

    def test_about_page(self, client):
        r = client.get("/about")
        assert r.status_code == 200

    def test_bugs_page(self, client):
        r = client.get("/bugs")
        assert r.status_code == 200

    def test_root_redirects_to_dashboard(self, client):
        r = client.get("/", follow_redirects=False)
        assert r.status_code in (301, 302, 307, 308)
        assert "/dashboard" in r.headers["location"]


class TestAuthRoutes:
    def test_login_page_renders(self, client):
        r = client.get("/login")
        assert r.status_code == 200
        assert b"Sign in" in r.content or b"sign in" in r.content.lower()

    def test_login_with_valid_credentials(self, client, monkeypatch):
        monkeypatch.setattr(auth_mod, "cfg", {
            "enabled": True,
            "username": "admin",
            "password": "secret",
            "secret_key": "a" * 64,
        })
        r = client.post("/login", data={"username": "admin", "password": "secret", "next": "/dashboard"},
                        follow_redirects=False)
        assert r.status_code == 303
        assert auth_mod.COOKIE_NAME in r.cookies

    def test_login_with_bad_credentials(self, client, monkeypatch):
        monkeypatch.setattr(auth_mod, "cfg", {
            "enabled": True,
            "username": "admin",
            "password": "secret",
            "secret_key": "a" * 64,
        })
        r = client.post("/login", data={"username": "admin", "password": "wrong", "next": "/dashboard"})
        assert r.status_code == 401

    def test_logout_clears_cookie(self, client, monkeypatch):
        monkeypatch.setattr(auth_mod, "cfg", {
            "enabled": True,
            "username": "admin",
            "password": "secret",
            "secret_key": "a" * 64,
        })
        client.post("/login", data={"username": "admin", "password": "secret", "next": "/dashboard"})
        r = client.get("/logout", follow_redirects=False)
        assert r.status_code == 303


class TestProjectWithoutOptionalFiles:
    """A project may have only PRODUCT.MD and BUGS.MD (Funnel, the hub); its pages must still load."""

    def test_dashboard_without_about(self, client, tmp_project):
        (tmp_project / "ABOUT.MD").unlink()
        assert client.get("/dashboard").status_code == 200

    def test_roadmap_without_about(self, client, tmp_project):
        (tmp_project / "ABOUT.MD").unlink()
        assert client.get("/roadmap").status_code == 200

    def test_readme_in_lowercase_filename(self, client, tmp_project):
        (tmp_project / "README.md").write_text("# Lowercase readme marker", encoding="utf-8")
        r = client.get("/readme")
        assert r.status_code == 200 and "Lowercase readme marker" in r.text


def test_inline_markdown_escapes_html_and_renders_bold():
    from app.template_env import _inline_markdown
    out = str(_inline_markdown("reads **Accounts** and <script>x</script> via `api`"))
    assert "<strong>Accounts</strong>" in out and "<code>api</code>" in out
    assert "<script>" not in out and "&lt;script&gt;" in out


class TestDeclineAndReinstate:
    def _row(self, client, wbs):
        data = client.get("/api/product").json()
        return next(f for a in data["wbs_areas"] for sa in a["sub_areas"] for f in sa["features"] if f["wbs"] == wbs)

    def test_decline_then_reinstate_round_trip(self, client):
        client.patch("/api/features/1.1.2", json={"value": 8, "effort": 5})
        r = client.post("/api/features/1.1.2/decline", json={"reason": "Covered by 1.1.1."})
        assert r.status_code == 200
        row = self._row(client, "1.1.2")
        assert row["status"] == "Declined" and row["value"] is None and row["effort"] is None
        assert row["notes"].startswith("Declined (") and "Covered by 1.1.1." in row["notes"]
        r = client.post("/api/features/1.1.2/reinstate")
        assert r.status_code == 200
        row = self._row(client, "1.1.2")
        assert row["status"] == "Idea" and row["value"] is None
        assert row["notes"].startswith("Reinstated (") and "Covered by 1.1.1." in row["notes"]

    def test_decline_needs_a_reason_and_an_existing_feature(self, client):
        assert client.post("/api/features/1.1.2/decline", json={"reason": "  "}).status_code == 400
        assert client.post("/api/features/1.1.2/decline", json={"reason": "a | b"}).status_code == 400
        assert client.post("/api/features/9.9.9/decline", json={"reason": "x"}).status_code == 404

    def test_decline_twice_and_reinstate_of_a_live_feature_are_refused(self, client):
        assert client.post("/api/features/1.1.2/decline", json={"reason": "x"}).status_code == 200
        assert client.post("/api/features/1.1.2/decline", json={"reason": "y"}).status_code == 400
        assert client.post("/api/features/1.1.2/reinstate").status_code == 200
        assert client.post("/api/features/1.1.2/reinstate").status_code == 400

    def test_a_decline_that_completes_an_initiative_records_its_release(self, client, tmp_project):
        (tmp_project / "ABOUT.MD").write_text(
            "# Changelog\n\n## 0.1.0 (2026-11-01)\n\n**1.1 Auth**\n\n- Setup\n\n# Roadmap\n\n## Initiatives\n\n"
            "### Sign-In (Minor)\n- 1.1.1\n- 1.1.2\n", encoding="utf-8")
        r = client.post("/api/features/1.1.2/decline", json={"reason": "Covered by 1.1.1"})
        assert r.status_code == 422 and "headline" in r.json()["detail"]
        assert self._row(client, "1.1.2")["status"] != "Declined"           # nothing was written
        r = client.post("/api/features/1.1.2/decline", json={"reason": "Covered by 1.1.1", "headline": "Signing in is done."})
        assert r.status_code == 200
        about = (tmp_project / "ABOUT.MD").read_text(encoding="utf-8")
        assert "Signing in is done." in about and "<!-- completes: Sign-In -->" in about

    def test_delete_route_is_retired(self, client):
        assert client.delete("/api/features/1.1.2").status_code in (404, 405)
        assert self._row(client, "1.1.2")["wbs"] == "1.1.2"


class TestDeclinedRendering:
    def test_features_page_shows_a_declined_row_as_a_badge_without_a_status_select(self, client):
        client.post("/api/features/1.1.2/decline", json={"reason": "Covered by 1.1.1"})
        panel = client.get("/features").text
        assert "Reinstate Feature" in panel and "Decline Feature" in panel and "Delete Feature" not in panel
        html = client.get("/dashboard").text
        row = html[html.index('data-wbs="1.1.2"'):]
        row = row[:row.index("</tr>")]
        assert 'data-stage="Declined"' in row and "status-select" not in row
