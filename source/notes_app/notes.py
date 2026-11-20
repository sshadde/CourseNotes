from dataclasses import dataclass
from unicodedata import normalize
from uuid import uuid4


def search_key(text: str) -> str:
    return normalize("NFC", text).casefold()


def parse_tags(text: str) -> tuple[str, ...]:
    tags = {}
    for part in text.split(","):
        tag = part.strip()
        if tag:
            tags.setdefault(search_key(tag), tag)
    return tuple(tags.values())


@dataclass(frozen=True)
class Note:
    id: str
    title: str
    body: str
    tags: tuple[str, ...] = ()

    @property
    def display_title(self) -> str:
        return self.title.strip() or "Без заголовка"


class NoteCollection:
    """Поиск и редактирование заметок открытого сеанса."""

    def __init__(self, notes: list[Note]):
        self._notes = {note.id: note for note in notes}
        self._drafts: dict[str, Note] = {}
        self.collection_changed = False

    def create(self) -> Note:
        note = Note(uuid4().hex, "", "")
        self._drafts[note.id] = note
        return note

    def get(self, note_id: str) -> Note:
        if note_id in self._drafts:
            return self._drafts[note_id]
        return self._notes[note_id]

    def edit(self, note: Note) -> None:
        if self._notes.get(note.id) == note:
            self._drafts.pop(note.id, None)
        else:
            self._drafts[note.id] = note

    def is_draft(self, note_id: str) -> bool:
        return note_id in self._drafts

    def save(self, note_id: str) -> None:
        if note_id in self._drafts:
            self._notes[note_id] = self._drafts.pop(note_id)
            self.collection_changed = True

    def delete(self, note_id: str) -> None:
        self._drafts.pop(note_id, None)
        if self._notes.pop(note_id, None) is not None:
            self.collection_changed = True

    def list_notes(self, query: str = "", tag: str = "") -> list[Note]:
        needle = search_key(query.strip())
        selected_tag = search_key(tag)
        notes = reversed(tuple((self._notes | self._drafts).values()))
        return [
            note
            for note in notes
            if (
                not selected_tag
                or any(search_key(t) == selected_tag for t in note.tags)
            )
            and (needle in search_key(note.title) or needle in search_key(note.body))
        ]

    def tags(self) -> list[str]:
        tags = {}
        for note in self.list_notes():
            for tag in note.tags:
                tags.setdefault(search_key(tag), tag)
        return sorted(tags.values(), key=search_key)
