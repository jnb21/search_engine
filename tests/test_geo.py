import pytest

from hotel_agent.geo import AREA_RADIUS_KM, distance_km

OLD_MONTREAL = (45.507, -73.554)


def test_same_point_is_zero():
    assert distance_km(*OLD_MONTREAL, *OLD_MONTREAL) == 0


def test_known_distance_montreal_to_toronto():
    # City centers about 504 km apart.
    assert distance_km(45.5017, -73.5673, 43.6532, -79.3832) == pytest.approx(504, abs=5)


def test_radius_separates_old_montreal_from_downtown():
    william_gray = (45.50729, -73.553391)  # Old Montreal
    bonaventure = (45.499527, -73.566068)  # Downtown

    assert distance_km(*OLD_MONTREAL, *william_gray) < AREA_RADIUS_KM
    assert distance_km(*OLD_MONTREAL, *bonaventure) > AREA_RADIUS_KM
