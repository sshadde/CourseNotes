from notes_app.notes import Note, NoteCollection, parse_tags


def test_search_matches_title_and_body_in_cyrillic():
    notes = NoteCollection(
        [Note("exam", "Конспект к экзамену", "Удаление вершины", ("Учёба",))]
    )

    assert [note.id for note in notes.list_notes("К эКзАмЕнУ")] == ["exam"]
    assert [note.id for note in notes.list_notes("ВЕРШИНЫ")] == ["exam"]
    assert not notes.list_notes("Несуществующее слово")


def test_search_accepts_canonically_equivalent_unicode():
    notes = NoteCollection([Note("1", "Жёлтый", "")])

    assert [note.id for note in notes.list_notes("ЖЕ\u0308Л")] == ["1"]


def test_save_and_filter_use_the_same_tags():
    notes = NoteCollection([])
    draft = notes.create()
    tags = parse_tags(" , Учёба, УЧЁБА, Семинар  ")

    notes.edit(Note(draft.id, "Отчёт", "Первая\nВторая", tags))
    assert notes.is_draft(draft.id)
    notes.save(draft.id)

    assert not notes.is_draft(draft.id)
    assert notes.get(draft.id).tags == ("Учёба", "Семинар")
    assert notes.list_notes("ВТОРАЯ", "семинар") == [notes.get(draft.id)]
    assert not notes.list_notes("ВТОРАЯ", "покупки")
