"""A generated test that asserts VALUES is brittle by construction: an id, a timestamp and a token
differ on every run. The shape is what survives, and the shape is what is worth asserting."""
from glyph.observe.shape import shape_of


def test_two_responses_differing_only_in_values_have_the_same_shape():
    a = '{"id": 4711, "name": "Danske Spil", "active": true}'
    b = '{"id": 9930, "name": "Coloplast", "active": false}'
    assert shape_of(a) == shape_of(b)


def test_a_missing_field_changes_the_shape():
    """The whole point: a field that disappears is exactly the regression worth catching."""
    assert shape_of('{"id": 1, "name": "x"}') != shape_of('{"id": 1}')


def test_a_changed_type_changes_the_shape():
    assert shape_of('{"id": 1}') != shape_of('{"id": "1"}')


def test_a_list_is_described_by_its_element_shape_not_its_length():
    """A list of two and a list of two hundred are the same contract; asserting the length would
    fail every time the database has different data in it."""
    assert shape_of('[{"id": 1}]') == shape_of('[{"id": 2}, {"id": 3}]')


def test_an_empty_list_is_not_the_same_as_a_list_of_objects():
    """Deliberately distinct: an endpoint that starts returning nothing is a real change, and the
    honest answer is that we do not know the element shape rather than pretending it matches."""
    assert shape_of("[]") != shape_of('[{"id": 1}]')


def test_a_body_that_is_not_json_is_described_not_guessed_at():
    assert shape_of("<html><body>hi</body></html>") == "text"
    assert shape_of("") == "empty"


def test_the_order_the_fields_arrived_in_does_not_change_the_shape():
    """Two runs of the same endpoint can serialise the same object in a different order — a dict
    iteration order, a different worker, a different serialiser version. A descriptor that kept the
    arrival order would report a contract change every time that happened."""
    assert shape_of('{"id": 1, "name": "x"}') == shape_of('{"name": "y", "id": 2}')


def test_a_boolean_is_not_an_integer():
    """`isinstance(True, int)` is True in Python, so a type table written in the obvious order
    describes every flag as an int — and then a field that flips from `true` to `1` reads as no
    change at all."""
    assert shape_of('{"x": true}') != shape_of('{"x": 1}')


def test_a_list_whose_elements_differ_is_not_described_as_if_they_all_matched_the_first():
    """Taking element 0 as the contract is the cheap way to write this, and it hides exactly the
    case worth seeing: a list that started carrying a second kind of row."""
    assert shape_of('[{"id": 1}, {"name": "x"}]') != shape_of('[{"id": 1}, {"id": 2}]')


def test_a_pathological_body_produces_a_bounded_descriptor():
    """The descriptor is persisted and compared as a string, so a body nobody vetted must not be
    able to turn into an unbounded one."""
    deep = '{"a":' * 60 + "1" + "}" * 60
    wide = "{" + ",".join(f'"k{i}": {i}' for i in range(400)) + "}"
    assert len(shape_of(deep)) < 200
    assert len(shape_of(wide)) < 2000
