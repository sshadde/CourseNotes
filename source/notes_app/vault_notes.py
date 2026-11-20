from uuid import uuid4

from .errors import VaultError
from .notes import Note, NoteCollection
from .protection import Header, VaultCipher, create_header, note_payload, unlock_header
from .storage import DraftUpdate, NoteBase, VaultStore
from .sync_storage import Comparison, SyncStore


class VaultNotes(NoteCollection):
    """Расшифрованная коллекция одного сеанса, без сетевых операций."""

    def __init__(self, store, header, cipher: VaultCipher, recovered=()):
        saved, drafts = store.read(header)
        visible = []
        self._bases = {}
        for base, version in saved:
            note = cipher.open(version)
            self._bases[version.note_id] = base
            if note is not None:
                visible.append(note)
        super().__init__(visible)
        self.store = store
        self.header = header
        self.cipher = cipher
        self.sync = SyncStore(store, header)
        self._draft_bases = {}
        self._draft_kinds: dict[str, str] = {}
        self._dirty_drafts: dict[str, None] = {}
        for update in drafts:
            self._load_draft(update)
        for update in recovered:
            if update.base != self._base(update.note_id):
                raise VaultError("Основание аварийного черновика изменилось.")
            self._load_draft(update)
            self._dirty_drafts[update.note_id] = None

    @classmethod
    def start(
        cls,
        store: VaultStore,
        password: str,
        *,
        create=False,
        recovered=(),
        vault_id: str | None = None,
        attached_header: Header | None = None,
    ):
        if create:
            if store.path.exists():
                raise VaultError("Хранилище уже существует. Откройте его паролем.")
            if attached_header is None:
                header, cipher = create_header(password, vault_id=vault_id)
            else:
                header, cipher = (
                    attached_header,
                    unlock_header(attached_header, password),
                )
        else:
            header = store.header()
            if vault_id is not None and header.vault_id != vault_id:
                raise VaultError("Локальный профиль относится к другому хранилищу.")
            cipher = unlock_header(header, password)
        try:
            if create:
                store.initialize(header)
            return cls(store, header, cipher, recovered)
        except Exception:
            cipher.close()
            raise

    def _base(self, note_id: str) -> NoteBase:
        return self._bases.get(note_id, NoteBase())

    def _load_draft(self, update: DraftUpdate) -> None:
        if update.version is None:
            self._drafts.pop(update.note_id, None)
            self._draft_bases.pop(update.note_id, None)
            self._draft_kinds.pop(update.note_id, None)
            return
        note = self.cipher.open(update.version)
        if note is None:
            raise VaultError("В базе обнаружен черновик с неверным форматом.")
        self._drafts[note.id] = note
        self._draft_bases[note.id] = update.base
        self._draft_kinds[note.id] = update.kind

    def create(self) -> Note:
        note = Note(str(uuid4()), "", "")
        self._drafts[note.id] = note
        self._draft_bases[note.id] = self._base(note.id)
        self._dirty_drafts[note.id] = None
        return note

    def edit(self, note: Note) -> None:
        note_payload(note)
        previous = self._drafts.get(note.id)
        if previous == note or (previous is None and self._notes.get(note.id) == note):
            return
        self._draft_bases.setdefault(note.id, self._base(note.id))
        super().edit(note)
        self._dirty_drafts[note.id] = None

    def draft_on_disk(self, note_id: str) -> bool:
        return self.is_draft(note_id) and note_id not in self._dirty_drafts

    def prepare_drafts(self) -> tuple[DraftUpdate, ...]:
        updates = []
        for note_id in self._dirty_drafts:
            note = self._drafts.get(note_id)
            encrypted = self.cipher.seal(note) if note is not None else None
            updates.append(
                DraftUpdate(
                    note_id,
                    self._draft_bases.get(note_id, self._base(note_id)),
                    encrypted,
                    self._draft_kinds.get(note_id, "edit"),
                )
            )
        return tuple(updates)

    def checkpoint(self, updates: tuple[DraftUpdate, ...]) -> None:
        self.store.store_drafts(self.header, updates)
        for update in updates:
            self._dirty_drafts.pop(update.note_id, None)
            if update.version is None:
                self._draft_bases.pop(update.note_id, None)
                self._draft_kinds.pop(update.note_id, None)

    def save(self, note_id: str) -> None:
        note = self._drafts.get(note_id)
        if note is None:
            return
        base = self._draft_bases[note_id]
        version = self.cipher.seal(note)
        self.store.save(self.header, base, version)
        self._bases[note_id] = NoteBase(
            version.version_id, base.remote_revision, base.remote_id
        )
        super().save(note_id)
        self._draft_bases.pop(note_id, None)
        self._draft_kinds.pop(note_id, None)
        self._dirty_drafts.pop(note_id, None)

    def delete(self, note_id: str) -> None:
        base = self._draft_bases.get(note_id, self._base(note_id))
        if base.working_id is None:
            self.store.store_drafts(self.header, (DraftUpdate(note_id, base, None),))
        else:
            version = self.cipher.seal(self.get(note_id), deleted=True)
            self.store.save(self.header, base, version)
            self._bases[note_id] = NoteBase(
                version.version_id, base.remote_revision, base.remote_id
            )
        super().delete(note_id)
        self._draft_bases.pop(note_id, None)
        self._draft_kinds.pop(note_id, None)
        self._dirty_drafts.pop(note_id, None)

    def refresh_saved(self) -> None:
        saved, _ = self.store.read(self.header)
        opened = [
            (base, version.note_id, self.cipher.open(version))
            for base, version in saved
        ]
        recent = {note_id: note for _, note_id, note in opened if note is not None}
        bases = {note_id: base for base, note_id, _ in opened}
        if self._notes != recent or self._bases != bases:
            self.collection_changed = True
        self._notes = recent
        self._bases = bases

    def comparison(self, note_id: str) -> tuple[Comparison, Note | None, Note | None]:
        comparison = self.sync.comparison(note_id)
        local = self._drafts.get(note_id)
        if local is None and comparison.working is not None:
            local = self.cipher.open(comparison.working)
        remote = (
            self.cipher.open(comparison.remote)
            if comparison.remote is not None
            else None
        )
        return comparison, local, remote

    def needs_comparison(self, note_id: str) -> bool:
        comparison = self.sync.comparison(note_id)
        if comparison.conflict:
            return True
        previous = self._draft_bases.get(note_id)
        current = comparison.base
        return (
            previous is not None
            and current != previous
            and not (
                previous.working_id is not None
                and current.working_id == current.remote_id == previous.working_id
                and current.remote_revision > previous.remote_revision
            )
        )

    def resolve(
        self,
        comparison: Comparison,
        action: str,
        local: Note | None,
        remote: Note | None,
        edited: Note | None = None,
    ) -> None:
        output = copy = None
        if action == "merge" and edited is not None:
            output = self.cipher.seal(edited)
        elif action == "both":
            text = local or remote
            if text is not None:
                copy = self.cipher.seal(
                    Note(str(uuid4()), text.title, text.body, text.tags)
                )
            if comparison.conflict and local is None and remote is not None:
                output = self.cipher.seal(remote, deleted=True)
        self.sync.resolve(comparison, output, copy)
        note_id = comparison.note_id
        self._drafts.pop(note_id, None)
        self._draft_bases.pop(note_id, None)
        self._draft_kinds.pop(note_id, None)
        self._dirty_drafts.pop(note_id, None)
        self.refresh_saved()

    def keep_merge_draft(self, comparison: Comparison, edited: Note) -> None:
        note_payload(edited)
        self._drafts[edited.id] = edited
        self._draft_bases[edited.id] = comparison.base
        self._draft_kinds[edited.id] = "merge" if comparison.conflict else "edit"
        self._dirty_drafts[edited.id] = None

    def close(self) -> None:
        self._drafts.clear()
        self._notes.clear()
        self._draft_bases.clear()
        self._draft_kinds.clear()
        self._dirty_drafts.clear()
        self._bases.clear()
        self.cipher.close()
