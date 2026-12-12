"""Forms said the way people say them, round 4: an address said whole into Street / City / State / ZIP, "same as
above", the user's word for a field that isn't its label (surname, organization, mobile, date of birth, note),
letters spelled one by one in an email, "a dozen"."""

import pytest

from voxos.executors.forms import match_fields, said_as_labels


@pytest.mark.parametrize("said, labels, want", [
    ("name Tess Ray, address 12 Elm Street, Chicago, IL 60614, then save it",
     ["Full name", "Street", "City", "State", "ZIP"],
     {"Full name": "Tess Ray", "Street": "12 Elm Street", "City": "Chicago", "State": "IL", "ZIP": "60614"}),
    ("with Ned Hu, 400 Pine Avenue, Seattle Washington 98101",
     ["Name", "Address line 1", "City", "State", "Postal code"],
     {"Name": "Ned Hu", "Address line 1": "400 Pine Avenue", "City": "Seattle", "State": "Washington",
      "Postal code": "98101"}),
    ("put shipping address 5 Oak Lane and billing address same as above",
     ["Shipping address", "Billing address"], {"Shipping address": "5 Oak Lane", "Billing address": "5 Oak Lane"}),
    ("name Bo Kim, email bo@kim.io, confirm email the same", ["Name", "Email", "Confirm email"],
     {"Name": "Bo Kim", "Email": "bo@kim.io", "Confirm email": "bo@kim.io"}),
    ("first name Ada, surname Lowe, email ada@lowe.dev", ["First name", "Last name", "Email"],
     {"First name": "Ada", "Last name": "Lowe", "Email": "ada@lowe.dev"}),
    ("name Ola Berg, email ola@berg.se, organization Fjord AB", ["Name", "Email", "Company"],
     {"Name": "Ola Berg", "Email": "ola@berg.se", "Company": "Fjord AB"}),
    ("my name is Dee Ross and my mobile is 415 555 0199", ["Name", "Telephone"],
     {"Name": "Dee Ross", "Telephone": "415 555 0199"}),
    ("name Ray Cho, date of birth march 3 1990, phone 312 555 0101", ["Name", "Birthday", "Phone"],
     {"Name": "Ray Cho", "Birthday": "march 3 1990", "Phone": "312 555 0101"}),
    ("name Zed Ash, email z e d at ash dot io", ["Name", "Email"], {"Name": "Zed Ash", "Email": "zed@ash.io"}),
    ("a dozen tickets for Gus Ray, gus@ray.io", ["Name", "Email", "Quantity"],
     {"Name": "Gus Ray", "Email": "gus@ray.io", "Quantity": "12"}),
])
def test_said_the_way_people_say_it(said, labels, want):
    assert match_fields(said, labels, ["Save"]) == want


def test_the_word_stays_when_the_label_is_said_or_two_fields_fit():
    assert said_as_labels("surname Lowe and last name Lowe", ["Last name"]) == "surname Lowe and last name Lowe"
    assert said_as_labels("organization Acme", ["Company", "Company size"]) == "organization Acme"


def test_same_as_above_with_nothing_above_is_left_empty():
    assert "Billing address" not in match_fields("billing address same as above", ["Billing address", "Name"])


@pytest.mark.parametrize("said, labels, want", [
    ("email jo@x.io, username same as my email", ["Email", "Username"], {"Email": "jo@x.io", "Username": "jo@x.io"}),
    ("name Jo Ma, display name the same as my name", ["Name", "Display name"], {"Name": "Jo Ma", "Display name": "Jo Ma"}),
    ("first name Al, last name Roy, nickname Ali", ["First name", "Last name", "Preferred name"],
     {"First name": "Al", "Last name": "Roy", "Preferred name": "Ali"}),
    ("organisation Acme and job title engineer", ["Company name", "Role"], {"Company name": "Acme", "Role": "engineer"}),
])
def test_a_copy_of_another_field_and_more_words_for_labels(said, labels, want):
    assert match_fields(said, labels) == want
