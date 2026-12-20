"""Select lessons and record the assignments for A/B comparison."""
import random

from .store import Lesson, Store


def choose(store: Store, app: str, site: str | None) -> list[Lesson]:
    lessons = store.lessons_for(app, site, limit=None)
    assignment = {lesson.id: lesson.status == "aktif" or random.random() < 0.5 for lesson in lessons}
    store.record_selection(assignment)
    return [lesson for lesson in lessons if assignment[lesson.id]]

