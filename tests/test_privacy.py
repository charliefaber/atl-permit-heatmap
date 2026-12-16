from pipeline.privacy import public_location, scrub_description


def test_strips_contact_details_and_known_names():
    t = scrub_description("Call Bob Smith at 404-555-1212 or bob@x.com. New deck for Smith", ["Bob Smith"])
    assert "555" not in t and "@" not in t and "Smith" not in t and "Bob" not in t
    assert "New deck" in t


def test_named_projects_and_lead_names():
    assert scrub_description("BRYANT HOUSE (V-21-116) (RES) RENOVATION").startswith("HOUSE (V-21-116)")
    assert scrub_description("IOANNIDES- ADDITION (RES) Interior renovation").startswith("ADDITION (RES)")
    assert scrub_description("NEW - single family residence").startswith("NEW - single family")
    assert scrub_description("Demo - house") == "Demo - house"


def test_residential_house_numbers_floored_units_kept():
    t = scrub_description("Renovate 2713 Doorbell Ln, add 650 square feet and 2 stories")
    assert "2700 Doorbell" in t and "650 square feet" in t and "2713" not in t
    assert "2713 Peachtree" in scrub_description("Office at 2713 Peachtree", residential=False)


def test_trimmed_to_120():
    t = scrub_description("word " * 100)
    assert len(t) <= 120 and t.endswith("…")
    assert scrub_description(None) is None and scrub_description("   ") is None


def test_public_location():
    res = {"occupancy_class": "residential", "address_norm": "742 BROOKLINE ST SW, ATLANTA", "block_label": "700 block Brookline St SW"}
    com = {**res, "occupancy_class": "commercial"}
    assert public_location(res) == "700 block Brookline St SW"
    assert public_location(com) == "742 Brookline St Sw"
    assert public_location({**res, "is_public_owner": True}) == "742 Brookline St Sw"


def test_honorific_names():
    assert scrub_description("RESIDENCE OF DR. & MRS. JAMES F JONES - REPAIRS") == "REPAIRS"
    assert scrub_description("MR HILL RETAINING WALL") == "RETAINING WALL"
    assert scrub_description("Mr. Blackwells' House") == "House"
    assert scrub_description("INSTALL MS WALL UNITS") == "INSTALL MS WALL UNITS"
