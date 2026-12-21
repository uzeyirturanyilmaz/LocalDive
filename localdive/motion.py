"""How long the visible cursor takes to reach a point. The agent and the UI share it, so a click lands on arrival."""


def travel_s(distance: float, certain: bool) -> float:
    """distance in physical pixels; a certain target is approached faster than one that is only being looked at."""
    if distance < 1:
        return 0.0
    if certain:
        return min(0.72, 0.30 + distance / 3600)
    return min(1.15, 0.55 + distance / 1900)


def min_jerk(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t ** 3 * (10 + t * (6 * t - 15))
